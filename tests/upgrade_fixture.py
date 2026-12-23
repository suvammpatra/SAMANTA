"""A synthetic ``toolkit`` release series and project for the upgrade-intelligence engines.

========  ==============================================================  =========================================
release   content                                                         used by
========  ==============================================================  =========================================
1.0       old_name(x), fetch(url, timeout=30), stable(x), Client.get       baseline history
1.1       old_name deprecated: "'old_name' is deprecated, use 'new_name'"  installed version (BREAK/AUTO-FIX FROM)
          new_name(x) added
2.0       old_name removed; fetch timeout default 30 -> 10;                target (BREAK, ECOSYSTEM, ADVISOR)
          Requires-Dist: helperlib>=2; Requires-Python: >=3.8
3.0       Requires-Python: >=3.99 (excludes every real interpreter)       rejected by ADVISOR (Python)
========  ==============================================================  =========================================

OSV advisory ``PYSEC-2099-1`` (alias ``GHSA-xxxx-yyyy-zzzz``, ``CVE-2099-0001``):
toolkit introduced 0, fixed 2.0, affected function ``toolkit.fetch``.
helperlib 1.0 is installed; the project declares ``toolkit>=1.0,<2``.
"""

from __future__ import annotations

import io
import json
import textwrap
import zipfile
from pathlib import Path

TOOLKIT = {
    "1.0": {"toolkit/__init__.py": '''
        def old_name(x):
            return x


        def fetch(url, timeout=30):
            return url


        def stable(x):
            return x


        class Client:
            def get(self, path):
                return path
        '''},
    "1.1": {"toolkit/__init__.py": '''
        import warnings


        def old_name(x):
            warnings.warn("'old_name' is deprecated, use 'new_name' instead", DeprecationWarning, stacklevel=2)
            return new_name(x)


        def new_name(x):
            return x


        def fetch(url, timeout=30):
            return url


        def stable(x):
            return x


        class Client:
            def get(self, path):
                return path
        '''},
    "2.0": {"toolkit/__init__.py": '''
        def new_name(x):
            return x


        def fetch(url, timeout=10):
            return url


        def stable(x):
            return x


        class Client:
            def get(self, path):
                return path
        '''},
}
TOOLKIT["3.0"] = TOOLKIT["2.0"]
METADATA = {
    "1.0": "",
    "1.1": "",
    "2.0": "Requires-Python: >=3.8\nRequires-Dist: helperlib>=2\n",
    "3.0": "Requires-Python: >=3.99\nRequires-Dist: helperlib>=2\n",
}

APP = '''\
import toolkit

value = toolkit.old_name(1)
page = toolkit.fetch("https://example.invalid")
same = toolkit.stable(2)
'''

ADVISORY = {
    "id": "PYSEC-2099-1",
    "aliases": ["GHSA-xxxx-yyyy-zzzz", "CVE-2099-0001"],
    "summary": "fetch follows redirects to file:// URLs",
    "modified": "2099-01-02T00:00:00Z",
    "published": "2099-01-01T00:00:00Z",
    "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:N"}],
    "affected": [{
        "package": {"ecosystem": "PyPI", "name": "toolkit"},
        "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "2.0"}]}],
        "versions": ["1.0", "1.1"],
        "ecosystem_specific": {"affected_functions": ["toolkit.fetch"]},
    }],
    "references": [{"type": "WEB", "url": "https://example.invalid/advisory"}],
}
GHSA_COPY = dict(ADVISORY, id="GHSA-xxxx-yyyy-zzzz", aliases=["PYSEC-2099-1", "CVE-2099-0001"], severity=[],
                 database_specific={"severity": "HIGH"})


def wheel(name: str, version: str, files: dict[str, str], metadata: str = "") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, text in files.items():
            archive.writestr(path, textwrap.dedent(text))
        info = f"{name}-{version}.dist-info"
        archive.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{metadata}")
        archive.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr(f"{info}/RECORD", "")
    return buffer.getvalue()


def build(tmp_path: Path, make_dist) -> dict[str, Path]:
    """Install toolkit 1.1 and helperlib 1.0, write the releases, the project and the advisory file."""
    make_dist("toolkit", "1.1", {path: textwrap.dedent(text) for path, text in TOOLKIT["1.1"].items()})
    make_dist("helperlib", "1.0", {"helperlib/__init__.py": "VALUE = 1\n"})
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    for version, files in TOOLKIT.items():
        (wheels / f"toolkit-{version}-py3-none-any.whl").write_bytes(wheel("toolkit", version, files, METADATA[version]))
    project = tmp_path / "proj"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\nname = "proj"\nversion = "0"\ndependencies = [\n    "toolkit>=1.0,<2",  # pinned below 2 for now\n    "helperlib",\n]\n',
        encoding="utf-8",
    )
    (project / "app.py").write_text(APP, encoding="utf-8")
    advisories = tmp_path / "osv"
    advisories.mkdir()
    (advisories / "PYSEC-2099-1.json").write_text(json.dumps(ADVISORY), encoding="utf-8")
    (advisories / "GHSA-xxxx-yyyy-zzzz.json").write_text(json.dumps(GHSA_COPY), encoding="utf-8")
    return {"project": project, "wheels": wheels, "advisories": advisories, "cache": tmp_path / "cache"}


def history(paths: dict[str, Path]):
    from samanta.analyzers.releases import ApiCache, LocalDirectory, ReleaseHistory

    return ReleaseHistory(LocalDirectory(paths["wheels"]), ApiCache(paths["cache"]))


def store(paths: dict[str, Path]):
    from samanta.analyzers.advisories import AdvisoryStore

    advisory_store = AdvisoryStore(paths["cache"])
    advisory_store.import_osv(paths["advisories"])
    return advisory_store
