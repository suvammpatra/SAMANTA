# Migrating from 1.x to 2.0

> This describes the 2.0 release candidate (`2.0.0rc1`, branch
> `samanta-2.0`). 2.0.0 is not released, and this page will be finalised
> with it.

**Nothing has been removed.** Every 1.x command, option, exit code,
configuration key and Python API name works as before. Tape format version 1
is unchanged, and tapes recorded by 0.1, 0.2 and 1.x load, replay and
compare.

## New

| | CLI | Python | docs |
| --- | --- | --- | --- |
| BREAK: breaking changes between two releases, mapped to your code | `samanta break` | `samanta.analyze_break` | [break.md](break.md) |
| DEPENDENCY GRAPH with provenance | `samanta graph` | `samanta.build_graph` | [graph.md](graph.md) |
| COVERAGE: static × dynamic dependency API usage | `samanta coverage` | `samanta.analyze_coverage` | [coverage.md](coverage.md) |
| Agent interface: one saved state, small JSON answers | `samanta agent ...` | `samanta.inspect_project`, `samanta.agent` | [agent.md](agent.md) |
| JSON Schemas | `samanta agent schema` | `samanta.schemas` | [schemas.md](schemas.md) |
| SECURITY: known vulnerabilities with exposure | `samanta security` | `samanta.analyze_security` | [security-intelligence.md](security-intelligence.md) |
| RISK: explained risk bands | `samanta risk` | `samanta.assess_risk` | [risk.md](risk.md) |
| ADVISOR: candidate versions with reasons | `samanta advise` | `samanta.advise` | [advisor.md](advisor.md) |
| UPGRADE: every engine for one upgrade | `samanta upgrade` | `samanta.plan_upgrade` | [upgrade.md](upgrade.md) |
| AUTO-FIX: reviewable patches | `samanta fix` | `samanta.plan_fixes`, `samanta.apply_plan` | [auto-fix.md](auto-fix.md) |
| CHANGE-MAP, REGRESSION | `samanta changes`, `samanta regression` | `samanta.analyze_changes`, `samanta.analyze_regression` | [change-map.md](change-map.md), [regression.md](regression.md) |
| ECOSYSTEM, PREDICT | `samanta ecosystem`, `samanta predict` | `samanta.analyze_ecosystem`, `samanta.predict_upgrade` | [ecosystem-and-predict.md](ecosystem-and-predict.md) |
| MCP server over the agent queries | `samanta mcp` | `samanta.agent.mcp` | [mcp.md](mcp.md) |
| Shared finding model | | `samanta.evidence` | [evidence-model.md](evidence-model.md) |

## Results that can change

These are corrections, but an existing report or CI gate may see different
numbers.

- **SURFACE names more APIs.**
  - A function decorated by a dependency now takes the type the decorator's
    annotations give it, so uses such as `cli.command()` after
    `@click.group() def cli` are named.
  - `t.Optional[X]` return annotations, written with an aliased `typing`
    module, are now understood.
  - So `named_references` can grow, and FLOOR can check APIs it did not see
    before.
- **SURFACE reports more unresolved references.** An attribute used on a
  function decorated by a dependency whose result type is unknown used to
  be dropped silently. It is now reported as unresolved, so `coverage`
  (named / (named + unresolved)) can go down a little.
- **Submodule vs package attribute.** After `from pkg.x import x` in
  `pkg/__init__.py`, `pkg.x` now resolves to what Python gives you: the
  object, not the submodule.
- **Tapes given twice are counted once.** If you passed the same tape twice
  to `samanta surface --tape`, `observed_calls` now counts it once.
- **New notes.** Notes now report incomplete tapes (`dropped_calls`) and
  invalid dependency files, such as a `pyproject.toml` with a UTF-8 BOM,
  where 1.0.0 was silent.

## Caches

- The release snapshot cache (shared by FLOOR and BREAK) moves to format 4.
  Entries written by 1.x are re-parsed automatically on first use. Nothing
  needs deleting, but the first run after upgrading is slower.
- The import-name index (`samanta.storage.metadata.import_name_index()`) is
  cached per environment state instead of through `functools.lru_cache`.
  Call `samanta.storage.metadata.clear_caches()` to reset it; the
  `cache_clear` attribute no longer exists. This module is internal and not
  in the API reference.

## New files

- `samanta agent inspect` writes `.samanta/agent/state.json` and
  `.samanta/agent/previous.json`.
- `samanta fix` writes plans under `.samanta/fixes/<id>/`, and backups there
  when a plan is applied.
- `.samanta/` should already be in your `.gitignore`, because tapes live
  there too.
- The advisory store `advisories.sqlite3` sits in the cache directory, next
  to FLOOR's `api-cache.sqlite3`.

## Network

`samanta security` (and `advise`, `upgrade`, `risk` unless `--offline` or
`--no-security`) sends the project's distribution names to `api.osv.dev`
over HTTPS. Nothing else about the project is sent. Use `--offline` with
`--import-advisories` to stay off the network.

## Python and dependencies

Unchanged: Python 3.11 to 3.14; runtime dependency `packaging>=23.0`.
