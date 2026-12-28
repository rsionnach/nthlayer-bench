# nthlayer-bench — agent-facing commands

Tier 3 operator TUI (Textual-based) for case management and situation
awareness. Talks to nthlayer-core exclusively via HTTP; never touches
the SQLite store directly.

## Stack

- Python ≥3.11, `uv`-managed.
- Runtime: Textual (TUI framework) + httpx (HTTP).
- Tests: `pytest`, `pytest-asyncio`.
- Lint: `ruff`.
- Typecheck: **not configured** (no `mypy.ini`, no `pyrightconfig.json`,
  no `[tool.mypy]`/`[tool.pyright]` in `pyproject.toml`). TODO: wire
  one when the rest of the ecosystem standardises.

## Build / test / lint / run commands

```bash
uv sync                                # set up .venv
uv pip install -e .                    # editable install (one-shot dev setup)
uv run pytest -q                       # full suite
uv run pytest tests/test_<name>.py -v  # single file
uv run pytest -k "<expr>" -v           # single test by name
uv run ruff check src/ tests/          # lint
nthlayer-bench --core-url http://localhost:8000        # start the TUI
nthlayer-bench --case-id <id> --core-url <url>         # deep-link to a case
nthlayer-bench --operator <name>                       # or NTHLAYER_OPERATOR=<name>; hashed in core
nthlayer-bench --operator <name> --plaintext-operator  # record the name in plain text
NTHLAYER_CORE_TOKEN=<token> nthlayer-bench            # a core with tokens: it names the operator
```

Ecosystem testing conventions: [../nthlayer/docs/testing.md](../nthlayer/docs/testing.md).

## CI / release

- `.github/workflows/ci.yml` runs on push/PR to `main`: `test` (Python 3.11 /
  3.12 / 3.13: ruff, pytest, then pytest again on the declared `textual`
  and `httpx` floors) and `lint` (3.12). Ruff runs in `test` as
  well because the main ruleset requires only the `test (3.x)` checks.
  nthlayer-common is checked out as a sibling at the tag `v<floor>` that
  `scripts/common_floor_tag.py` reads from `pyproject.toml` (core's script,
  copied byte for byte and checked by the front door's canary-watch), so a
  common release changes nothing here until the floor moves [opensrm-nzs2.4].
- **common-main canary** (`.github/workflows/common-main-canary.yml`): daily
  and on demand, runs the suite against common's `main`, deselecting only the
  floor-equality guard. Not a required check; a red run means a bead or a
  floor raise.
- Pilot repo for `googleapis/release-please-action@v4`. Push to `main`
  inspects Conventional Commits and maintains a release PR bumping
  `pyproject.toml` and `CHANGELOG.md`. Config:
  `release-please-config.json` + `.release-please-manifest.json`.
- Conventional Commit taxonomy: `feat`/`fix`/`perf`/`deps`/`refactor`/
  `docs` surface in the changelog; `chore`/`test`/`ci`/`build`/`style`
  are hidden.
- Release PR merge → release-please cuts the GitHub release tag →
  `release.yml` runs the trusted-publishing PyPI flow.
- **Prerequisite (one-time):** repo setting "Allow GitHub Actions to
  create and approve pull requests" must be enabled
  (Settings → Actions → General → Workflow permissions). First run
  fails without it.
- **Docker smoke gate (Phase 2):** between `twine check` and the PyPI
  publish action, `release.yml` spins a `python:3.11-slim` container,
  installs the freshly-built wheel + pytest, and runs `tests/smoke/`.
  Catches stale `__all__` exports, missing runtime deps, broken entry
  points. Failure blocks publish.
- **Dependabot (Phase 4):** `.github/dependabot.yml` declares two
  ecosystems — `uv` (`pyproject.toml` + `uv.lock`) and `github-actions`
  — on Monday-morning Europe/Dublin schedule. Sibling packages
  (`nthlayer-*`) and dev deps grouped into single weekly PRs.
  Auto-merge policy in `.github/workflows/dependabot-automerge.yml`:
  - External runtime deps: auto-merge on patch only.
  - Dev deps: auto-merge on patch + minor.
  - nthlayer-ecosystem siblings + any major bump: always require
    review (workflow inspects `dependabot/fetch-metadata@v2` outputs
    and gates `gh pr merge --auto`).
- Vulnerability alerts arrive via GitHub native security advisories.
