# Releasing to PyPI

The package is published as [`fast-chat-server`](https://pypi.org/project/fast-chat-server/)
by `.github/workflows/release.yml`, using PyPI
[trusted publishing](https://docs.pypi.org/trusted-publishers/): GitHub Actions
proves to PyPI which repository and workflow it is, so there is no API token to
store or leak.

## What gets published

| File | Contents |
|---|---|
| Wheel (`fast_chat_server-X.Y.Z-py3-none-any.whl`) | The `fast_chat_server` package: code, Alembic migrations, `py.typed`, the `fcs` command, and the built web client (`fast_chat_server/web/`) |
| Source distribution (`fast_chat_server-X.Y.Z.tar.gz`) | `src/` (with the built web client), `tests/`, `docs/`, `examples/company_tools/` (which the tests use), `README.md`, `LICENSE` and `pyproject.toml` |

The web client is the example Vue client (`examples/vue-client`), built by the
workflow with `npm run build:package` into `src/fast_chat_server/web/`, which is
git-ignored and shipped as a hatch `artifacts` entry. `fcs run` serves it at `/`.
A local `uv build` includes it only if you ran `npm run build:package` first. The
demo (`examples/demo`) is not in the package. The README shown on
PyPI has its relative links (`docs/quickstart.md`) rewritten to the same files in
the release's Git tag, by `hatch-fancy-pypi-readme`.

The version is kept in one place, `__version__` in
`src/fast_chat_server/__init__.py`; `pyproject.toml` reads it from there.

## One-time setup

Do this once, before the first release. It's done on the websites; nothing
needs a secret in the repository.

1. **PyPI:** sign in at https://pypi.org, go to *Your account > Publishing* and
   add a pending publisher (the project is created on the first upload):

   | Field | Value |
   |---|---|
   | PyPI Project Name | `fast-chat-server` |
   | Owner | `hanku4u` |
   | Repository name | `fast-chat-server` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

   A pending publisher doesn't reserve the name: if someone else registers
   `fast-chat-server` before the first release, it's lost.

2. **TestPyPI** (optional, for trial runs): the same at https://test.pypi.org
   (a separate account), with environment name `testpypi`.

3. **GitHub** (recommended): *Settings > Environments*, create `pypi` and add
   yourself as a required reviewer, so every release waits for a click. The
   workflow creates the environments itself if they don't exist, but then
   nothing asks before publishing.

## Making a release

1. Set the version in `src/fast_chat_server/__init__.py` (for example
   `0.3.0`, or `0.3.0rc1` for a pre-release) and merge it to the default branch.
2. Tag that commit and push the tag:

   ```bash
   git tag v0.3.0
   git push origin v0.3.0
   ```

3. The workflow then:
   - runs the whole CI suite (`ci.yml`);
   - builds the web client into the package;
   - checks that the tag matches `__version__`, and stops if it doesn't;
   - builds the wheel and sdist, runs `twine check --strict` on them, and checks
     the web client is in the wheel;
   - installs the wheel in a clean Python 3.11 environment, creates a password
     user with `fcs user add`, starts `fcs run`, and checks the web client is
     served and the user can sign in;
   - publishes to PyPI (after approval, if the `pypi` environment asks for it);
   - creates a GitHub release with the two files and generated notes (marked as
     a pre-release for `a`, `b` and `rc` versions).

PyPI never accepts the same version twice, even after you delete a release. If
something is wrong with a published version, release the next one.

## Trial runs on TestPyPI

*Actions > Release > Run workflow* runs the same checks and uploads to TestPyPI
as `X.Y.Z.devN`, where N is the run number, so every run gets a new version.
Try it with:

```bash
pip install --index-url https://test.pypi.org/simple/ \
  --extra-index-url https://pypi.org/simple/ 'fast-chat-server[server]==0.2.0.dev7'
```

The dependencies come from the real PyPI (`--extra-index-url`). On TestPyPI the
README's links point at a tag that doesn't exist.

## Building locally

```bash
(cd examples/vue-client && npm ci && npm run build:package)   # optional: the web client
uv build                       # dist/*.whl and dist/*.tar.gz
uvx twine check --strict dist/*
```
