# Releasing SAMANTA

Releases are built and published by `.github/workflows/release.yml` with
[PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/). No API
token is created or stored. PyPI trusts the GitHub Actions run itself,
identified by repository, workflow file and environment.

| Trigger | What runs |
| --- | --- |
| Actions → Release → *Run workflow* | build, check, smoke test, publish to **TestPyPI** |
| Publishing a GitHub Release whose tag is `v<version>` | build, check, smoke test, publish to **PyPI** |

Every run first checks that the release tag equals `v` + `samanta.__version__`,
builds the sdist and wheel, runs `twine check --strict`, and installs the
wheel into a clean environment to run `scripts/wheel_smoke.py`. Publishing
happens only after all of these pass.

## One-time setup

1. **GitHub environments.** In the repository settings, under Environments,
   create `testpypi` and `pypi`. For `pypi`, add yourself as a required
   reviewer, so every production upload waits for an approval click.
2. **TestPyPI trusted publisher.** Sign in to test.pypi.org (a separate
   account from pypi.org) and open Account settings → Publishing → *Add a new
   pending publisher*:
   - PyPI project name: `samanta`
   - Owner: `suvammpatra`
   - Repository name: `SAMANTA`
   - Workflow name: `release.yml`
   - Environment name: `testpypi`
3. **PyPI trusted publisher.** The same form on pypi.org, with environment
   name `pypi`.

A *pending* publisher reserves nothing. The project is created by the first
successful upload, and until then anyone can register the name.

## Release checklist

1. Set `__version__` in `samanta/__init__.py` and add the CHANGELOG section.
   Write the release notes in `docs/releases/<version>.md`.
2. Run locally: `uv run ruff check .`, `uv run pytest`, `uv lock --check`,
   `uv build`.
3. Commit and push to `main`, then wait for CI to pass on all 12 jobs.
4. Run the Release workflow manually (TestPyPI). Check the result from a
   clean environment:
   ```console
   python -m venv /tmp/samanta-test && . /tmp/samanta-test/bin/activate
   pip install --index-url https://test.pypi.org/simple/ \
       --extra-index-url https://pypi.org/simple/ samanta==<version>
   samanta --version
   ```
   (`--extra-index-url` lets pip find `packaging` on the real PyPI.)
5. Tag and push: `git tag -a v<version> -m "SAMANTA <version>"` and
   `git push origin v<version>`.
6. Create the GitHub Release from that tag, with the notes file as its body,
   and publish it. This starts the PyPI upload, which waits for approval in
   the `pypi` environment.
7. Verify from PyPI: `pip install samanta==<version>`, `samanta --help`, a
   record and replay, `samanta surface`, `samanta floor`.

A version number cannot be reused on PyPI or TestPyPI, even after deletion.
If a TestPyPI upload has to be redone, bump the version (for example to
`1.0.0rc2`) rather than trying to replace files.
