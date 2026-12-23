# Security policy

## Supported versions

| Version | Supported |
| --- | --- |
| 2.x (latest minor release) | yes |
| 1.x (latest minor release) | yes |
| 2.0 release candidates (`2.0.0rcN`) | no: upgrade to 2.0.0 |
| 0.x development versions | no |

Security fixes are released as patch releases of the supported lines.

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's **"Report a
vulnerability"** button (Security → Advisories) on the repository, not in a
public issue. If private reporting is not enabled on the repository, open
an issue that only asks the maintainers for a private contact, with no
details. Include what you ran, what happened, and a minimal tape, project or
archive that reproduces it if you can.

## What SAMANTA defends against, and what it does not

SAMANTA reads input that can come from other people: tapes, configuration
files, package archives and index responses. It is designed so that
**reading** such input is safe:

* Tapes are JSON. There is no pickle and no `eval`, and decoding never
  imports a module or calls an object. Tapes are validated on load: package
  names (standard-library modules and `samanta` itself are refused),
  nesting depth, size limits, and redaction patterns (checked for
  catastrophic regular expressions).
* Replay only calls functions and classes *defined in* the recorded
  packages. A tape cannot name `os.system`, a standard-library module, or a
  module a package merely imports.
* SURFACE and FLOOR never import or run analysed code. Sources are parsed
  with `ast`. Archives are read in memory with size, member and
  compression-ratio limits, and never extracted. Downloads require HTTPS and
  a matching SHA-256 digest.

**Replaying** a tape is different: it runs real library code with the
recorded arguments, in your process (or in a child process with
`--isolate`, as the same user). The side-effect guard, based on CPython
audit hooks, blocks file writes, network access, subprocesses, databases
and environment changes that a replayed call attempts. **It is a safety net,
not a sandbox**:

* native code doing its own I/O is invisible to it;
* writes on already-open handles are not audited;
* code running in the process can bypass audit hooks;
* isolation is not a privilege boundary.

**Only replay tapes you trust.** For untrusted tapes, run SAMANTA inside a
container or virtual machine with no credentials and no network.

Secret redaction in tapes is heuristic: review tapes before sharing them.

### 2.0 additions

* **Advisory data** (SECURITY) is untrusted input:
  - it is fetched over HTTPS only, with size and page caps;
  - imported files, directories and zips are checked against size, member
    count and compression-ratio limits before they are read, and are
    never extracted;
  - `--advisories-sha256` pins an import file;
  - text is stripped of control characters before display;
  - SQL is parameterized.

  Online checks send the project's distribution names (not versions,
  sources or paths) to `api.osv.dev`.
* **AUTO-FIX is the only part of SAMANTA that writes project files.**
  Nothing is written without `--apply` and a confirmation (or `--yes`).
  Before writing, it checks:
  - that the plan was not applied already;
  - that every path is relative, inside the project and not a symbolic
    link;
  - that every file still has the content the plan was made from.

  Files are replaced atomically through an exclusively created temporary
  file, and backups allow `--restore`.
* **The MCP server is read-only.** Analysis runs only with
  `--allow-inspect`. Requests are limited to 1 MiB per line and 64 levels
  of nesting, and responses are capped (`--max-bytes`). A malformed or
  deeply nested message is an error answer and never ends the session.
* No 2.0 engine imports or executes analysed code, release archives or
  advisory content. REGRESSION's `--replay` replays a tape, with the replay
  caveats above.

Details: [docs/replay-safety.md](docs/replay-safety.md),
[docs/limitations.md](docs/limitations.md), [docs/audit-0.2.md](docs/audit-0.2.md),
[docs/architecture.md](docs/architecture.md#security-notes).
