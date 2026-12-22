# AUTO-FIX: which edits would make this upgrade or security fix, and can they be applied safely?

> Status: new in the 2.0 development line (not in 1.0.0). Command, Python
> API and JSON fields may still change before 2.0.0 is released.

`samanta fix` turns BREAK and SECURITY findings into a **plan**: exact text
edits, shown as a unified diff, each with the findings and evidence behind
it. Anything it cannot fix with evidence is listed as a **manual** item with
the reason. Planning writes only under `.samanta/fixes/`. Project files
change only on `samanta fix --apply`, after confirmation, with a backup that
`--restore` puts back.

```console
$ samanta fix toolkit --to 2.0 --find-links ../wheels --offline --validate -v
SAMANTA fix plan 7ad078b5c58e: 2 applicable fix(es), 0 conflict(s), 1 manual item(s)

  [a61c8e774c21] proposed  rename     toolkit.old_name -> toolkit.new_name
      toolkit.old_name is removed in toolkit 2.0; evidence: toolkit 1.1 deprecation message: "warns DeprecationWarning: 'old_name' is deprecated, use 'new_name' instead"; every call site binds to toolkit.new_name's signature
      validation: passed: BREAK on the patched copy: the finding is gone and no breaking finding is reported at the edited lines
  [0a5b489641a5] proposed  constraint pyproject.toml [project.dependencies]: toolkit>=1.0,<2 -> toolkit>=1.0,<3
      allow toolkit 2.0: <2 -> <3. Only the specifier changes; the rest of the requirement and the file are kept.
      validation: passed: toolkit<3,>=1.0 allows 2.0
  manual: toolkit.fetch: a default changed: pass the old default explicitly if the old behaviour is wanted (a decision, not a rewrite)  at app.py:4

--- a/app.py
+++ b/app.py
@@ -1,5 +1,5 @@
 import toolkit
 
-value = toolkit.old_name(1)
+value = toolkit.new_name(1)
 page = toolkit.fetch("https://example.invalid")
 same = toolkit.stable(2)
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -2,6 +2,6 @@
 name = "proj"
 version = "0"
 dependencies = [
-    "toolkit>=1.0,<2",  # pinned below 2 for now
+    "toolkit>=1.0,<3",  # pinned below 2 for now
     "helperlib",
 ]

Nothing was changed. To apply after review: samanta fix --apply 7ad078b5c58e
```

This is the synthetic `toolkit` series used by the tests
(`tests/upgrade_fixture.py`): 1.1 deprecates `old_name` with a message
naming `new_name`, and 2.0 removes `old_name` and changes a default of
`fetch`. The comment after the requirement is kept.

A security plan, for a project that declares `packaging>=20.0,<30` while
an advisory's first fixed version is 99.0 (the example in
[security-intelligence.md](security-intelligence.md)):

```console
$ samanta fix --security --import-advisories ../osv.json --offline --cache-dir ../cache
imported 1 advisory record(s) for 1 package(s) from ../osv.json
SAMANTA fix plan b1e9862e734f: 1 applicable fix(es), 0 conflict(s), 0 manual item(s)

  [d600a535e522] proposed  constraint pyproject.toml [project.dependencies]: packaging>=20.0,<30 -> packaging>=99.0,<100

--- a/pyproject.toml
+++ b/pyproject.toml
@@ -2,5 +2,5 @@
 name = "proj"
 version = "0.1"
 dependencies = [
-    "packaging>=20.0,<30",
+    "packaging>=99.0,<100",
 ]

Nothing was changed. To apply after review: samanta fix --apply b1e9862e734f
$ samanta fix --list
b1e9862e734f  2026-12-22T21:22:47Z  1 applicable, 0 manual
$ samanta fix --apply b1e9862e734f --yes 2>/dev/null
Applied 1 fix(es) to pyproject.toml.
Backup: /work/proj/.samanta/fixes/b1e9862e734f/backup
Undo with: samanta fix --restore b1e9862e734f
$ samanta fix --list
b1e9862e734f  2026-12-22T21:22:47Z  1 applicable, 0 manual  [applied]
$ samanta fix --apply b1e9862e734f --yes
samanta fix: plan b1e9862e734f is already applied (its backup is in /work/proj/.samanta/fixes/b1e9862e734f/backup); restore it first: samanta fix --restore b1e9862e734f
$ samanta fix --restore b1e9862e734f --yes
Restored pyproject.toml from plan b1e9862e734f's backup.
```

The `imported …` line and the diff that `--apply` prints before it asks go
to stderr; `2>/dev/null` hides the diff here. After `--restore`,
`pyproject.toml` is byte-identical to the original.

## Usage

Exactly one action per run:

```console
samanta fix DIST... [--to VERSION]          # plan fixes for upgrading DIST (default: newest stable release)
samanta fix --security                      # plan constraint changes for known vulnerabilities
samanta fix DIST --security                 # both in one plan
samanta fix ... --validate                  # check every fix on a temporary copy first
samanta fix --list                          # saved plans
samanta fix --show PLAN [-v]                # a saved plan and its diff
samanta fix --apply PLAN [--only FIX]... [--yes]
samanta fix --restore PLAN [--force] [--yes]
```

* `--to VERSION` needs exactly one DIST.
* An option the chosen action does not use is an error (exit 2, "not used
  by this action"): `--only` only with `--apply`, `--force` only with
  `--restore`, `--yes` only with `--apply` / `--restore`, `--validate` and
  `--to` only when planning.
* Release options, as for `samanta break`: `--offline`, `--refresh`,
  `--index-url`, `--find-links`, `--cache-dir`, `--no-cache`.
* Advisory options, as for `samanta security`: `--import-advisories PATH`
  (repeatable) and `--advisories-sha256 HEX`.
* `--exclude GLOB`, `--output FILE`, `-v` / `--verbose` (show each fix's
  explanation), `--format {text,json}`.

**Exit codes:** `0` when the action succeeded (a plan with manual items is
still a success); `2` when it could not run or was refused (no action or
several, unknown plan id, unconfirmed `--apply`, changed files, and so on).

## What it plans

### Rename fixes (`rename`)

For each `api-removed` or `api-deprecated` BREAK finding, a replacement is
used only with evidence from the release files:
* the deprecation message in the old or the new release names exactly one
  name (quoted, e.g. `'new_name'` or `` `new_name()` ``) that exists in the
  new release next to the old name; or
* the old name was an alias of an object that the new release exposes
  under exactly one other public name.

Then every call of the old API in the project must bind to the
replacement's signature in the new release. The edits:
* an attribute use is renamed at each reported line
  (`toolkit.old_name(...)` → `toolkit.new_name(...)`);
* an import `from m import old` becomes `from m import new as old`, and
  `from m import old as x` becomes `from m import new as x`. The name the
  import binds stays the same, so bare uses (`old(...)`, `x(...)`) need no
  edit of their own. The import is rewritten even when BREAK listed only
  the uses, not the import line;
* each reported line must give exactly one place to edit (or be a bare use
  of the imported name), and the name must be imported from the module
  only once in the file (two such imports → manual). Otherwise the whole
  rename becomes a manual item.

```console
$ cat app.py
from toolkit import old_name as convert

value = convert(1)
$ samanta fix toolkit --to 2.0 --find-links ../wheels --offline
...
  [cb9df9b4f212] proposed  rename     toolkit.old_name -> toolkit.new_name
...
-from toolkit import old_name as convert
+from toolkit import new_name as convert
```

### Constraint fixes for an upgrade (`constraint`)

The requirement in `pyproject.toml` (`[project.dependencies]`, optional
dependencies, dependency groups) or a top-level `requirements*.txt` is
changed so that it allows the target version. Clauses that already allow it
are kept as written. The others:

| clause | becomes |
| --- | --- |
| `==X` | `==T` |
| `==X.*` | `==T.major.*` (or `==T.major.T.minor.*` for `==X.Y.*`) |
| `<N` or `<=N`, N a major version (`<2`, `<2.0`) | `<T.major+1` |
| `<N.M` or `<=N.M` | `<T.major.T.minor+1` |
| `~=X.Y` | `~=` with as many components of T |
| `!=T` | manual: a deliberate exclusion |
| `>=`, `>` above T | manual: that would be a downgrade |
| any other cap shape (`<1.2.3`) | manual |

A requirement without a specifier already allows everything: no fix.

### Security floor fixes (`constraint`)

For every `vulnerable-dependency` finding whose remediation is
`upgrade to >=V`, the requirement is changed to exclude every version
below V (the highest V when several vulnerabilities hit one distribution):
* `>=X` / `>X` below V → `>=V`; `==X` below V → `==V`;
* `~=X.Y` below V → `>=V,<cap` when V is below the cap of `~=`;
* no lower bound → `>=V` is added;
* when a cap excludes V (the remediation was blocked), the cap is first
  lifted with the upgrade rules above, then the floor is raised. In the
  example, `<30` → `<100`, then `>=20.0` → `>=99.0`. Review such a fix: it
  allows a new major version.

Only the specifier text changes. Quoting, clause order, extras, markers,
comments and the rest of the file are kept, and so are the line endings.
The requirement string must occur exactly once in its file (inside quotes
for TOML).

### Left manual, with the reason

* `call-incompatible`, `kind-changed`, `signature-changed`,
  `default-changed`, `keyword-absorbed`: the right change depends on what
  the code means;
* `api-removed` without an evidence-backed replacement, a replacement that
  some call does not bind to, or a line where the rename is not found
  exactly once;
* vulnerabilities with no fixed version above the installed one;
* a distribution not declared in `pyproject.toml` or `requirements*.txt`
  (e.g. a transitive dependency);
* URL requirements (`name @ url`), requirements that occur more than once,
  and specifiers no rule above covers.

Two fixes whose edits overlap are both marked `conflict` and left out of
the diff and of `--apply`.

## Plans on disk

Plans are saved under `.samanta/fixes/<id>/` in the project. A run that
finds neither fixes nor manual items saves nothing. The id is a hash of the
fixes and of the files' SHA-256 at planning time, so planning again with the
same inputs gives the same id and overwrites that plan (with
`--validate` results, if requested).

| file | content |
| --- | --- |
| `plan.json` | the plan document (below), including each file's SHA-256 at planning time |
| `changes.patch` | the unified diff of the applicable fixes |
| `backup/` | after `--apply`: byte-identical copies of the changed files, same relative paths |
| `backup.json` | after `--apply`: the files' hashes before and after, the applied fix ids, the time |

A plan counts as **applied** while its `backup.json` exists, also after
`--apply --only` applied just some of its fixes. `--restore` removes
`backup/` and `backup.json`, so the plan can be applied again (for example
with other `--only` fixes). `--list` shows `[applied]`, and `--show` adds the
note `this plan is applied; undo with: samanta fix --restore ID` in place of
the "Nothing was changed. To apply after review" line.

`--show PLAN` prints the saved `changes.patch`, the diff as planned, so it
works after the plan was applied or the files changed. It does not say
whether that diff still applies; `--apply` checks that.

## Validation (`--validate`)

The project is copied to a temporary directory (without `.git`,
`.samanta`, `.venv`, `venv`, `node_modules`, `__pycache__`, `.tox`) and the
applicable fixes are applied there. The project itself is not touched.
* A constraint fix passes when the new requirement parses and allows its
  target version.
* A rename fix passes when BREAK, run again on the patched copy, no longer
  reports the finding and reports no new breaking finding at the edited
  lines. A finding the original report already had for another API is not
  new. For example, in `from toolkit import old_name, fetch`, `fetch`'s own
  `default-changed` finding on the import line does not fail the rename.
  Without the BREAK report or the release data it is "not validated".

## Applying and restoring

`--apply PLAN` first stages the application: it runs every check and
computes the new file contents without writing. The checks, in order:
1. the fix ids: `--only FIX` (repeatable) limits it to those fixes, and an
   id that is not an applicable fix of the plan is an error;
2. the plan is not already applied ("plan ID is already applied (its
   backup is in …); restore it first: samanta fix --restore ID");
3. each path is relative, inside the project, with no symbolic link on the
   way;
4. each file has the SHA-256 it had at planning time ("changed since the
   plan was made; make a new plan").

Only then does it print the diff of the chosen fixes (stderr) and ask for
confirmation. `--yes` skips the question; without `--yes` and without a
terminal it refuses with exit 2 and changes nothing. Finally it copies each
file to `backup/`, writes `backup.json`, and replaces each file atomically.

`--restore PLAN` asks the same way, then puts each backed-up file back. A
file whose content differs from what `--apply` wrote (edited since) is not
overwritten, and then nothing is restored, unless `--force`.

## JSON output

A plan (`--format json` when planning, or `--show`): `kind: "fix-plan"`,
`schema_version: 1`, `samanta_version`, `id`, `created`, `project`,
`summary` (`fixes`, `applicable`, `conflicts`, `manual`, `files`), `fixes`,
`manual`, `hashes`, `notes`, `applied` (whether `backup.json` exists
when the document is produced, so `false` in the `plan.json` written at
planning time and current with `--show`), plus `saved` (the directory, or
null) when planning, or `diff` (the saved `changes.patch`) with `--show`.
* Each fix: `id`, `kind` (`rename` or `constraint`), `title`,
  `explanation`, `status` (`proposed` or `conflict`), `files`,
  `finding_ids`, `evidence`, `conflicts_with`, `validated` (true, false or
  null), `validation`, `target`, and `edits` (`file`, `start`, `end`,
  `old`, `new`, `line`).
* Each manual item: `subject`, `reason`, and when known `finding_id`,
  `code`, `locations`.

`--list`: `kind: "fix-plans"`, `directory`, `plans` (`id`, `created`, the
summary counts, `files`, `applied`). `--apply`: `kind: "fix-applied"`,
`plan`, `applied`, `files`, `backup`, `restore`. `--restore`:
`kind: "fix-restored"`, `plan`, `restored`.

## Python API

```python
import samanta
from samanta.upgrade.fix import save_plan, load_plan, stage_plan, validate_plan, restore_backup, FixError

# history: a samanta.analyzers.releases.ReleaseHistory (index or --find-links directory, with its cache)
brk = samanta.analyze_break(".", "toolkit", to_version="2.0", history=history)
sec = samanta.analyze_security(".", offline=True)
plan = samanta.plan_fixes(".", break_reports=[brk], history=history, upgrades={"toolkit": "2.0"}, security=sec)
plan.fixes, plan.manual, plan.diff(), plan.to_dict()   # nothing written yet
plan = validate_plan(plan, break_reports=[brk], history=history)
save_plan(plan)                                        # .samanta/fixes/<id>/plan.json and changes.patch
saved = load_plan(".", plan.id)
print(stage_plan(saved, fix_ids=None).diff())          # every check, nothing written
saved.applied                                          # False until applied
samanta.apply_plan(saved, approved=True, fix_ids=None)
restore_backup(".", plan.id, approved=True, force=False)
```

`plan_fixes(project_dir, *, break_reports=(), history=None, upgrades=None,
security=None, findings=())` takes BREAK reports or their JSON documents,
`upgrades` as `{distribution: version}` to allow, a `SecurityReport` (or
its findings) for floors, and other findings to list as manual. Rename
fixes need `history` (a `ReleaseHistory`). `apply_plan` and
`restore_backup` raise `FixError` unless `approved=True`, and on every
refusal. `stage_plan(plan, fix_ids=None)` runs the same checks as
`apply_plan`, in the same order, without writing; it returns a
`StagedApplication` (`.fixes`, `.files`, `.diff()`) or raises `FixError`.
`FixPlan.applied` is true while the plan's `backup.json` exists.
`allow_version(specifier, target)` and `raise_floor(specifier,
minimum)` expose the constraint rules; each returns `(new_specifier or
None, reason)`. `samanta.upgrade.fix.__all__` also lists `Edit`, `Fix`,
`FixPlan`, `ManualItem` and `StagedApplication`.

## Security notes

* Nothing is committed, pushed, published or installed. Only `--apply` and
  `--restore` (`apply_plan`, `restore_backup`) write project files.
* Plan ids must be 12 hex characters, so `--show ../x` is refused.
* Writes use a new file created exclusively (`mkstemp`, random name) next to
  the target, then an atomic rename. A file or link planted under a
  predictable temporary name is never written through. File modes are kept.
* Paths from a plan or backup manifest must be relative, without `..`, with
  no symbolic link on the way, and must resolve inside the project.
* `plan.json` is trusted when applied: the diff shown before confirmation is
  computed from its edits and the current files, so review that diff.
  (`--show` prints the saved `changes.patch` instead.) Files over 5 MB are
  not edited.

## Limitations

* **Evidence only.** A removed API with no named replacement, and every
  change that needs a decision, is left to you.
* **Constraint files:** only `pyproject.toml` PEP 621 / dependency-group
  tables and top-level `requirements*.txt`. Lock files, `setup.py`,
  `setup.cfg` and tool-specific tables (Poetry) are not edited.
* **A valid constraint is not a working upgrade.** Constraint validation
  checks that the requirement parses and allows the target. It does not
  resolve or install anything; `samanta upgrade` and `samanta break` say
  more.
* **One application per plan.** After `--apply --only`, the other fixes
  of the plan cannot be applied until it is restored; make a new plan
  instead.
