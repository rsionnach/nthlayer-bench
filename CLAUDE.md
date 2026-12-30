# nthlayer-bench

Tier 3 operator TUI for case management and situation awareness.
Textual-based terminal UI; talks to nthlayer-core exclusively via HTTP
— **never accesses the SQLite store directly**.

## Stack

Python ≥3.11, `uv`-managed. Textual TUI + httpx.

## Build / test / lint / run commands

→ See `AGENTS.md`.

## Hard rules

These are load-bearing — wrong-side mistakes either crash the TUI on
malformed core payloads, deadlock the refresh loop, or silently drop
operator work.

1. **HTTP-only to nthlayer-core.** Never import or instantiate a
   SQLite store, verdict store, or any direct-DB primitive in this
   repo. The architectural separation is the point of Tier 3: the
   TUI is observable, replaceable, and decouplable. If you need data
   not exposed by the core API, add a core endpoint first. The one thing
   the Bench keeps itself is notes core has not taken
   (`sre/note_store.py`, `sre/drafts.py`), in plain files.

2. **Logic modules in `sre/` are Textual-free.** Each `sre/<feature>.py`
   is pure async logic returning dataclasses or strings. No `from
   textual import` lines. Widgets call `sre/` functions; they don't
   reach into Textual internals from `sre/`. This is what makes the
   logic unit-testable without a Textual app instance.

3. **`markup=False` on every data-bearing Static / Label.** Breach
   summaries, operator notes, brief content, and LLM agent text all
   come back from core unsanitised. Rich markup will reformat the
   dashboard if you forget. Pin this in widget tests. Use `CoreText`
   (`widgets/core_text.py`), which also escapes control characters; in a
   `Label` or in a line of a longer text, use `one_line`. `BenchApp.notify`
   does the same for toasts.

4. **`asyncio.Lock` skip-if-locked on every poller.** Refresh timers
   fire on a 5s cadence; a slow core can let the next tick fire while
   a previous one is in flight. Every widget that polls owns its own
   lock and returns immediately if the lock is held. Do not block on
   the lock. A panel gets this from `PollingPanel` (`widgets/polling.py`),
   with the guard that keeps an unexpected exception from ending the app:
   one that leaves a timer callback or a worker does. Its ticks do nothing
   while another screen covers the panel. A refresh
   outside the timer goes through `refresh_soon`: a read awaited in a
   panel's own message loop holds up its keys.

5. **`severity` is `int` only, never fabricated.** Read a triage
   verdict's with `severity_of` (`sre/verdict_fields.py`): None on any
   non-int value (incl. missing). The legacy default of 3 was wrong —
   it lets the brief / dashboard render with severity that no agent
   actually emitted. Pinned by R5 defensive tests in
   `test_sre_brief.py` and `test_sre_post_incident.py`.

6. **`_validate_case_id` rejects path-altering characters.** `/`,
   `?`, `#`, and a leading `..` all reject. CLI takes `case_id`
   straight into URL paths; the validator is the only line of
   defence. Pinned in `test_cli.py`.

7. **`_age_minutes` and `duration_minutes` fail-closed to None on
   malformed ISO 8601 or mixed naive/aware datetimes.** Surface
   "—" or skip the row; do not fabricate a number. This mirrors the
   same pattern in `case_bench.py` and `post_incident.py`.

8. **Write queue: stable verdict IDs at enqueue time.**
   `build_operator_note_verdict()` is called once before queuing, so
   every replay submits the same ID → core returns 409 on duplicate →
   `WriteQueue.drain()` drops it cleanly. **Do not** regenerate IDs
   at drain-time; that would create a duplicate audit-trail entry.
   A note is on disk (`sre/note_store.py`) from before it is first sent
   until core has it. One core refuses at the first send leaves the disk and
   goes back to the operator as a draft (`sre/drafts.py`), which only the
   operator sends again: never queue one, nor keep it beside the queued notes
   [opensrm-2fq3t]. One refused on a replay stays queued. A note
   belongs to its author: a Bench takes back only its own operator's, for its
   own core [opensrm-09d3].

9. **Cold-start semantics for the escalation poller and situation
   dashboard.** First successful poll establishes baseline and
   returns []. Cold-start portfolio → `None`, renderer shows
   "Waiting for portfolio data." — not an error. Both prevent
   relaunch spam.

10. **Test discipline: don't assert on rendered text.** Tests use
    structured data primitives (exit codes, enum values, dataclass
    fields, ListView item counts). Captured-string assertions on
    Static/Label content break under any rendering change and miss
    real regressions. Same rule as the rest of the ecosystem
    (see `feedback_test_assertions`).

11. **A declared dependency range must admit exactly the versions tested.**
    Not the oldest that imports, not a future major. The floor equals the
    installed sibling and there is always a ceiling — anything wider publishes
    support for versions nothing here has run. Enforced by two guards that
    read deliberately different things:
    `tests/test_dependency_declarations.py` reads `pyproject.toml` and fails
    locally; `tests/smoke/test_resolved_dependencies.py` reads the BUILT
    artifact's metadata and is decisive in the release container, where
    dependencies resolve from PyPI. Do not derive the expected major from the
    declared range — that makes the test agree with a wrong range. This repo
    shipped `nthlayer-common>=1.5.0,<2.0.0` while testing 2.1.2; the guards
    are copies of nthlayer-core's, deliberately duplicated rather than
    extracted: the smoke guard runs in a release container holding only the
    wheel, pytest and packaging, so a helper living in any sibling repo is
    simply absent there. Sharing it would mean publishing a ninth distribution
    and making it a runtime dependency of three wheels — more surface than the
    duplication costs [opensrm-p3bm].

    CI checks nthlayer-common out at the floor's tag (`ci.yml`,
    `scripts/common_floor_tag.py`, core's script copied byte for byte), so
    raise the floor when bench needs a newer common, not after every common
    release; the common-main canary (`common-main-canary.yml`, daily, never
    on a pull request) shows what a raise would meet [opensrm-nzs2.4].

    A commit that only raises the floor (and relocks) is typed `chore(deps):`,
    not `fix:`. `chore` is hidden in `release-please-config.json`, so the bump
    alone cuts no release and ships with this repo's next real change; a
    `fix:` bump cuts a release that changes nothing for anyone [opensrm-nkve].

12. **Read a case's verdicts through `own_chain`, and a verdict's fields
    through `sre/verdict_fields.py`.** Two cases can share an anchor, so the
    anchor's descendants are not all the case's own. Core stores a verdict as
    sent, so any field but `id`, `type` and `created_at` may be anything.
    Test against verdicts the producers wrote
    (`tests/fixtures/generate_case_fixtures.py`), not hand-written ones.

13. **A decision on a case goes through `approve_once` or `reject_once`**
    (`sre/remediation_approve.py`, `sre/remediation_reject.py`; both on
    `sre/decision_lease.py`), never `approve` or `reject_and_close`
    directly: they keep two operators from deciding without knowing of each
    other. The lease is held for the check and the write, never while a
    dialog is open.

## Where to find detail

- Source layout, per-feature design decisions, test-suite
  cross-reference: `docs/architecture.md`.
- Build / test / lint / run / CI / release: `AGENTS.md`.
- Operator-facing brief design spec:
  `nthlayer/docs/superpowers/specs/2026-04-28-p4-bench-brief-design.md`.
- SRE CLI inventory:
  `nthlayer/docs/superpowers/specs/2026-04-26-respond-sre-cli-inventory-for-bench.md`.
- nthlayer-common public API the TUI consumes:
  `nthlayer-common/docs/architecture.md`.
- README: project-level overview (`README.md`).
- Beads: `cd opensrm && bd ready --json`.
