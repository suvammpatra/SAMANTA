"""AUTO-FIX: reviewable patches for dependency constraints and evidence-backed API migrations.

Planning never writes outside ``.samanta/fixes/``. A plan lists:

* **fixes**: exact text edits with the findings and evidence behind them,
  shown as a unified diff;
* **manual** items: findings SAMANTA cannot fix safely, each with the reason.

Fix kinds:

* ``constraint``: change a requirement in ``pyproject.toml`` or
  ``requirements*.txt`` so it allows a target version (an upgrade ADVISOR
  recommended or the user chose) or excludes vulnerable versions (raise the
  lower bound to the first fixed release). Only the specifier text inside
  the requirement string changes; quoting, ordering, markers, comments and
  the rest of the file are kept. Rules (docs/auto-fix.md): ``==X`` -> ``==T``;
  a cap ``<N`` / ``<N.M`` keeps its shape (``<T.major+1`` / ``<T.major.T.minor+1``);
  ``~=X.Y`` -> ``~=T.major.T.minor``; anything else is manual;
* ``rename``: replace a removed or deprecated API by its replacement, only
  with evidence (R2 in the blueprint). The old release's deprecation
  message names exactly one replacement that exists in the new release next
  to the old name, and every affected call site still binds to the
  replacement's signature. Or the old name was an alias of an object that
  the new release exposes under exactly one other public name. The edit
  renames the attribute at the reported line, or the imported name (``from
  m import old`` -> ``from m import new as old``, keeping the call sites).

Applying a plan (``apply_plan``) needs an explicit ``approved=True``. It
refuses:

* any file whose content changed since planning (SHA-256);
* symlinks, and paths outside the project root;
* conflicting fixes.

It backs every file up first, under ``.samanta/fixes/<plan>/backup/``, and
writes atomically. ``restore_backup`` puts the originals back,
byte-identical. Nothing is ever committed, pushed, published or deployed.
"""

from __future__ import annotations

import ast
import difflib
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import time
import tokenize
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, Specifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

FIX_DIR = Path(".samanta") / "fixes"
MAX_FILE_BYTES = 5_000_000
BREAKING_CODES = ("api-removed", "call-incompatible", "kind-changed", "signature-changed", "default-changed", "keyword-absorbed",
                  "api-deprecated")


class FixError(ValueError):
    """A plan cannot be made, applied or restored (the message says why; nothing was written)."""


@dataclass
class Edit:
    file: str  # project-relative, '/' separated
    start: int  # offsets into the file's text (read with newline="" so line endings are kept)
    end: int
    old: str
    new: str
    line: int

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Edit:
        return cls(str(data["file"]), int(data["start"]), int(data["end"]), str(data["old"]), str(data["new"]), int(data["line"]))


@dataclass
class Fix:
    kind: str  # constraint | rename
    title: str
    explanation: str
    edits: list[Edit]
    finding_ids: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    status: str = "proposed"  # proposed | conflict
    conflicts_with: list[str] = field(default_factory=list)
    validated: bool | None = None
    validation: str | None = None
    target: str | None = None  # constraint fixes: the version the new requirement must allow

    @property
    def id(self) -> str:
        key = [self.kind, self.title, [e.to_dict() for e in self.edits]]
        return hashlib.sha256(json.dumps(key, sort_keys=True).encode("utf-8")).hexdigest()[:12]

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "title": self.title, "explanation": self.explanation, "status": self.status,
                "files": sorted({e.file for e in self.edits}), "finding_ids": self.finding_ids, "evidence": self.evidence,
                "conflicts_with": self.conflicts_with, "validated": self.validated, "validation": self.validation,
                "target": self.target, "edits": [e.to_dict() for e in self.edits]}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Fix:
        return cls(str(data["kind"]), str(data["title"]), str(data["explanation"]), [Edit.from_dict(e) for e in data["edits"]],
                   list(data.get("finding_ids", [])), list(data.get("evidence", [])), str(data.get("status", "proposed")),
                   list(data.get("conflicts_with", [])), data.get("validated"), data.get("validation"), data.get("target"))


@dataclass
class ManualItem:
    subject: str
    reason: str
    finding_id: str | None = None
    code: str | None = None
    locations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [])}


@dataclass
class FixPlan:
    project_dir: Path
    fixes: list[Fix] = field(default_factory=list)
    manual: list[ManualItem] = field(default_factory=list)
    hashes: dict[str, str] = field(default_factory=dict)  # file -> sha256 at planning time
    notes: list[str] = field(default_factory=list)
    created: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))

    @property
    def id(self) -> str:
        key = [[f.id for f in self.fixes], sorted(self.hashes.items())]
        return hashlib.sha256(json.dumps(key).encode("utf-8")).hexdigest()[:12]

    @property
    def applicable(self) -> list[Fix]:
        return [f for f in self.fixes if f.status == "proposed"]

    def diff(self, fix_ids: Sequence[str] | None = None) -> str:
        """Unified diff of every applicable fix, or of ``fix_ids`` (conflicting ones are left out), against the files now."""
        by_file: dict[str, list[Edit]] = {}
        for fix in self.applicable:
            if fix_ids is None or fix.id in fix_ids:
                for edit in fix.edits:
                    by_file.setdefault(edit.file, []).append(edit)
        return "".join(_unified(rel, _read_text(self.project_dir / rel), _apply_edits(_read_text(self.project_dir / rel), edits))
                       for rel, edits in sorted(by_file.items()))

    @property
    def applied(self) -> bool:
        """Whether the saved plan's application is in effect (a backup exists and was not restored)."""
        return (self.project_dir / FIX_DIR / self.id / "backup.json").is_file()

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "fix-plan",
            "samanta_version": __version__,
            "schema_version": 1,
            "id": self.id,
            "created": self.created,
            "project": {"dir": str(self.project_dir)},
            "summary": {"fixes": len(self.fixes), "applicable": len(self.applicable),
                        "conflicts": sum(1 for f in self.fixes if f.status == "conflict"), "manual": len(self.manual),
                        "files": sorted({e.file for f in self.applicable for e in f.edits})},
            "fixes": [f.to_dict() for f in self.fixes],
            "manual": [m.to_dict() for m in self.manual],
            "hashes": self.hashes,
            "notes": self.notes,
            "applied": self.applied,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], project_dir: Path | None = None) -> FixPlan:
        if data.get("kind") != "fix-plan":
            raise FixError("not a SAMANTA fix plan")
        plan = cls(Path(project_dir or data["project"]["dir"]), [Fix.from_dict(f) for f in data.get("fixes", [])],
                   [ManualItem(**{k: m[k] for k in ("subject", "reason", "finding_id", "code", "locations") if k in m}) for m in data.get("manual", [])],
                   dict(data.get("hashes", {})), list(data.get("notes", [])), str(data.get("created", "")))
        return plan


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def _read_text(path: Path) -> str:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise FixError(f"{path} is larger than {MAX_FILE_BYTES} bytes")
    with path.open("r", encoding="utf-8", newline="") as handle:
        return handle.read()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _apply_edits(text: str, edits: Iterable[Edit]) -> str:
    for edit in sorted(edits, key=lambda e: e.start, reverse=True):
        if text[edit.start:edit.end] != edit.old:
            raise FixError(f"{edit.file}:{edit.line}: the text to replace is not where the plan expects it")
        text = text[:edit.start] + edit.new + text[edit.end:]
    return text


def _line_offsets(text: str) -> list[int]:
    offsets, total = [0], 0
    for line in text.splitlines(keepends=True):
        total += len(line)
        offsets.append(total)
    return offsets


def _offset(text: str, offsets: list[int], line: int, byte_col: int) -> int:
    """Character offset of (1-based line, UTF-8 byte column), as reported by ``ast``."""
    start = offsets[line - 1]
    line_text = text[start:offsets[line]] if line < len(offsets) else text[start:]
    return start + len(line_text.encode("utf-8")[:byte_col].decode("utf-8", errors="strict"))


# ---------------------------------------------------------------------------
# Constraints
# ---------------------------------------------------------------------------

_PREFIX = re.compile(r"^\s*[A-Za-z0-9][A-Za-z0-9._-]*\s*(\[[^\]]*\])?\s*")


def allow_version(specifier: str, target: str) -> tuple[str | None, str]:
    """A specifier that keeps the shape of ``specifier`` and allows ``target`` (None + reason when no safe rule applies)."""
    try:
        spec, version = SpecifierSet(specifier), Version(target)
    except (InvalidSpecifier, InvalidVersion) as exc:
        return None, f"cannot parse: {exc}"
    if spec.contains(version, prereleases=True):
        return specifier, "already allowed"
    out, reasons = [], []
    for clause in _clauses(specifier):
        if Specifier(clause).contains(version, prereleases=True):
            out.append(clause)
            continue
        op, value = Specifier(clause).operator, Specifier(clause).version
        if op in ("==", "==="):
            if "*" in value:
                new = f"=={version.major}.{version.minor}.*" if value.count(".") >= 2 else f"=={version.major}.*"
            else:
                new = f"{op}{target}"
        elif op in ("<", "<="):
            new = _cap(value, version)
            if new is None:
                return None, f"the cap {clause} has no recognisable shape (major or minor); change it by hand"
        elif op == "~=":
            parts = value.split(".")
            new = f"~={'.'.join(str(x) for x in version.release[:len(parts)])}"
            if not Specifier(new).contains(version, prereleases=True):
                return None, f"{clause} cannot be moved to {target} keeping its shape"
        elif op == "!=":
            return None, f"{clause} excludes exactly {target}: a deliberate exclusion, not changed automatically"
        else:
            return None, f"{clause} excludes {target} from below (a downgrade): not changed automatically"
        reasons.append(f"{clause} -> {new}")
        out.append(new)
    result = ",".join(out)
    if not SpecifierSet(result).contains(version, prereleases=True):
        return None, f"no single-clause rule makes {specifier} allow {target}"
    return result, "; ".join(reasons)


def raise_floor(specifier: str, minimum: str) -> tuple[str | None, str]:
    """A specifier that excludes every version below ``minimum`` and still allows it (for security fixes)."""
    try:
        version = Version(minimum)
        SpecifierSet(specifier)
    except (InvalidSpecifier, InvalidVersion) as exc:
        return None, f"cannot parse: {exc}"
    out, reasons, has_floor = [], [], False
    for clause in _clauses(specifier):
        spec = Specifier(clause)
        if spec.operator in (">=", ">"):
            if Version(spec.version) >= version:
                out.append(clause)
                has_floor = True
            else:
                reasons.append(f"{clause} -> >={minimum}")
                out.append(f">={minimum}")
                has_floor = True
        elif spec.operator == "~=":
            floor = Version(spec.version)
            cap = _compatible_cap(spec.version)
            if floor >= version:
                out.append(clause)
                has_floor = True
            elif cap is not None and version < Version(cap):
                reasons.append(f"{clause} -> >={minimum},<{cap}")
                out += [f">={minimum}", f"<{cap}"]
                has_floor = True
            else:
                return None, f"{clause} does not allow {minimum}"
        elif spec.operator in ("==", "===") and "*" not in spec.version:
            if Version(spec.version) < version:
                reasons.append(f"{clause} -> =={minimum}")
                out.append(f"=={minimum}")
            else:
                out.append(clause)
            has_floor = True
        else:
            out.append(clause)
    if not has_floor:
        out.append(f">={minimum}")
        reasons.append(f"added >={minimum}")
    if not reasons:
        return specifier, "already excludes every version below the fixed one"
    result = ",".join(out)
    if not SpecifierSet(result).contains(version, prereleases=True):
        return None, f"{specifier} with the raised floor would not allow {minimum} (a cap excludes it)"
    return result, "; ".join(reasons) or "already excludes vulnerable versions"


def _clauses(specifier: str) -> list[str]:
    return [c.strip() for c in specifier.split(",") if c.strip()]


def _cap(value: str, target: Version) -> str | None:
    release = Version(value).release
    trimmed = list(release)
    while len(trimmed) > 1 and trimmed[-1] == 0:
        trimmed.pop()
    if len(trimmed) == 1:
        return f"<{target.major + 1}"
    if len(trimmed) == 2:
        return f"<{target.major}.{target.minor + 1}"
    return None


def _compatible_cap(value: str) -> str | None:
    release = Version(value).release
    if len(release) < 2:
        return None
    head = list(release[:-1])
    head[-1] += 1
    return ".".join(str(x) for x in head)


def _requirement_edit(root: Path, info: Any, new_spec: str) -> tuple[Edit | None, str]:
    """The edit that replaces the specifier inside ``info.requirement`` where it is written (exactly one occurrence)."""
    file = info.source.split(" ")[0]
    path = root / file
    text = _read_text(path)
    req_text = info.requirement
    head, sep, marker = req_text.partition(";")
    match = _PREFIX.match(head)
    if match is None or "@" in head:
        return None, f"{req_text!r} is not a plain name+specifier requirement"
    spec_part = head[match.end():]
    trailing = spec_part[len(spec_part.rstrip()):]
    core = spec_part.strip()
    wrapped = core.startswith("(") and core.endswith(")")
    new_core = f"({new_spec})" if wrapped else new_spec
    new_text = head[:match.end()] + new_core + trailing + sep + marker
    positions = [m.start() for m in re.finditer(re.escape(req_text), text)]
    if file.endswith(".toml"):
        positions = [p for p in positions if p > 0 and text[p - 1] in "\"'" and text[p + len(req_text):p + len(req_text) + 1] in "\"'"]
    if len(positions) != 1:
        return None, f"{req_text!r} occurs {len(positions)} times in {file}; change it by hand"
    start = positions[0]
    return Edit(file, start, start + len(req_text), req_text, new_text, text.count("\n", 0, start) + 1), ""


def _written_specifier(requirement: str) -> str:
    """The specifier exactly as written in a requirement (clause order and spelling kept; parentheses removed)."""
    head = requirement.partition(";")[0]
    match = _PREFIX.match(head)
    core = head[match.end():].strip() if match else ""
    return core[1:-1].strip() if core.startswith("(") and core.endswith(")") else core


def constraint_fixes(root: Path, targets: Mapping[str, tuple[str, str, list[str]]], plan: FixPlan) -> None:
    """``targets``: distribution -> (mode, version, finding ids); mode ``allow`` (an upgrade) or ``floor`` (a security minimum)."""
    from samanta.analyzers.dependency import analyze_project

    deps = analyze_project(root)
    for name, (mode, version, finding_ids) in sorted(targets.items()):
        declared = [d for d in deps.dependencies if d.name == canonicalize_name(name)]
        if not declared:
            plan.manual.append(ManualItem(name, f"{name} is not declared in pyproject.toml or requirements*.txt: nothing to edit",
                                          finding_ids[0] if finding_ids else None))
            continue
        for info in declared:
            if not info.source.split(" ")[0].endswith((".toml", ".txt")):
                continue
            current = _written_specifier(info.requirement)
            new, why = (allow_version(current, version) if mode == "allow" else raise_floor(current, version)) if current else (
                (None, "no specifier: already allows every version") if mode == "allow" else (f">={version}", f"added >={version}"))
            if new is None and mode == "floor" and current:
                # A cap excludes the fixed version: lift the cap the same way an upgrade would, then raise the floor.
                lifted, lift_why = allow_version(current, version)
                if lifted is not None:
                    floored, floor_why = raise_floor(lifted, version)
                    if floored is not None:
                        new, why = floored, f"{lift_why}; then {floor_why}"
            if new is None:
                if why.startswith("no specifier"):
                    continue
                plan.manual.append(ManualItem(name, f"{info.source}: {why}", finding_ids[0] if finding_ids else None))
                continue
            if new == current:
                continue
            edit, problem = _requirement_edit(root, info, new)
            if edit is None:
                plan.manual.append(ManualItem(name, f"{info.source}: {problem}", finding_ids[0] if finding_ids else None))
                continue
            goal = f"allow {name} {version}" if mode == "allow" else f"exclude {name} versions below {version} (known vulnerabilities)"
            plan.fixes.append(Fix(
                "constraint", f"{info.source}: {name}{current or ''} -> {name}{new}",
                f"{goal}: {why}. Only the specifier changes; the rest of the requirement and the file are kept.",
                [edit], finding_ids, [f"declared in {info.source}: {info.requirement}"], target=version))


# ---------------------------------------------------------------------------
# API renames
# ---------------------------------------------------------------------------

_QUOTED = re.compile(r"[`'\"]([A-Za-z_][A-Za-z0-9_.]*)(?:\(\))?[`'\"]")


def _replacement(api: str, old_index: Any, new_index: Any, from_label: str, to_label: str) -> tuple[str | None, str]:
    """The evidence-backed replacement of ``api`` in the new release, or None with the reason."""
    from samanta.analyzers.api_index import FOUND

    parent, _, last = api.rpartition(".")
    before = old_index.resolve(api)
    after_deprecated = new_index.resolve(api)
    messages = []
    for resolution, label in ((before, from_label), (after_deprecated, to_label)):
        if resolution.status == FOUND and resolution.symbol is not None and resolution.symbol.deprecated:
            messages.append((resolution.symbol.deprecated, label))
    candidates: dict[str, str] = {}
    for message, label in messages:
        for name in _QUOTED.findall(message):
            simple = name.rsplit(".", 1)[-1]
            if simple == last:
                continue
            target = f"{parent}.{simple}" if parent else simple
            if new_index.resolve(target).status == FOUND:
                candidates[target] = f"{label} deprecation message: {message[:160]!r}"
    if len(candidates) == 1:
        return next(iter(candidates.items()))
    if len(candidates) > 1:
        return None, f"the deprecation message names several replacements ({', '.join(sorted(candidates))})"
    if before.status == FOUND and before.canonical and before.canonical != api:
        same = [n for n in _siblings(new_index, parent) if n != api and new_index.resolve(n).canonical == before.canonical]
        if len(same) == 1:
            return same[0], f"{from_label}: {api} was an alias of {before.canonical}, which {to_label} exposes as {same[0]}"
        if len(same) > 1:
            return None, f"{before.canonical} is exposed under several names: {', '.join(same)}"
    return None, "neither release names a replacement (no deprecation message naming one, no alias of a surviving object)"


def _siblings(index: Any, parent: str) -> list[str]:
    from samanta.analyzers.api_index import FOUND

    resolution = index.resolve(parent)
    if resolution.status != FOUND or resolution.symbol is None:
        info = index.module(parent)
        return [f"{parent}.{n}" for n in sorted(info.names)] if info is not None else []
    return [f"{parent}.{m}" for m in sorted(resolution.symbol.members)]


def _calls_bind(index: Any, target: str, usage: Any) -> tuple[bool, str]:
    from samanta.analyzers.api_index import call_compatibility

    resolution = index.resolve(target)
    for ref in (usage.references if usage is not None else []):
        if ref.kind == "call":
            ok, why = call_compatibility(index, resolution, ref.positional, ref.keywords, ref.star_args)
            if ok is not True:
                return False, f"the call at {ref.file}:{ref.line} {'does not bind' if ok is False else 'cannot be checked'} against {target}: {why}"
    return True, ""


def _rename_edits(root: Path, api: str, new_api: str, locations: Sequence[str]) -> tuple[list[Edit], str]:
    old_last, new_last = api.rsplit(".", 1)[-1], new_api.rsplit(".", 1)[-1]
    module = api.rsplit(".", 1)[0]
    edits: list[Edit] = []
    by_file: dict[str, set[int]] = {}
    for loc in locations:
        file, _, line = loc.rpartition(":")
        if line.isdigit():
            by_file.setdefault(file, set()).add(int(line))
    for rel, lines in sorted(by_file.items()):
        path = root / rel
        try:
            text = _read_text(path)
            tree = ast.parse(text, filename=rel)
        except (OSError, SyntaxError, ValueError, FixError) as exc:
            return [], f"{rel} could not be parsed ({exc})"
        offsets = _line_offsets(text)
        # ``from module import old [as alias]``: rewriting the import keeps the bound name, so a bare use of that
        # name (``old(...)`` / ``alias(...)``) needs no edit of its own, as long as the import itself is rewritten.
        imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == module and n.level == 0
                   and any(a.name == old_last for a in n.names)]
        bound = {a.asname or a.name for n in imports for a in n.names if a.name == old_last}
        bare_lines = {n.lineno for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id in bound}
        needs_import = False
        for line in sorted(lines):
            found: list[Edit] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr == old_last and node.end_lineno == line and node.end_col_offset is not None:
                    end = _offset(text, offsets, line, node.end_col_offset)
                    start = end - len(old_last)
                    if text[start:end] == old_last:
                        found.append(Edit(rel, start, end, old_last, new_last, line))
                elif isinstance(node, ast.ImportFrom) and node.lineno <= line <= (node.end_lineno or node.lineno) and node.module == module:
                    found += _import_edits(text, offsets, rel, node, old_last, new_last)
            if not found and line in bare_lines:
                needs_import = True  # a use of the imported name: covered by the import's rewrite
                continue
            if len(found) != 1:
                return [], (f"{rel}:{line}: {len(found)} candidate places for {old_last}; renamed only when there is exactly one"
                            if found else f"{rel}:{line}: {old_last} was not found as an attribute or import at this line")
            edits += found
        if needs_import:
            if len(imports) != 1:
                return [], f"{rel}: {old_last} is imported {len(imports)} times from {module}; renamed only when there is exactly one import"
            for edit in _import_edits(text, offsets, rel, imports[0], old_last, new_last):
                if not any(e.file == edit.file and e.start == edit.start for e in edits):
                    edits.append(edit)
    return edits, ""


def _import_edits(text: str, offsets: list[int], rel: str, node: ast.ImportFrom, old: str, new: str) -> list[Edit]:
    """``from m import old`` -> ``from m import new as old`` (call sites keep working); ``old as x`` -> ``new as x``."""
    start = offsets[node.lineno - 1]
    end = offsets[node.end_lineno] if node.end_lineno is not None and node.end_lineno < len(offsets) else len(text)
    segment = text[start:end]
    out = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(segment).readline))
    except (tokenize.TokenError, SyntaxError):
        return []
    names = [t for t in tokens if t.type == tokenize.NAME]
    after_import = next((i for i, t in enumerate(names) if t.string == "import"), len(names))
    for i, tok in enumerate(names):
        if i <= after_import or tok.string != old or names[i - 1].string == "as":
            continue  # the module path, or an alias name (``x as old``): not the imported name
        aliased = i + 1 < len(names) and names[i + 1].string == "as"
        line_start = _line_offsets(segment)[tok.start[0] - 1]
        offset = start + line_start + tok.start[1]
        replacement = new if aliased else f"{new} as {old}"
        out.append(Edit(rel, offset, offset + len(old), old, replacement, node.lineno + tok.start[0] - 1))
    return out


def rename_fixes(root: Path, break_reports: Iterable[Any], history: Any, plan: FixPlan, surface: Any = None) -> set[str]:
    """Rename fixes for BREAK findings; returns the ids of the findings a fix covers."""
    from samanta.analyzers.api_surface import analyze_surface
    from samanta.analyzers.breaking import _roots
    from samanta.analyzers.releases import ReleaseError

    covered: set[str] = set()
    for report in break_reports:
        doc = report.to_dict() if hasattr(report, "to_dict") else report
        dist = doc["distribution"]
        candidates = [f for f in doc["findings"] if f["code"] in ("api-removed", "api-deprecated")]
        if not candidates or history is None:
            continue
        roots = tuple(doc.get("import_names") or _roots(dist, None))
        try:
            releases = {str(r.version): r for r in history.releases(dist)}
            old_index = history.snapshot(dist, releases[doc["from"]["version"]], roots).index()
            new_index = history.snapshot(dist, releases[doc["to"]["version"]], roots).index()
        except (ReleaseError, KeyError) as exc:
            plan.notes.append(f"{dist}: releases not available for rename evidence ({exc})")
            continue
        mapped = analyze_surface(root, import_hints={r: dist for r in roots}, indexes={dist: old_index})
        usage = mapped.dependencies.get(dist)
        for finding in candidates:
            api = finding["subject"]
            replacement, why = _replacement(api, old_index, new_index, f"{dist} {doc['from']['version']}", f"{dist} {doc['to']['version']}")
            if replacement is None:
                if finding["code"] == "api-removed":
                    plan.manual.append(ManualItem(api, f"no evidence-backed replacement: {why}", finding["id"], finding["code"],
                                                  _loc_strings(finding)))
                continue
            ok, problem = _calls_bind(new_index, replacement, usage.apis.get(api) if usage is not None else None)
            if not ok:
                plan.manual.append(ManualItem(api, f"{replacement} is named as the replacement, but {problem}", finding["id"], finding["code"],
                                              _loc_strings(finding)))
                continue
            edits, problem = _rename_edits(root, api, replacement, _loc_strings(finding))
            if not edits:
                plan.manual.append(ManualItem(api, f"replacement {replacement} found, but {problem}", finding["id"], finding["code"],
                                              _loc_strings(finding)))
                continue
            plan.fixes.append(Fix(
                "rename", f"{api} -> {replacement}",
                f"{api} is {'removed' if finding['code'] == 'api-removed' else 'deprecated'} in {dist} {doc['to']['version']}; evidence: {why}; "
                f"every call site binds to {replacement}'s signature",
                edits, [finding["id"]], [why]))
            covered.add(finding["id"])
    return covered


def _loc_strings(finding: Mapping[str, Any]) -> list[str]:
    return [f"{loc['file']}:{loc['line']}" if isinstance(loc, dict) else str(loc) for loc in finding.get("locations", [])]


# ---------------------------------------------------------------------------
# Planning, conflicts, validation
# ---------------------------------------------------------------------------

def plan_fixes(
    project_dir: str | os.PathLike[str],
    *,
    break_reports: Iterable[Any] = (),
    history: Any = None,
    upgrades: Mapping[str, str] | None = None,
    security: Any = None,
    findings: Iterable[Any] = (),
) -> FixPlan:
    """Plan fixes for BREAK findings (renames), upgrades (``{dist: version}`` to allow) and SECURITY findings (raise floors).

    Other breaking findings, and anything a fix cannot cover with evidence,
    become manual items. Nothing is written.
    """
    root = Path(project_dir).resolve()
    plan = FixPlan(root)
    reports = list(break_reports)
    covered = rename_fixes(root, reports, history, plan)
    targets: dict[str, tuple[str, str, list[str]]] = {}
    for name, version in (upgrades or {}).items():
        targets[canonicalize_name(name)] = ("allow", version, [])
    if security is not None:
        sec_findings = security.findings if hasattr(security, "findings") else security
        for item in sec_findings:
            data = item.to_dict() if hasattr(item, "to_dict") else item
            remediation = (data.get("data") or {}).get("remediation") or {}
            if data.get("code") == "vulnerable-dependency" and remediation.get("action") == "upgrade":
                minimum = remediation["to"].removeprefix(">=")
                name = data["distribution"]
                previous = targets.get(name)
                if previous is None or (previous[0] == "floor" and Version(minimum) > Version(previous[1])):
                    ids = (previous[2] if previous else []) + [data["id"]]
                    targets[name] = ("floor", minimum, ids)
                elif previous[0] == "floor":
                    previous[2].append(data["id"])
            elif data.get("code") == "vulnerable-dependency":
                plan.manual.append(ManualItem(data["subject"], f"{data['distribution']}: {remediation.get('reason', 'no fixed version')}",
                                              data["id"], data["code"]))
    constraint_fixes(root, targets, plan)
    seen_manual = {m.finding_id for m in plan.manual}
    for report in reports:
        doc = report.to_dict() if hasattr(report, "to_dict") else report
        for finding in doc["findings"]:
            if finding["code"] in BREAKING_CODES and finding["code"] != "api-deprecated" and finding["id"] not in covered | seen_manual:
                plan.manual.append(ManualItem(finding["subject"], _manual_reason(finding["code"]), finding["id"], finding["code"],
                                              _loc_strings(finding)))
    for item in findings:
        data = item.to_dict() if hasattr(item, "to_dict") else item
        if data["id"] not in covered | {m.finding_id for m in plan.manual} and data["code"] in BREAKING_CODES and data["code"] != "api-deprecated":
            plan.manual.append(ManualItem(data["subject"], _manual_reason(data["code"]), data["id"], data["code"], _loc_strings(data)))
    _conflicts(plan)
    for rel in sorted({e.file for f in plan.fixes for e in f.edits}):
        plan.hashes[rel] = _sha256(root / rel)
    return plan


def _manual_reason(code: str) -> str:
    return {
        "call-incompatible": "the call no longer binds: which argument to change depends on what the call means (no safe automatic rewrite)",
        "kind-changed": "the API became a different kind of object: how to adapt depends on its use",
        "signature-changed": "the signature changed and the call is indirect: adapt by hand",
        "default-changed": "a default changed: pass the old default explicitly if the old behaviour is wanted (a decision, not a rewrite)",
        "keyword-absorbed": "the keyword is only accepted through **kwargs now: check the library's documentation",
        "api-removed": "no evidence-backed replacement",
    }.get(code, "no automatic fix for this finding")


def _conflicts(plan: FixPlan) -> None:
    for i, a in enumerate(plan.fixes):
        for b in plan.fixes[i + 1:]:
            if any(x.file == y.file and x.start < y.end and y.start < x.end for x in a.edits for y in b.edits):
                for one, other in ((a, b), (b, a)):
                    one.status = "conflict"
                    if other.id not in one.conflicts_with:
                        one.conflicts_with.append(other.id)


def validate_plan(plan: FixPlan, *, break_reports: Iterable[Any] = (), history: Any = None) -> FixPlan:
    """Apply the plan to a temporary copy of the project and check each fix there; the project itself is not touched.

    Constraint fixes: the new requirement parses and allows its target.
    Rename fixes: BREAK on the patched copy no longer reports the finding the
    fix covers, and reports no new breaking finding at the edited lines (one
    the original report already had, for another API on the same line, is
    not new).
    """
    from samanta.analyzers.breaking import BreakError, analyze_break

    reports = {(r.to_dict() if hasattr(r, "to_dict") else r)["distribution"]: (r.to_dict() if hasattr(r, "to_dict") else r) for r in break_reports}
    with tempfile.TemporaryDirectory(prefix="samanta-fix-") as scratch:
        copy = Path(scratch) / "project"
        shutil.copytree(plan.project_dir, copy, ignore=shutil.ignore_patterns(".git", ".samanta", ".venv", "venv", "node_modules", "__pycache__", ".tox"),
                        symlinks=True)
        by_file: dict[str, list[Edit]] = {}
        for fix in plan.applicable:
            for edit in fix.edits:
                by_file.setdefault(edit.file, []).append(edit)
        for rel, edits in by_file.items():
            target = copy / rel
            patched = _apply_edits(_read_text(target), edits)  # read before opening for writing (which truncates)
            with target.open("w", encoding="utf-8", newline="") as handle:
                handle.write(patched)
        rechecked: dict[str, Any] = {}
        for fix in plan.applicable:
            if fix.kind == "constraint":
                fix.validated, fix.validation = _validate_constraint(fix)
                continue
            dist = next((d for d, doc in reports.items() if any(f["id"] in fix.finding_ids for f in doc["findings"])), None)
            if dist is None or history is None:
                fix.validated, fix.validation = None, "not validated: the BREAK report or release data is not available"
                continue
            doc = reports[dist]
            if dist not in rechecked:
                try:
                    rechecked[dist] = analyze_break(copy, dist, from_version=doc["from"]["version"], to_version=doc["to"]["version"], history=history)
                except BreakError as exc:
                    rechecked[dist] = exc
            result = rechecked[dist]
            if isinstance(result, BreakError):
                fix.validated, fix.validation = None, f"not validated: {result}"
                continue
            old_api = fix.title.split(" -> ")[0]
            lines = {(e.file, e.line) for e in fix.edits}
            still = [f for f in result.findings if f.subject == old_api and f.code in BREAKING_CODES]
            before = {(f["code"], f["subject"]) for f in doc["findings"]}  # findings on other APIs that the original report already had
            new_problems = [f for f in result.breaking
                            if f.subject != old_api and (f.code, f.subject) not in before
                            and any((loc.file, loc.line) in lines for loc in f.locations)]
            fix.validated = not still and not new_problems
            fix.validation = ("BREAK on the patched copy: the finding is gone and no breaking finding is reported at the edited lines"
                              if fix.validated else
                              f"BREAK on the patched copy still reports: {'; '.join(f.message for f in (still + new_problems)[:3])}")
    return plan


def _validate_constraint(fix: Fix) -> tuple[bool, str]:
    edit = fix.edits[0]
    try:
        requirement = Requirement(edit.new)
    except InvalidRequirement as exc:
        return False, f"the new requirement does not parse: {exc}"
    if fix.target is None:
        return True, "the new requirement parses"
    ok = requirement.specifier.contains(Version(fix.target), prereleases=True)
    return ok, f"{requirement} {'allows' if ok else 'does not allow'} {fix.target}"


# ---------------------------------------------------------------------------
# Saving, applying, restoring
# ---------------------------------------------------------------------------

def save_plan(plan: FixPlan) -> Path:
    """Write ``plan.json`` and ``changes.patch`` under ``.samanta/fixes/<id>/`` (the only place planning writes)."""
    directory = plan.project_dir / FIX_DIR / plan.id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "plan.json").write_text(json.dumps(plan.to_dict(), indent=2), encoding="utf-8")
    (directory / "changes.patch").write_text(plan.diff(), encoding="utf-8", newline="")
    return directory


def load_plan(project_dir: str | os.PathLike[str], plan_id: str) -> FixPlan:
    if not re.fullmatch(r"[0-9a-f]{12}", plan_id):
        raise FixError(f"invalid plan id {plan_id!r}")
    root = Path(project_dir).resolve()
    path = root / FIX_DIR / plan_id / "plan.json"
    if not path.is_file():
        raise FixError(f"no plan {plan_id} in {root / FIX_DIR}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FixError(f"plan {plan_id} is unreadable: {exc}") from exc
    return FixPlan.from_dict(data, root)


def _safe_target(root: Path, rel: str) -> Path:
    candidate = root / rel
    if Path(rel).is_absolute() or ".." in Path(rel).parts:
        raise FixError(f"{rel}: not a relative path inside the project")
    current = root
    for part in Path(rel).parts:
        current = current / part
        if current.is_symlink():
            raise FixError(f"{rel}: {current} is a symbolic link; refusing to write through it")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise FixError(f"{rel}: resolves outside the project ({resolved})")
    return resolved


def _replace_atomically(path: Path, data: bytes, mode_from: Path | None = None) -> None:
    """Write ``data`` to a new, exclusively created file next to ``path``, then rename it over ``path``.

    ``mkstemp`` picks an unused random name with ``O_EXCL``, so a file or
    symbolic link planted under a predictable temporary name is never
    written through.
    """
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".samanta-tmp")
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        mode_source = mode_from if mode_from is not None else path
        if mode_source.exists():
            shutil.copymode(mode_source, temp)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _unified(rel: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True), fromfile=f"a/{rel}", tofile=f"b/{rel}"))


@dataclass
class StagedApplication:
    """What applying a plan would write, after every check passed (nothing written yet)."""

    plan: FixPlan
    fixes: list[Fix]
    files: dict[str, tuple[Path, str, str]]  # relative path -> (absolute path, current text, new text)

    def diff(self) -> str:
        return "".join(_unified(rel, old, new) for rel, (_, old, new) in sorted(self.files.items()))


def stage_plan(plan: FixPlan, fix_ids: Sequence[str] | None = None) -> StagedApplication:
    """Run every check ``apply_plan`` runs and compute the new file contents, without writing.

    Checked, in order: the fix ids, that the plan is not already applied, the
    paths (inside the project, no symbolic links), and that each file still
    has the hash it had when the plan was made.
    """
    root = plan.project_dir.resolve()
    chosen = [f for f in plan.applicable if fix_ids is None or f.id in fix_ids]
    if fix_ids is not None and len(chosen) != len(set(fix_ids)):
        unknown = sorted(set(fix_ids) - {f.id for f in plan.applicable})
        raise FixError(f"not applicable fix id(s): {', '.join(unknown)}")
    if not chosen:
        raise FixError("the plan has no applicable fix")
    backup = root / FIX_DIR / plan.id / "backup"
    if plan.applied or (backup.exists() and any(backup.iterdir())):
        raise FixError(f"plan {plan.id} is already applied (its backup is in {backup}); restore it first: samanta fix --restore {plan.id}")
    by_file: dict[str, list[Edit]] = {}
    for fix in chosen:
        for edit in fix.edits:
            by_file.setdefault(edit.file, []).append(edit)
    files: dict[str, tuple[Path, str, str]] = {}
    for rel, edits in sorted(by_file.items()):
        path = _safe_target(root, rel)
        if _sha256(path) != plan.hashes.get(rel):
            raise FixError(f"{rel} changed since the plan was made; make a new plan")
        text = _read_text(path)
        files[rel] = (path, text, _apply_edits(text, edits))
    return StagedApplication(plan, chosen, files)


def apply_plan(plan: FixPlan, *, approved: bool = False, fix_ids: Sequence[str] | None = None) -> dict[str, Any]:
    """Apply the plan's applicable fixes (or only ``fix_ids``). Requires ``approved=True``; checks everything before writing."""
    if not approved:
        raise FixError("applying fixes needs explicit approval (approved=True, or --yes / an interactive confirmation)")
    staged_plan = stage_plan(plan, fix_ids)
    chosen = staged_plan.fixes
    staged = {rel: (path, new) for rel, (path, _, new) in staged_plan.files.items()}
    backup = plan.project_dir.resolve() / FIX_DIR / plan.id / "backup"
    for rel, (path, _) in staged.items():
        target = backup / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    after = {rel: hashlib.sha256(text.encode("utf-8")).hexdigest() for rel, (_, text) in staged.items()}
    (backup.parent / "backup.json").write_text(json.dumps({"files": {rel: plan.hashes[rel] for rel in staged}, "applied_hashes": after,
                                                           "fixes": [f.id for f in chosen],
                                                           "applied": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, indent=2), encoding="utf-8")
    for path, text in staged.values():
        _replace_atomically(path, text.encode("utf-8"))
    return {"plan": plan.id, "applied": [f.id for f in chosen], "files": sorted(staged), "backup": str(backup)}


def restore_backup(project_dir: str | os.PathLike[str], plan_id: str, *, approved: bool = False, force: bool = False) -> dict[str, Any]:
    """Put back the files a plan's application changed (byte-identical copies from its backup).

    A file edited after the plan was applied is not overwritten (that would
    discard the later edits) unless ``force``; nothing is restored then.
    """
    if not approved:
        raise FixError("restoring needs explicit approval (approved=True, or --yes / an interactive confirmation)")
    root = Path(project_dir).resolve()
    if not re.fullmatch(r"[0-9a-f]{12}", plan_id):
        raise FixError(f"invalid plan id {plan_id!r}")
    manifest = root / FIX_DIR / plan_id / "backup.json"
    if not manifest.is_file():
        raise FixError(f"plan {plan_id} has no backup (it was not applied)")
    try:
        record = json.loads(manifest.read_text(encoding="utf-8"))
        files = dict(record["files"])
        applied = dict(record.get("applied_hashes", {}))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise FixError(f"plan {plan_id}: unreadable backup manifest: {exc}") from exc
    checked = []
    for rel in sorted(files):
        source = root / FIX_DIR / plan_id / "backup" / rel
        target = _safe_target(root, rel)
        if not source.is_file():
            raise FixError(f"backup of {rel} is missing")
        if not force and rel in applied and (not target.is_file() or _sha256(target) != applied[rel]):
            raise FixError(f"{rel} was changed after the plan was applied; restoring would discard those changes (use --force to restore anyway)")
        checked.append((rel, source, target))
    restored = []
    for rel, source, target in checked:
        _replace_atomically(target, source.read_bytes(), mode_from=source)
        restored.append(rel)
    shutil.rmtree(root / FIX_DIR / plan_id / "backup")
    manifest.unlink()
    return {"plan": plan_id, "restored": restored}


__all__ = [
    "Edit",
    "Fix",
    "FixError",
    "FixPlan",
    "ManualItem",
    "StagedApplication",
    "allow_version",
    "apply_plan",
    "load_plan",
    "plan_fixes",
    "raise_floor",
    "restore_backup",
    "save_plan",
    "stage_plan",
    "validate_plan",
]
