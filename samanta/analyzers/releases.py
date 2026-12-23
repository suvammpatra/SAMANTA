"""Historical releases of a distribution, and their static API snapshots.

FLOOR needs to know which names existed in old versions of a dependency. This
module lists the releases of a distribution, picks one file per release,
reads its Python sources **without extracting or executing anything**, and
turns them into an :class:`~samanta.analyzers.api_index.ApiIndex`.

Sources of releases:

* :class:`PyPIIndex`: a PyPI-compatible index through the JSON API
  (``{index}/pypi/{name}/json``). HTTPS only; every downloaded file must match
  the SHA-256 digest the index publishes; downloads are size-capped.
* :class:`LocalDirectory`: a directory of wheels and sdists (like pip's
  ``--find-links``), used offline and by the test-suite.

Snapshots (the parsed symbol tables, not the sources) and release listings
are cached in SQLite (:class:`ApiCache`), so a version is downloaded at most
once and cached analysis works offline.

Archive safety: members are read in memory with size limits per member, a
limit on the total uncompressed size and on the number of members, and a
compression-ratio check against zip bombs. Only ``.py``/``.pyi`` members are
read; ``.so``/``.pyd`` member *names* are noted (their contents never are).
Symbolic links, hard links and device entries in sdists are ignored, and
paths with ``..`` or absolute paths are dropped.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.utils import (
    InvalidSdistFilename,
    InvalidWheelFilename,
    canonicalize_name,
    parse_sdist_filename,
    parse_wheel_filename,
)
from packaging.version import InvalidVersion, Version

from samanta.analyzers.api_index import MAX_SOURCE_BYTES, ApiIndex, ModuleInfo, ModuleSource, parse_module

DEFAULT_INDEX_URL = "https://pypi.org"
MAX_DOWNLOAD_BYTES = 200_000_000
MAX_ARCHIVE_MEMBERS = 100_000
MAX_TOTAL_UNCOMPRESSED = 500_000_000
MAX_COMPRESSION_RATIO = 200
MAX_LISTING_BYTES = 50_000_000
LISTING_TTL_SECONDS = 24 * 3600
HTTP_TIMEOUT = 60
SNAPSHOT_FORMAT = 4  # bump when the parser's output changes, to invalidate cached snapshots (2: defaults, deprecations; 3: Callable returns;
#                      4: Requires-Dist / Requires-Python from the archive's metadata)
MAX_METADATA_BYTES = 2_000_000
READ_CHUNK = 1 << 20


def read_limited(handle: Any, limit: int) -> bytes:
    """Read until EOF or until more than ``limit`` bytes (at most ``limit + 1``), in chunks.

    ``handle.read(limit + 1)`` returns the same, but files, buffered archive
    members and HTTP responses allocate a buffer of the requested size up
    front: 200 MB per download at the download limit, whatever the real size.
    """
    chunks: list[bytes] = []
    total = 0
    while total <= limit:
        chunk = handle.read(min(READ_CHUNK, limit + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)
SKIPPED_DIRECTORIES = frozenset({"tests", "__pycache__"})


class ReleaseError(Exception):
    """A release listing or file could not be obtained or read safely."""


# ---------------------------------------------------------------------------
# Releases and files
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ReleaseFile:
    filename: str
    url: str
    sha256: str | None
    size: int | None
    yanked: bool = False
    requires_python: str | None = None
    upload_time: str | None = None  # ISO 8601, from the index (None for local directories)

    @property
    def is_wheel(self) -> bool:
        return self.filename.endswith(".whl")

    @property
    def is_sdist(self) -> bool:
        return self.filename.endswith((".tar.gz", ".zip", ".tar.bz2", ".tgz"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename, "url": self.url, "sha256": self.sha256, "size": self.size,
            "yanked": self.yanked, "requires_python": self.requires_python, "upload_time": self.upload_time,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReleaseFile:
        return cls(
            str(data["filename"]), str(data["url"]), data.get("sha256"), data.get("size"),
            bool(data.get("yanked")), data.get("requires_python"),
            data["upload_time"] if isinstance(data.get("upload_time"), str) else None,
        )


@dataclass
class Release:
    version: Version
    files: list[ReleaseFile] = field(default_factory=list)

    @property
    def yanked(self) -> bool:
        return bool(self.files) and all(f.yanked for f in self.files)

    @property
    def uploaded(self) -> str | None:
        """When the first file of this release was uploaded (ISO 8601), if the index says."""
        times = sorted(f.upload_time for f in self.files if f.upload_time)
        return times[0] if times else None

    @property
    def requires_python(self) -> str | None:
        """The ``Requires-Python`` the index publishes for this release (first non-empty value of its files)."""
        for file in self.files:
            if file.requires_python:
                return file.requires_python
        return None

    def best_file(self) -> ReleaseFile | None:
        """One file to read the sources from: a pure wheel, any wheel, then an sdist."""
        usable = [f for f in self.files if not f.yanked] or list(self.files)
        wheels = [f for f in usable if f.is_wheel]
        pure = [f for f in wheels if f.filename.endswith("-none-any.whl")]
        for group in (pure, wheels):
            if group:
                return min(group, key=lambda f: (f.size or 0, f.filename))
        sdists = sorted((f for f in usable if f.is_sdist), key=lambda f: (not f.filename.endswith(".tar.gz"), f.size or 0))
        return sdists[0] if sdists else None


def sorted_releases(releases: Iterable[Release]) -> list[Release]:
    return sorted(releases, key=lambda r: r.version)


# ---------------------------------------------------------------------------
# Release sources
# ---------------------------------------------------------------------------

class ReleaseSource:
    """Lists releases of a distribution and provides the bytes of their files."""

    label: str = "release source"
    key: str = "source"  # cache namespace (index URL or directory)

    def releases(self, distribution: str) -> list[Release]:
        raise NotImplementedError

    def read(self, distribution: str, file: ReleaseFile) -> bytes:
        raise NotImplementedError


Fetch = Callable[[str, int], bytes]


def _https_fetch(url: str, limit: int) -> bytes:
    """GET ``url`` (HTTPS only) and return at most ``limit`` bytes, or raise ReleaseError."""
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ReleaseError(f"refusing to download over a non-HTTPS URL: {url}")
    from samanta import __version__

    request = urllib.request.Request(url, headers={"User-Agent": f"samanta/{__version__}", "Accept-Encoding": "identity"})
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:  # noqa: S310 - scheme checked above
            final = response.geturl()
            if urllib.parse.urlsplit(final).scheme != "https":
                raise ReleaseError(f"{url} redirected to a non-HTTPS URL: {final}")
            length = response.headers.get("Content-Length")
            if length is not None and length.isdigit() and int(length) > limit:
                raise ReleaseError(f"{url} is {int(length)} bytes, more than the {limit}-byte limit")
            data = read_limited(response, limit)
    except urllib.error.HTTPError as exc:
        raise ReleaseError(f"{url}: HTTP {exc.code} {exc.reason}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise ReleaseError(f"{url}: {getattr(exc, 'reason', exc)}") from exc
    if len(data) > limit:
        raise ReleaseError(f"{url} is larger than the {limit}-byte limit")
    return data


class PyPIIndex(ReleaseSource):
    """A PyPI-compatible index, through its JSON API."""

    def __init__(self, index_url: str = DEFAULT_INDEX_URL, fetch: Fetch | None = None) -> None:
        index_url = index_url.rstrip("/")
        if urllib.parse.urlsplit(index_url).scheme != "https":
            raise ReleaseError(f"the index URL must use HTTPS: {index_url}")
        self.index_url = index_url
        self.key = index_url
        self.label = index_url
        self._fetch = fetch or _https_fetch

    def releases(self, distribution: str) -> list[Release]:
        name = canonicalize_name(distribution)
        url = f"{self.index_url}/pypi/{urllib.parse.quote(name)}/json"
        data = self._fetch(url, MAX_LISTING_BYTES)
        try:
            document = json.loads(data)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ReleaseError(f"{url}: not a JSON document ({exc})") from exc
        return parse_pypi_json(document, url)

    def read(self, distribution: str, file: ReleaseFile) -> bytes:
        if not file.sha256:
            raise ReleaseError(f"{file.filename}: the index publishes no SHA-256 digest; refusing to use it")
        if file.size is not None and file.size > MAX_DOWNLOAD_BYTES:
            raise ReleaseError(f"{file.filename} is {file.size} bytes, more than the {MAX_DOWNLOAD_BYTES}-byte limit")
        data = self._fetch(file.url, MAX_DOWNLOAD_BYTES)
        digest = hashlib.sha256(data).hexdigest()
        if digest != file.sha256.lower():
            raise ReleaseError(f"{file.filename}: SHA-256 mismatch (expected {file.sha256}, got {digest})")
        return data


def parse_pypi_json(document: Any, where: str) -> list[Release]:
    """Releases from a PyPI JSON API document (``releases``: version -> files)."""
    if not isinstance(document, dict) or not isinstance(document.get("releases"), dict):
        raise ReleaseError(f"{where}: unexpected JSON layout (no 'releases' table)")
    releases: list[Release] = []
    for text, files in document["releases"].items():
        try:
            version = Version(str(text))
        except InvalidVersion:
            continue
        if not isinstance(files, list):
            continue
        release = Release(version)
        for item in files:
            if not isinstance(item, dict) or not isinstance(item.get("filename"), str) or not isinstance(item.get("url"), str):
                continue
            digests = item.get("digests") if isinstance(item.get("digests"), dict) else {}
            sha256 = digests.get("sha256") if isinstance(digests.get("sha256"), str) else None
            size = item.get("size") if isinstance(item.get("size"), int) else None
            requires = item.get("requires_python") if isinstance(item.get("requires_python"), str) else None
            uploaded = item.get("upload_time_iso_8601") or item.get("upload_time")
            release.files.append(ReleaseFile(item["filename"], item["url"], sha256, size, bool(item.get("yanked")), requires,
                                             uploaded if isinstance(uploaded, str) else None))
        if release.files:
            releases.append(release)
    return sorted_releases(releases)


class LocalDirectory(ReleaseSource):
    """Wheels and sdists in a local directory (pip ``--find-links`` style)."""

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.directory = Path(directory).resolve()
        if not self.directory.is_dir():
            raise ReleaseError(f"{self.directory} is not a directory")
        self.key = f"dir:{self.directory}"
        self.label = str(self.directory)

    def releases(self, distribution: str) -> list[Release]:
        wanted = canonicalize_name(distribution)
        by_version: dict[Version, Release] = {}
        for path in sorted(self.directory.iterdir()):
            if not path.is_file():
                continue
            parsed = _parse_filename(path.name)
            if parsed is None or parsed[0] != wanted:
                continue
            version = parsed[1]
            by_version.setdefault(version, Release(version)).files.append(
                ReleaseFile(path.name, path.as_uri(), None, path.stat().st_size)
            )
        return sorted_releases(by_version.values())

    def read(self, distribution: str, file: ReleaseFile) -> bytes:
        path = self.directory / file.filename
        if path.parent != self.directory:
            raise ReleaseError(f"{file.filename}: not a plain file name")
        size = path.stat().st_size
        if size > MAX_DOWNLOAD_BYTES:
            raise ReleaseError(f"{file.filename} is {size} bytes, more than the {MAX_DOWNLOAD_BYTES}-byte limit")
        return path.read_bytes()


def _parse_filename(filename: str) -> tuple[str, Version] | None:
    try:
        if filename.endswith(".whl"):
            name, version, _build, _tags = parse_wheel_filename(filename)
            return canonicalize_name(name), version
        if filename.endswith((".tar.gz", ".zip")):
            name, version = parse_sdist_filename(filename)
            return canonicalize_name(name), version
    except (InvalidWheelFilename, InvalidSdistFilename, InvalidVersion):
        return None
    return None


# ---------------------------------------------------------------------------
# Reading archives
# ---------------------------------------------------------------------------

@dataclass
class Snapshot:
    """The static API of one release: module layout plus parsed symbol tables."""

    distribution: str
    version: str
    filename: str
    roots: tuple[str, ...]
    modules: dict[str, tuple[str | None, str | None]]
    opaque: set[str]
    infos: dict[str, ModuleInfo]
    problems: list[str] = field(default_factory=list)
    # From the archive's METADATA (wheel) or PKG-INFO (sdist); None when the archive does not declare it statically.
    requires_dist: list[str] | None = None
    requires_python: str | None = None

    def index(self) -> ApiIndex:
        def unavailable(path: str) -> bytes:
            raise KeyError(f"{path}: snapshot holds parsed modules only")

        source = ModuleSource(self.modules, self.opaque, unavailable, f"{self.distribution} {self.version} ({self.filename})")
        cache: dict[str, ModuleInfo | None] = dict(self.infos)
        return ApiIndex(source, cache)  # type: ignore[arg-type]

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": SNAPSHOT_FORMAT,
            "distribution": self.distribution,
            "version": self.version,
            "filename": self.filename,
            "roots": list(self.roots),
            "modules": {name: list(files) for name, files in self.modules.items()},
            "opaque": sorted(self.opaque),
            "infos": {name: info.to_dict() for name, info in self.infos.items()},
            "problems": self.problems,
            "requires_dist": self.requires_dist,
            "requires_python": self.requires_python,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Snapshot:
        if data.get("format") != SNAPSHOT_FORMAT:
            raise ValueError("snapshot format changed")
        return cls(
            distribution=str(data["distribution"]),
            version=str(data["version"]),
            filename=str(data["filename"]),
            roots=tuple(data["roots"]),
            modules={name: (files[0], files[1]) for name, files in data["modules"].items()},
            opaque=set(data["opaque"]),
            infos={name: ModuleInfo.from_dict(info) for name, info in data["infos"].items()},
            problems=list(data.get("problems", [])),
            requires_dist=[str(r) for r in data["requires_dist"]] if isinstance(data.get("requires_dist"), list) else None,
            requires_python=data["requires_python"] if isinstance(data.get("requires_python"), str) else None,
        )


def _archive_members(filename: str, data: bytes) -> tuple[dict[str, bytes], set[str], list[str]]:
    """Python sources (path -> bytes) and compiled-module paths in a wheel or sdist, read safely in memory."""
    sources: dict[str, bytes] = {}
    compiled: set[str] = set()
    problems: list[str] = []
    total = 0

    def wanted(path: str) -> str | None:
        normalized = path.replace("\\", "/")
        parts = normalized.split("/")
        if normalized.startswith("/") or ".." in parts or any(":" in part for part in parts):
            return None
        if _is_metadata(normalized):
            return normalized
        if not normalized.endswith((".py", ".pyi", ".so", ".pyd")):
            return None
        return normalized

    if filename.endswith((".whl", ".zip")):
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, OSError, ValueError) as exc:
            raise ReleaseError(f"{filename}: not a readable zip archive ({exc})") from exc
        with archive:
            infos = archive.infolist()
            if len(infos) > MAX_ARCHIVE_MEMBERS:
                raise ReleaseError(f"{filename}: more than {MAX_ARCHIVE_MEMBERS} members")
            for info in infos:
                if info.is_dir():
                    continue
                path = wanted(info.filename)
                if path is None:
                    continue
                if path.endswith((".so", ".pyd")):
                    compiled.add(path)
                    continue
                if info.file_size > (MAX_METADATA_BYTES if _is_metadata(path) else MAX_SOURCE_BYTES):
                    problems.append(f"{path}: {info.file_size} bytes, over the per-file limit; not read")
                    continue
                if info.compress_size and info.file_size > 1_000_000 and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
                    raise ReleaseError(f"{filename}: {path} has a suspicious compression ratio")
                total += info.file_size
                if total > MAX_TOTAL_UNCOMPRESSED:
                    raise ReleaseError(f"{filename}: more than {MAX_TOTAL_UNCOMPRESSED} bytes of sources")
                try:
                    with archive.open(info) as handle:
                        content = read_limited(handle, MAX_SOURCE_BYTES)
                except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError, RuntimeError) as exc:
                    problems.append(f"{path}: could not be read ({exc})")
                    continue
                if len(content) > MAX_SOURCE_BYTES:
                    problems.append(f"{path}: larger than declared; not read")
                    continue
                sources[path] = content
        return sources, compiled, problems

    if filename.endswith((".tar.gz", ".tgz", ".tar.bz2")):
        try:
            archive_tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")  # noqa: SIM115 - closed below
        except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
            raise ReleaseError(f"{filename}: not a readable tar archive ({exc})") from exc
        count = 0
        everything = 0  # skipping a member still decompresses it: cap all data, not only sources
        try:
            for member in archive_tar:
                count += 1
                everything += max(member.size, 0)
                if count > MAX_ARCHIVE_MEMBERS:
                    raise ReleaseError(f"{filename}: more than {MAX_ARCHIVE_MEMBERS} members")
                if everything > 2 * MAX_TOTAL_UNCOMPRESSED:
                    raise ReleaseError(f"{filename}: more than {2 * MAX_TOTAL_UNCOMPRESSED} bytes uncompressed")
                if not member.isreg():
                    continue  # directories, symlinks, hard links, devices: never followed
                path = wanted(member.name)
                if path is None:
                    continue
                if path.endswith((".so", ".pyd")):
                    compiled.add(path)
                    continue
                if member.size > (MAX_METADATA_BYTES if _is_metadata(path) else MAX_SOURCE_BYTES):
                    problems.append(f"{path}: {member.size} bytes, over the per-file limit; not read")
                    continue
                total += member.size
                if total > MAX_TOTAL_UNCOMPRESSED:
                    raise ReleaseError(f"{filename}: more than {MAX_TOTAL_UNCOMPRESSED} bytes of sources")
                handle = archive_tar.extractfile(member)
                if handle is None:
                    continue
                sources[path] = read_limited(handle, MAX_SOURCE_BYTES)[:MAX_SOURCE_BYTES]
        except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
            raise ReleaseError(f"{filename}: damaged tar archive ({exc})") from exc
        finally:
            archive_tar.close()
        return sources, compiled, problems

    raise ReleaseError(f"{filename}: unsupported archive type")


def _is_metadata(path: str) -> bool:
    """A wheel's ``NAME.dist-info/METADATA`` or an sdist's top-level ``NAME-VERSION/PKG-INFO``."""
    parts = path.split("/")
    return len(parts) == 2 and ((parts[0].endswith(".dist-info") and parts[1] == "METADATA") or parts[1] == "PKG-INFO")


def _read_metadata(sources: dict[str, bytes], is_wheel: bool, problems: list[str]) -> tuple[list[str] | None, str | None]:
    """``Requires-Dist`` and ``Requires-Python`` from the archive's metadata file, parsed as headers only (never executed).

    A wheel's METADATA is authoritative: no ``Requires-Dist`` means no requirements. An sdist's PKG-INFO declares
    requirements reliably only from metadata version 2.2 on, and only when ``Requires-Dist`` is not ``Dynamic``;
    otherwise the requirements are reported as unknown (None).
    """
    from email.parser import BytesHeaderParser

    names = sorted(p for p in sources if _is_metadata(p))
    contents = {path: sources.pop(path) for path in names}  # never parsed as modules
    if len(names) != 1:
        if len(names) > 1:
            problems.append(f"{len(names)} metadata files in the archive ({', '.join(names[:3])}); requirements not read")
        return None, None
    try:
        message = BytesHeaderParser().parsebytes(contents[names[0]])
    except (ValueError, TypeError, UnicodeError) as exc:  # the email parser is lenient; this is for the unexpected
        problems.append(f"{names[0]}: unreadable ({exc})")
        return None, None
    python = message.get("Requires-Python")
    python = str(python).strip() if python else None
    requires = [str(r).strip() for r in message.get_all("Requires-Dist") or [] if str(r).strip()]
    if not is_wheel:
        version = str(message.get("Metadata-Version") or "0")
        dynamic = {str(d).strip().lower() for d in message.get_all("Dynamic") or []}
        try:
            declared = tuple(int(x) for x in version.split(".")[:2]) >= (2, 2) and "requires-dist" not in dynamic
        except ValueError:
            declared = False
        if not declared:
            return None, python
    return requires, python


def _strip_sdist_prefix(paths: Iterable[str], roots: tuple[str, ...]) -> dict[str, str]:
    """Map sdist member paths (``name-1.0/src/pkg/x.py``) to import paths (``pkg/x.py``).

    The top directory is dropped; then the shallowest directory that contains
    one of ``roots`` (as a package directory or a module file) is the source root.
    """
    stripped = {path: path.split("/", 1)[1] for path in paths if "/" in path}
    prefixes: set[str] = set()
    for relative in stripped.values():
        parts = relative.split("/")
        for depth, part in enumerate(parts):
            is_directory = depth < len(parts) - 1
            if part.removesuffix(".pyi").removesuffix(".py") in roots and (is_directory or part.endswith((".py", ".pyi"))):
                prefixes.add("/".join(parts[:depth]))
                break
    if not prefixes:
        return {}
    best = min(prefixes, key=lambda p: (len(p.split("/")) if p else 0, p))
    prefix = f"{best}/" if best else ""
    return {path: relative[len(prefix):] for path, relative in stripped.items() if relative.startswith(prefix)}


def snapshot_from_archive(distribution: str, version: str, filename: str, data: bytes, roots: Iterable[str]) -> Snapshot:
    """Parse every module under ``roots`` (top-level import names) in a wheel or sdist."""
    roots = tuple(sorted(set(roots)))
    sources, compiled, problems = _archive_members(filename, data)
    requires_dist, requires_python = _read_metadata(sources, filename.endswith(".whl"), problems)
    if filename.endswith(".whl"):
        mapping = {path: path for path in [*sources, *compiled]}
    else:
        mapping = _strip_sdist_prefix([*sources, *compiled], roots)
        if not mapping:
            problems.append(f"no module named {', '.join(roots)} found in the sdist")
    by_import_path = {mapping[path]: path for path in mapping}

    def keep(path: str) -> bool:
        return not any(part in SKIPPED_DIRECTORIES for part in path.split("/")[1:-1])

    paths = [p for p in by_import_path if keep(p)]
    contents = {p: sources.get(by_import_path[p]) for p in paths}
    module_source = ModuleSource.from_paths(paths, lambda p: contents[p] or b"", filename, roots=roots)
    infos: dict[str, ModuleInfo] = {}
    for name, (py, pyi) in module_source.modules.items():
        path = pyi or py
        assert path is not None
        text = contents.get(path)
        if text is None:
            continue
        is_package = path.rsplit("/", 1)[-1].startswith("__init__.")
        info = parse_module(name, is_package, text, stub=pyi is not None)
        if info.error:
            problems.append(f"{name}: {info.error}")
        infos[name] = info
    return Snapshot(canonicalize_name(distribution), version, filename, roots, module_source.modules, module_source.opaque, infos, problems,
                    requires_dist, requires_python)


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

def default_cache_dir() -> Path:
    override = os.environ.get("SAMANTA_CACHE_DIR")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "samanta" / "Cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "samanta"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "samanta"


class ApiCache:
    """SQLite cache of release listings and API snapshots.

    Only JSON produced by SAMANTA is stored; it is validated when read back,
    and anything that does not load is treated as a cache miss.
    """

    def __init__(self, directory: str | os.PathLike[str] | None = None) -> None:
        self.directory = Path(directory) if directory is not None else default_cache_dir()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "api-cache.sqlite3"
        self.problems: list[str] = []
        self._connection = sqlite3.connect(self.path, timeout=30)
        with self._connection:
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS listings (source TEXT, distribution TEXT, fetched REAL, data TEXT, PRIMARY KEY (source, distribution))"
            )
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS snapshots (distribution TEXT, version TEXT, roots TEXT, filename TEXT, format INTEGER, data BLOB,"
                " PRIMARY KEY (distribution, version, roots))"
            )

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> ApiCache:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- listings ---------------------------------------------------------------
    def listing(self, source: str, distribution: str, max_age: float | None) -> list[Release] | None:
        row = self._connection.execute(
            "SELECT fetched, data FROM listings WHERE source = ? AND distribution = ?", (source, canonicalize_name(distribution))
        ).fetchone()
        if row is None or (max_age is not None and time.time() - row[0] > max_age):
            return None
        try:
            return sorted_releases(
                Release(Version(item["version"]), [ReleaseFile.from_dict(f) for f in item["files"]]) for item in json.loads(row[1])
            )
        except (ValueError, KeyError, TypeError, InvalidVersion) as exc:
            self.problems.append(f"cached release list of {distribution} is unreadable ({exc}); ignored")
            return None

    def listing_fetched(self, source: str, distribution: str) -> float | None:
        """When the cached release list of ``distribution`` from ``source`` was fetched (unix time), if cached."""
        row = self._connection.execute(
            "SELECT fetched FROM listings WHERE source = ? AND distribution = ?", (source, canonicalize_name(distribution))
        ).fetchone()
        return float(row[0]) if row else None

    def store_listing(self, source: str, distribution: str, releases: list[Release]) -> None:
        data = json.dumps([{"version": str(r.version), "files": [f.to_dict() for f in r.files]} for r in releases])
        with self._connection:
            self._connection.execute(
                "INSERT OR REPLACE INTO listings VALUES (?, ?, ?, ?)", (source, canonicalize_name(distribution), time.time(), data)
            )

    # -- snapshots --------------------------------------------------------------
    def snapshot(self, distribution: str, version: str, roots: tuple[str, ...]) -> Snapshot | None:
        row = self._connection.execute(
            "SELECT format, data FROM snapshots WHERE distribution = ? AND version = ? AND roots = ?",
            (canonicalize_name(distribution), version, ",".join(roots)),
        ).fetchone()
        if row is None or row[0] != SNAPSHOT_FORMAT:
            return None
        try:
            return Snapshot.from_dict(json.loads(zlib.decompress(row[1])))
        except (ValueError, KeyError, TypeError, IndexError, zlib.error) as exc:
            self.problems.append(f"cached snapshot of {distribution} {version} is unreadable ({exc}); ignored")
            return None

    def store_snapshot(self, snapshot: Snapshot) -> None:
        blob = zlib.compress(json.dumps(snapshot.to_dict()).encode("utf-8"), 6)
        with self._connection:
            self._connection.execute(
                "INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?, ?, ?)",
                (snapshot.distribution, snapshot.version, ",".join(snapshot.roots), snapshot.filename, SNAPSHOT_FORMAT, blob),
            )


# ---------------------------------------------------------------------------
# The provider FLOOR uses
# ---------------------------------------------------------------------------

class ReleaseHistory:
    """Release listings and snapshots of distributions, through the cache.

    ``offline=True`` never contacts the source: only cached listings and
    snapshots are used (or a :class:`LocalDirectory`, which is local anyway).
    """

    def __init__(self, source: ReleaseSource, cache: ApiCache | None, offline: bool = False, refresh: bool = False) -> None:
        self.source = source
        self.cache = cache
        self.offline = offline and not isinstance(source, LocalDirectory)
        self.refresh = refresh
        self.downloads: list[str] = []
        self._listings: dict[str, list[Release]] = {}
        self._snapshots: dict[tuple[str, str, tuple[str, ...]], Snapshot | ReleaseError] = {}

    def releases(self, distribution: str) -> list[Release]:
        key = canonicalize_name(distribution)
        if key in self._listings:
            return self._listings[key]
        listing: list[Release] | None = None
        local = isinstance(self.source, LocalDirectory)
        if self.cache is not None and not local:
            max_age = None if self.offline else (0 if self.refresh else LISTING_TTL_SECONDS)
            listing = self.cache.listing(self.source.key, key, max_age)
        if listing is None:
            if self.offline:
                raise ReleaseError(f"no cached release list for {distribution} from {self.source.label} (offline)")
            listing = self.source.releases(key)
            if self.cache is not None and not local:
                self.cache.store_listing(self.source.key, key, listing)
        self._listings[key] = listing
        return listing

    def snapshot(self, distribution: str, release: Release, roots: tuple[str, ...]) -> Snapshot:
        key = (canonicalize_name(distribution), str(release.version), roots)
        cached = self._snapshots.get(key)
        if isinstance(cached, ReleaseError):
            raise cached
        if cached is not None:
            return cached
        try:
            snapshot = self._load(key[0], release, roots)
        except ReleaseError as exc:
            self._snapshots[key] = exc
            raise
        self._snapshots[key] = snapshot
        return snapshot

    def _load(self, distribution: str, release: Release, roots: tuple[str, ...]) -> Snapshot:
        version = str(release.version)
        if self.cache is not None:
            stored = self.cache.snapshot(distribution, version, roots)
            if stored is not None:
                return stored
        if self.offline:
            raise ReleaseError(f"{distribution} {version} is not in the cache (offline)")
        file = release.best_file()
        if file is None:
            raise ReleaseError(f"{distribution} {version} has no wheel or sdist")
        data = self.source.read(distribution, file)
        self.downloads.append(file.filename)
        snapshot = snapshot_from_archive(distribution, version, file.filename, data, roots)
        if self.cache is not None:
            self.cache.store_snapshot(snapshot)
        return snapshot


__all__ = [
    "DEFAULT_INDEX_URL",
    "ApiCache",
    "LocalDirectory",
    "PyPIIndex",
    "Release",
    "ReleaseError",
    "ReleaseFile",
    "ReleaseHistory",
    "ReleaseSource",
    "Snapshot",
    "default_cache_dir",
    "parse_pypi_json",
    "snapshot_from_archive",
]
