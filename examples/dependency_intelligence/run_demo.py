"""SURFACE and FLOOR on a small project, offline.

Run:  python run_demo.py

releases/ holds the sources of three versions of a stand-in library,
``tinyhttp`` (1.0, 1.1, 2.0). The demo builds a wheel of each into a
temporary directory (what an index would serve), "installs" 2.0 by putting
it on PYTHONPATH with its metadata, and runs:

  samanta surface                       which tinyhttp APIs project/app.py uses
  samanta floor --find-links WHEELS     is "tinyhttp>=1.0" a correct floor?
  samanta floor ... --explain tinyhttp  the evidence, release by release
"""

import io
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSIONS = ["1.0", "1.1", "2.0"]


def sources(version: str) -> dict[str, bytes]:
    root = HERE / "releases" / f"tinyhttp-{version}"
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*.py"))}


def build_wheel(version: str, target: Path) -> None:
    buffer = io.BytesIO()
    info = f"tinyhttp-{version}.dist-info"
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in sources(version).items():
            archive.writestr(name, data)
        archive.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: tinyhttp\nVersion: {version}\n")
        archive.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr(f"{info}/RECORD", "")
    (target / f"tinyhttp-{version}-py3-none-any.whl").write_bytes(buffer.getvalue())


def install(version: str, site: Path) -> None:
    files = sources(version)
    for name, data in files.items():
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        (site / name).write_bytes(data)
    info = site / f"tinyhttp-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: tinyhttp\nVersion: {version}\n", encoding="utf-8")
    (info / "top_level.txt").write_text("tinyhttp\n", encoding="utf-8")
    record = [f"{name},," for name in files] + [f"{info.name}/{n},," for n in ("METADATA", "top_level.txt", "RECORD")]
    (info / "RECORD").write_text("\n".join(record) + "\n", encoding="utf-8")


def samanta(site: Path, *args: str) -> int:
    env = dict(os.environ, PYTHONPATH=str(site), PYTHONIOENCODING="utf-8")
    print(f"\n$ samanta {' '.join(args)}", flush=True)
    return subprocess.run([sys.executable, "-m", "samanta", *args], cwd=HERE / "project", env=env).returncode


with tempfile.TemporaryDirectory(prefix="samanta-demo-") as scratch:
    wheels, site = Path(scratch) / "wheels", Path(scratch) / "site"
    wheels.mkdir()
    site.mkdir()
    for version in VERSIONS:
        build_wheel(version, wheels)
    install("2.0", site)

    samanta(site, "surface")
    code = samanta(site, "floor", "--find-links", str(wheels), "--no-cache")
    print(f"(floor exit code: {code})")
    samanta(site, "floor", "--find-links", str(wheels), "--no-cache", "--explain", "tinyhttp")
