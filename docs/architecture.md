# nthlayer-bench architecture

Tier 3 operator TUI. Source layout, per-feature design decisions, and
the test-suite cross-reference. The hard rules in `CLAUDE.md` are
canonical for the runtime invariants — this file is the "what lives
where" reference.

## Source layout

```
src/nthlayer_bench/
  __init__.py
  cli.py        # Entry point: nthlayer-bench [-V/--version]
                #              [--core-url URL] [--case-id ID]
                #              [--operator NAME] [--plaintext-operator]
                #              [--keep-notes DAYS]
                # _validate_case_id() rejects path-altering chars
                #   (/, ?, #) and leading ..; deferred import of BenchApp.
                # --operator, else $NTHLAYER_OPERATOR, else "operator"
                #   (resolve_operator); a non-printable name exits.
                #   Recorded hashed unless --plaintext-operator
                #   (operator_identity, opensrm-mww9).
                # A token common's client could never send exits too.
                # --keep-notes: how long an unsent note stays on disk, 1 to
                #   3650 days, 7 by default (NoteStore, opensrm-09d3;
                #   DraftStore, opensrm-2fq3t).
  app.py        # BenchApp (Textual App):
                # - ConnectionStatus widget polls core /health with
                #   exponential backoff (base=5s, doubles per failure,
                #   cap=60s). _compute_next_interval() pure helper;
                #   _consecutive_failures counter reset on success or
                #   non-200. ConnectionState: CHECKING (no answer yet),
                #   CONNECTED (200), DEGRADED (non-200), DISCONNECTED
                #   (any exception). The widget sits on the
                #   base screen, which other screens always cover, so the
                #   app watches its `state` and shows it before the
                #   operator in the header subtitle, on every screen
                #   (opensrm-8545).
                # - on_mount pushes CaseBenchScreen (home view), starts
                #   escalation poller (ESCALATION_POLL_SECONDS=5.0) +
                #   write-queue drainer (WRITE_QUEUE_DRAIN_SECONDS=5.0),
                #   then pushes CaseDetailScreen on top if
                #   initial_case_id set (deferred imports).
                # - named_operator: who the operator says they are
                #   (opensrm-4ohq). identity: who core gets as author of
                #   notes and reviewer of decisions: the same, until core
                #   names the token's principal (opensrm-hz6y).
                #   _check_operator() asks core on connecting and every
                #   OPERATOR_CHECK_SECONDS=30, skip-if-locked;
                #   operator_checked() takes the answer, also from a
                #   screen's a or x.
                #   Header subtitle: the connection state, then the
                #   name, "(hashed)" when hashed, or "not accepted by
                #   core" when it refuses the token. The title is coloured
                #   while core is degraded or out of reach.
                # - Lazy CoreAPIClient property (shared pool, single
                #   instance per app run).
                # - _on_exit_app closes client in try/finally so Textual
                #   super cleanup always runs.
                # - action_quit (Ctrl+Q, q, the palette) waits for the keys
                #   pressed before it, then for the decisions being sent
                #   (quitting.py). If core has not confirmed one, the Bench
                #   stays open. After QUIT_NOTICE_SECONDS=1 it says what it
                #   waits for, and a second quit leaves at once. One within
                #   QUIT_REPEAT_SECONDS=0.7 of the last is a key held down
                #   and does nothing (opensrm-5b6eg).
                # - _escalation_monitor (EscalationMonitor, one-per-session).
                # - _escalation_lock (asyncio.Lock, skip-if-locked guard
                #   against duplicate toasts).
                # - _write_queue (WriteQueue, FIFO, on disk too with a
                #   note_store, which the CLI passes);
                #   write_queue property (public accessor for screens).
                # - drafts (Drafts): notes core did not take and the queue
                #   does not hold, on disk too with a draft_store.
                # - _poll_escalations(), first in a worker so that a
                #   core that is down holds up no key or toast,
                #   dispatches toasts via
                #   _notify_escalation.
                # - _restore_notes() queues what the operator's earlier runs
                #   left on disk, on mount and when core names someone
                #   else, names the cases that have a draft, and says which
                #   notes were dropped as too old or could not be read.
                # - _drain_write_queue() replays pending notes, notifies
                #   operator on recovery.
                # - _notify_escalation() maps severity via
                #   _SEVERITY_TO_TEXTUAL ("critical"→"error"/red
                #   persistent, "high"→"warning"/orange).
                # - notify() override: every toast is plain text with its
                #   control characters escaped.
  quitting.py   # What a quit waits for: earlier_keys(), decisions_sent();
                # DECISION_WORK, the group of the workers that send one.
  screens/      # Textual Screens — see "Per-feature design" below
  sre/          # Pure async logic (no Textual imports), one file per
                # operator command
  widgets/      # Textual widgets — pull from sre/, no logic of their own
```

### `screens/`

- `case_bench.py` — CaseBenchScreen: operator home view (no escape/q —
  app-level quit is the exit path); mounts CaseBenchPanel; handles
  `CaseBenchPanel.CaseSelected` → pushes CaseDetailScreen; double-push
  guard skips push if topmost screen is already CaseDetailScreen for
  same case_id; deferred import of CaseDetailScreen; 's' binding →
  `action_open_situation_board` → pushes SituationBoardScreen
  (deferred import); 't' → `action_open_track_record` → pushes
  TrackRecordScreen, likewise.
- `case_detail.py` — CaseDetailScreen: two-pane layout (36-col context
  pane + CaseBriefPanel right pane). Left pane: Static "Case Context",
  Static `case_id`, live `ReasoningCapturePanel(client, case_id,
  operator=<app.identity now>, write_queue=app.write_queue)`. `a` and `x`
  ask core who the operator is first (`operator_check`, `last_refusal`).
  Passes `write_queue` via
  `getattr(self.app, "write_queue", None)` — falls back to None for
  legacy inline-error behaviour if app doesn't expose one. An app
  that holds no OperatorIdentity gives the role label. escape/q →
  `pop_screen`; r → push CaseReviewScreen (deferred import); x →
  `action_reject_proposal` (see `remediation_reject` below); a →
  `action_approve_proposal` (see `remediation_approve` below). `case_id`
  property used by double-push guard. Never constructs its own
  CoreAPIClient (uses `app.client`).
- `case_review.py` — CaseReviewScreen: single-pane with
  CaseReviewPanel; escape/q → `pop_screen`; pushed from
  CaseDetailScreen via `r` key.
- `reject_proposal.py` — RejectProposalScreen (ModalScreen[str|None]):
  names the proposal (`describe_proposal`, markup=False), takes an
  optional reason; Enter dismisses with the reason, escape with None.
- `approve_proposal.py` — ApproveProposalScreen, the same shape for an
  approval (`describe_approval`), stating that respond runs it only with
  `RESPOND_APPROVED_ACTIONS` on and that the case stays open.
- `situation_board.py` — SituationBoardScreen: system-state-at-a-glance
  dashboard; pushed from CaseBenchScreen via `s`; escape/q →
  `pop_screen`; composes SituationBoardPanel. Never constructs its own
  CoreAPIClient.
- `track_record.py` — TrackRecordScreen: pushed from CaseBenchScreen via
  `t`; escape/q → `pop_screen`; r → `TrackRecordPanel.next_range`;
  `TrackRecordPanel.ProposalSelected` → `find_case_id` in an exclusive
  worker, then pushes CaseDetailScreen (a toast when there is no case or
  core does not answer; nothing when the operator has left meanwhile).

### `sre/` (pure async, no Textual)

- `brief.py` — `build_paging_brief(client, case_id) -> PagingBrief`;
  `render_brief(brief) -> str`. PagingBrief fields: `case_id`,
  `service`, `severity`, `summary`, `likely_cause`, `cause_confidence`,
  `blast_radius`, `recommended_action`, `recommended_target`,
  `approval_result`, `state`, `awaiting`, `failed`, `triggers_outside_chain`, and the
  property `handed_over`. `status_line(brief)` is the line the text and the
  widget share. BriefError hierarchy: CaseNotFoundError,
  AnchorVerdictMissingError, CoreUnreachableError.
- `case_bench.py` — `fetch_case_bench(client, state, limit, now) ->
  CaseBenchView`. `CaseSummary(case_id, priority, service, state,
  created_at, age_minutes, briefing)`. `CaseBenchView(ordered_priorities,
  cases_by_priority, flat)`. `PRIORITY_ORDER=("P0","P1","P2","P3")`;
  unrecognised priority → "Other" bucket. `_age_minutes` fail-closed to
  None on malformed ISO/mixed tz. `_group_and_sort`: known priorities in
  canonical order then extras alphabetically. `render_case_bench(view)
  -> str`. CaseBenchError(BriefError).
- `operator_identity.py` — `resolve_operator(flag, environ) -> str`
  (opensrm-4ohq): the `--operator` flag, else `OPERATOR_ENV`
  (`NTHLAYER_OPERATOR`), else `DEFAULT_OPERATOR` ("operator", which
  `reasoning_capture.DEFAULT_AUTHOR` aliases); blank sources fall
  through; a non-printable name (unusual spaces included) raises
  ValueError naming its source.
  `operator_identity(name, *, plaintext=False) -> OperatorIdentity(name,
  recorded)` (opensrm-mww9): `recorded` is nthlayer-common's
  `hash_reviewer(name)` (SHA-256 hex, override spec section 4 default)
  unless `plaintext` or `name` is the role label; `hashed` property.
  `note_author_label(author, own) -> str` (opensrm-ss3b): a note whose
  author is `own.recorded` reads `"<own.name> (you)"`, display only;
  every other author, the role label, `UNKNOWN_AUTHOR` (a note with no
  author) and a missing identity show as stored (the label is shared by
  every unnamed operator).
  `SIMULATORS`, `is_simulator(reviewer)`, `reviewer_label(reviewer)`
  (opensrm-7hdo): the reviewer ids that are programs standing in for an
  operator, and the name shown for a decision's reviewer, with
  "(simulated)" after a simulator's. Used by the post-incident review
  (timeline and overrides) and the track record.
- `operator_check.py` (opensrm-hz6y) — `check_operator(client, named) ->
  OperatorCheck(identity, whoami, problem, unauthorized)`: `GET /whoami`.
  In token mode `identity` is the principal, in plain text (core stores it
  so as `recorded_by`); from a core that authenticates no one (`open`,
  `insecure-no-auth`, or a 404: older than /whoami) it is `named`. A 401, an
  unreadable answer or none is a `problem`, never an open core.
  `decision_refusal(check, approving) -> Refusal | None`:
  UNKNOWN_OPERATOR (a problem), UNNAMED_OPERATOR (no authentication and the
  role label), NOT_ALLOWED (approving needs core's `operator` role,
  rejecting a role that can write). `refusal_message()` words it. Core
  enforces the roles itself.
- `post_incident.py` — `build_post_incident_review(client, case_id) ->
  PostIncidentReview`; `render_post_incident_review(review) -> str`.
  Chronological timeline (asc by `created_at`, ties by `verdict_id`).
  Accuracy from core's derived read: each decision's outcome in effect
  (`derived.outcome_in_effect_id` set) and its `override`, or a pre-9pz6
  in-place override (jmy.19); needs nthlayer-core 4.2.0 or later
  (opensrm-i0jq), and says so (`core_lacks_derived`, opensrm-j5fy). worked/to_improve: confirmed→worked, overridden→to_improve.
  PostIncidentError(BriefError). ReviewState: "in_progress" |
  "resolved". `severity` from latest triage
  `metadata.custom.result.severity` (int only, never fabricated).
  `_is_outcome_resolution()` checks the top-level `type` (core's
  to_dict child), `subject.type` and `verdict_type`; such rows and
  operator notes (`is_operator_note()`) get no accuracy row. `_role()`: an
  entry is named by its own `type`. `VerdictAccuracy`: 5 `override_*` fields
  (override_by, override_at, override_action, override_reasoning,
  override_original_action); all-None when no override. render emits
  `## Overrides` section when any accuracy record has `override_by`
  set.
- `reasoning_capture.py` — `fetch_case(client, case_id) -> dict`
  (public case fetch, used to prime write-queue cache);
  `fetch_operator_notes(client, case_id) -> list[OperatorNote]`;
  `submit_operator_note(client, case_id, text, *, author, verdict=None) ->
  OperatorNote` (`verdict`: the note already built, sent without reading the
  case again; a 409 is a stored note: the id is new, so core holds it
  from an attempt whose answer was lost; `NoteNotConfirmedError`, with the
  verdict sent, when core did not confirm it); `build_operator_note_verdict(case, text, *, author)
  -> Verdict` (pure factory, no I/O, stable ID at build time for
  409-idempotent queue replay; raises ValueError empty text /
  AnchorVerdictMissingError missing anchor);
  `submit_operator_note_verdict(client, verdict) -> APIResult`
  (submits pre-built Verdict directly);
  `operator_note_from_verdict(verdict, case_id) -> OperatorNote`.
  OperatorNote(verdict_id, case_id, author, text, created_at).
  DEFAULT_AUTHOR="operator". Verdict shape: `subject.type="custom"`,
  `verdict_type="operator_note"` (`type` on the wire), an `annotates`
  relation to `case.underlying_verdict` and the same id in `parent_ids`,
  `judgment.action="flag"`, `confidence=1.0`, `metadata.custom.author`.
  `is_operator_note()` reads `type`, or `subject.type`. submit normalises empty/whitespace author →
  DEFAULT_AUTHOR. ReasoningCaptureError(BriefError). Spec:
  opensrm-81rn.4.
- `remediation_reject.py` — `load_reject_target(client, case_id) ->
  RejectTarget | Ineligible`; pure `reject_target(case_id, case, chain)`;
  `build_reject_override(target, reason, *, now, reviewer)` (OverrideEvent
  body); `reject_once(client, target, body) -> RejectResult`, what the screen
  calls, over `reject_and_close`, the writes (`outcome`, `core_reason`, `exc`,
  `why`); `outcome_message(result)`;
  `INELIGIBLE_MESSAGES`, `OUTCOME_MESSAGES`, `RETRYABLE`,
  `describe_proposal`. Design under "Per-feature design".
- `remediation_proposal.py` — what the reject and the approve share:
  `respond_proposal(case, chain) -> Proposal | Ineligible`,
  `load_case_chain(client, case_id)` (the case and its own chain),
  `Ineligible`, `is_pending`, `approved_ids(row)` (the verdicts an approval
  names),
  `proposed_action(verdict)` (None unless it is a proposal of respond's),
  and `core_reason` (core's refusal as one capped, escaped line).
- `verdict_fields.py` — reading a verdict as core returns it, whatever it
  holds: `nonempty_str`, `custom_of`, `result_of` (a respond agent's answer),
  `severity_of`, `confidence_of`, `reasoning_of`, `subject_type_of`,
  `subject_summary_of`, `is_from_respond`, `is_degraded` (the agent failed),
  `approval_result_of`; and a case's chain: `case_of`, `own_chain(case_id,
  chain)`, `triggers_outside_chain(case_id, chain)`. Imports no other `sre/` module but
  `thresholds`.
- `case_context.py` — `find_snapshot(client, service, ids) -> dict | None`,
  `render_context(snapshot, service) -> str` ("" when there is nothing to
  show). Design under "Per-feature design".
- `decision_lease.py` — `decide_once(client, case_id, *, changed, write)`:
  the lease and the second look every approve and reject goes through (see
  `decision_lease` below).
- `remediation_approve.py` — `load_approve_target(client, case_id) ->
  ApproveTarget | Ineligible`; pure `approve_target(case_id, case,
  chain)`; `build_approval_verdict(target, reason, *, now, reviewer)`
  (the `POST /verdicts` dict); `approve_once(client, target, verdict) ->
  ApproveResult`, what the screen calls, over `approve`, the write; `outcome_message`, `INELIGIBLE_MESSAGES` (approve's
  own wording), `OUTCOME_MESSAGES`, `RETRYABLE`, `describe_approval`,
  `approval_id`.
- `track_record.py` — `fetch_track_record(client, range_=Range.DAY, *,
  now=None) -> TrackRecord(range, proposals, counted_since)`, one
  `ProposalRecord` per proposal; pure counts over them: `tally`,
  `by_action`, `confident_rejected(threshold=CONFIDENT)`;
  `find_case_id(client, proposal)`; `render_track_record`,
  `rejected_line`. TrackRecordError(BriefError). Design under
  "Per-feature design".
- `situation_board.py` — `fetch_situation_board(client,
  breach_limit=10, now=None, stale_after=STALE_AFTER_SECONDS)
  -> SituationBoardView`;
  `render_situation_board(view) -> str`. Dataclasses:
  `PortfolioSnapshot(total_services, healthy, warning, critical,
  exhausted, captured_at)`, `BreachEvent(verdict_id, service, summary,
  created_at, severity str|None, breaching_bounds)`,
  `SituationBoardView(portfolio: PortfolioSnapshot|None,
  recent_breaches: list[BreachEvent], queue: CaseBenchView, thresholds:
  list[ThresholdEvaluation], thresholds_truncated: bool)`.
  SituationBoardError(BriefError). Four `asyncio.gather` parallel
  fetches: `_fetch_portfolio` (GET /assessments kind=portfolio_status
  limit=1), `_fetch_recent_breaches` (GET /verdicts
  verdict_type=quality_breach), `fetch_case_bench(now=)`,
  `_fetch_threshold_evaluations` (GET /assessments
  kind=judgment_threshold_evaluation limit=THRESHOLD_SCAN_LIMIT=500;
  truncated when the scan fills its limit). One `now` per refresh
  (default the current UTC time) ages both the queue and the thresholds;
  tests pin it, as with `fetch_case_bench` [opensrm-gvtr]. Cold start (empty
  portfolio rows) → None, not an error. `_project_portfolio`: non-dict
  guard → None; `total_services` not int → None; missing counts via
  `_int_or_zero` → 0. `_to_breach_event`: `_safe_dict()` guards nested
  subject/judgment/metadata/custom; severity only if str. Breaches
  sorted newest-first by `(created_at, id)`. Spec: opensrm-81rn.2.
- `escalation.py` — Stateful poller: `EscalationMonitor.poll(client)
  -> list[EscalationEvent]`. ESCALATION_SEVERITIES=
  frozenset{"high","critical"}, DEFAULT_POLL_LIMIT=20. Cold-start:
  first successful poll records baseline (`_seen_ids` populated) and
  returns [] — no replay spam on relaunch. Delta detection: `_seen_ids`
  set grows unbounded (acceptable at v1.5 demo scale). An
  answer that is not ok is skipped (`_baseline_done` NOT set, so a failed
  first poll doesn't suppress future events); an error the client does
  not turn into a result propagates to the app. `core_reached`: whether core
  answered, if only with an error. While the header says there is no
  connection, the app then checks `/health` at once instead of waiting out the
  backoff (up to 60 s), whichever screen is open.
  `_to_escalation_event()` returns None for low-severity or
  malformed. Sorted newest-first by `(created_at, id)`. EscalationEvent
  dataclass (verdict_id, service, severity, summary, created_at,
  breaching_bounds). `escalation_message(event)` is the toast body:
  summary plus up to TOAST_BREACHING_ROWS=3 breaching rows and a count
  of the rest. Spec: opensrm-81rn.5, opensrm-56ks.
- `stamps.py` — `parse_stamp(raw) -> datetime | None`: core's
  `created_at` as an aware datetime (naive read as UTC), None when not an
  ISO 8601 string; `UNDATED` (datetime.min UTC) sorts an unreadable
  stamp oldest. Shared by `thresholds.py` and `remediation_reject.py`
  [opensrm-1cg0].
- `thresholds.py` — judgment-threshold readouts shared by the two
  modules above (opensrm-56ks). `latest_evaluations(rows, *, now,
  stale_after=STALE_AFTER_SECONDS)`: newest
  `judgment_threshold_evaluation` per (service, data.threshold_key) by
  parsed `created_at` instant, then `id` (offsets compare as times, not
  text); a stamp more than the cutoff ahead of now wins only when no
  believable one exists, and an unreadable stamp only when neither does,
  so neither hides a fresh row [opensrm-69zv]. Outcome parsed with nthlayer-common's
  `ThresholdOutcome.from_dict` (never re-implemented); an unparseable
  newest outcome is shown as `unreadable`, not replaced by an older row.
  Display order breach > not_evaluable/unreadable/stale > within (CORE
  §5.5.6 E4). Stale (opensrm-gu9p): `ThresholdEvaluation.stale_reason`
  from `stale_reason_for(created_at, now=, stale_after=)`, a
  `StaleReason`: `OLD` (more than `STALE_AFTER_SECONDS` before `now`),
  `STAMPED_AHEAD` (more than that after it: clock skew, not health
  [opensrm-gvtr]), `UNDATED` (not a readable ISO 8601 string), or None;
  a negative or NaN `stale_after` raises ValueError [opensrm-5bha]. `stale`
  and `stamped_ahead` are properties read from it, so they cannot
  disagree [opensrm-1cg0]. The cutoff is twice workers'
  default measure heartbeat (2 x 3600s): measure re-emits each threshold
  at least once a heartbeat, checked every 900s run, so a live row is at
  most about 4,620s old at the defaults. Bench cannot see a deployment's
  `MEASURE_THRESHOLD_HEARTBEAT`; a longer one needs a matching
  `stale_after`. A stale row keeps its status, ranks with not_evaluable,
  and the board shows it as `[stale, last <status>]`, or `[stale, stamped
  ahead of now, <status>]` when `stamped_ahead` (skew, not age); never
  dropped.
  `parse_breaching_bounds(custom)` reads a threshold
  breach verdict's `metadata.custom.breaching_bounds` (rows `{bound,
  measured, limit[, segment]}`, workers `breach_readout`).
  `one_line()` escapes control characters, line breaks included;
  `plain_text()` keeps the line breaks; `describe_exception()` is an
  unexpected exception as a short line.
  Test fixtures: `tests/fixtures/threshold_producer_outputs.json`,
  written by `tests/fixtures/generate_threshold_fixtures.py` from the
  producers (run from nthlayer-workers).
- `note_store.py` — unsent notes on disk [opensrm-09d3].
  `NoteStore(root, core_url, keep_days=7)`: `save(StoredNote)`,
  `remove(verdict)`, `load(author, now, known) -> LoadedNotes(notes, expired,
  unreadable)`, which leaves the ids in `known` alone. A JSON file per note in a directory per core URL and
  author (hashed), files 0600 in directories 0700, written whole (a
  temporary file, then a rename). One file per note rather than one for the
  queue, so that Benches running at once need no lock: none rewrites
  another's file, and a note two of them send has one id, kept once by core.
  Per author, because core records who sent a note beside its author. Old
  notes are deleted by their own operator's Bench only, which can say so; a
  file that holds no note is reported and never deleted; a temporary file
  over a day old is what a killed Bench left, and is deleted.
  `default_state_dir(environ)` is `$XDG_STATE_HOME` or `~/.local/state`,
  then `nthlayer-bench`; the CLI adds `notes` and `drafts`. All but what a
  queued note is comes from `FileStore`, which the drafts share.
- `drafts.py` — submitted notes that core did not take, for the operator to
  send again or discard [opensrm-2fq3t]. `Draft(case_id, author, text,
  written_at, id, store_error)`; `DraftStore(FileStore)` keeps them on disk;
  `Drafts(store, no_store_reason)`, one per app, is what the panel uses:
  `keep(draft)`, `discard(draft)`, `of_case(case_id, authors)`, oldest first,
  and `restore(author)` at the start, the only place that gives up old ones,
  because it says so; it leaves out what this run has kept or shown. A draft the disk refuses lasts as long as the run, and
  one whose file cannot be deleted is not offered again in it; the panel says
  both. Drafts that cannot be read are looked for again at each refresh. One
  in `sending` is not offered by another panel on the same case.
- `write_queue.py` — FIFO for operator-note submissions
  during core outages, on disk too when given a `NoteStore`. `WriteQueue` class: `enqueue(verdict, case_id)`
  appends `PendingNote`; `pending()` returns defensive copy;
  `drain(client)` skip-if-locked (`_drain_lock`), replays all pending up
  to the first answer that says core cannot take any now (no connection,
  429, 502, 503, 504) [opensrm-055e],
  201→submitted/drop, 409→duplicates/drop, other errors keep queued,
  unexpected exceptions keep queued (BLE001 broad catch). A kept note
  holds why (`last_error`, logged when it changes); the notes panel shows
  the oldest note's beside the pending count. Stable verdict IDs at enqueue time
  (build_operator_note_verdict called once before queuing) make 409
  reply idempotent. `hold(verdict, case_id)` puts a note on disk while the
  panel sends it, since the client may retry for minutes and the operator
  may quit meanwhile; `enqueue` or `release` ends it. `restore(author)`
  queues what earlier runs left. A disk that fails leaves the note queued in
  memory, `store_error` says why, and each drain tries again. With no store at all
  (no home directory) it is `no_store_reason`, which the CLI gives.
  `PendingNote(verdict, case_id, enqueued_at, last_error, store_error)`,
  `DrainResult(submitted, duplicates, remaining)`. Spec:
  opensrm-81rn.1 acceptance gap.

### `widgets/`

- `polling.py` — `PollingPanel`, the mixin every panel below lists before
  its widget class: refresh on mount and every 5s unless told otherwise (REFRESH_SECONDS),
  `refresh_soon` for one outside the timer (in a worker, so a slow read
  holds up no key, opensrm-is3o), skip-if-locked, timer stopped on unmount. An unexpected exception in
  `_do_refresh` is logged (once while it lasts) and shown through `_render_error`, and the next
  tick tries again [opensrm-6ec6]. While another screen covers the panel its
  ticks do nothing, and it refreshes as soon as it is shown again if it missed
  one; a dialog (`ModalScreen`) leaves it in view, so it goes on [opensrm-oicu].
- `ordered_input.py` — `OrderedInput`, for every input: its keys take effect in
  the order they were pressed, also when several arrive in one read. In
  Textual's own, text overtakes Enter, Backspace and Escape [opensrm-fwpka].
  `ReasonInput`, for the approve and reject dialogs: Enter closes the dialog
  at its own turn, not by a message that later keys overtake [opensrm-px6si].
- `core_text.py` — `CoreText`, the Static for text from core: no markup,
  control characters escaped, line breaks kept [opensrm-hqe8].
- `case_bench.py` — CaseBenchPanel (Vertical): mounts in
  CaseBenchScreen; polls `fetch_case_bench` every 5s
  (REFRESH_SECONDS=5.0); ListView with priority-header ListItems
  (`PriorityHeader`) interleaved with case rows (`CaseRow`, which
  carries its CaseSummary); no widget id is made from a case id;
  `on_list_view_selected` skips priority-header rows silently; posts
  `CaseSelected(summary)` message; `_format_row()` helper.
- `case_brief.py` — CaseBriefPanel (VerticalScroll): mounts in case-detail
  right pane; calls `build_paging_brief`; `_CAUSE_PLACEHOLDER` dict
  keyed by BriefState; BriefError renders inline. Below the brief, the
  Context block (`case_context` below).
- `case_review.py` — CaseReviewPanel (VerticalScroll): calls
  `build_post_incident_review`; BriefError renders inline.
- `reasoning_capture.py` — ReasoningCapturePanel (Vertical): mounts in
  case-detail left context pane; params: client,
  case_id, operator (a callable giving the OperatorIdentity now: the author
  of a note, and whose own notes `note_author_label` names,
  opensrm-ss3b), named_operator (who they said they are), refresh_seconds,
  write_queue (WriteQueue|None), drafts (Drafts, else its own).
  compose: Static #notes-title, Vertical #notes-box (holds VerticalScroll
  #notes-list, no taller than its notes), Input
  #note-input, CoreText #status, CoreText #error. Each refresh calls
  `fetch_case()` (populates `_cached_case`) +
  `fetch_operator_notes()`. A submit builds the note from `_cached_case`
  and holds it in the queue's store before sending it (`_hold`).
  `_render_notes` mounts a Label per new note (markup=False, one line
  each) and changes the others in place, so a refresh does not move the
  reader [opensrm-mya5]. A list at
  its end is anchored before each update, so it follows the newest note
  until the reader scrolls away. "(no notes yet)"
  when empty. `_render_error` updates `#error`
  without clearing input or notes list. `on_input_submitted`: guards
  empty/whitespace, `_submit_in_flight` bool guard against
  double-submit, spawns `asyncio.create_task(_do_submit)`.
  `_do_submit`: try/finally always clears `_submit_in_flight`; clears
  the input once the note is stored or queued, unless other text was typed
  there meanwhile (`_clear_submitted`). On failure `_submit_failed` keeps
  the note as a draft: in the input, or, if other text is there, in
  `_unsaved`; on
  CoreUnreachableError: if write_queue and `_cached_case` available,
  builds verdict via `build_operator_note_verdict` and enqueues
  (shows "Pending submission"), else legacy inline-error
  path. A note that was sent but not confirmed (`NoteNotConfirmedError`)
  is queued as the verdict that was sent: core keeps one copy per id.
  Bench's first write path.
- `situation_board.py` — SituationBoardPanel (VerticalScroll): mounts
  in SituationBoardScreen; calls `fetch_situation_board`; two CoreText
  children, `#body` and `#error`; CoreUnreachableError and
  SituationBoardError render inline.
- `track_record.py` — TrackRecordPanel (Vertical): the counts as text in
  `#body`, the confident and rejected proposals as a ListView,
  `#rejected`, whose cursor stays on its proposal across a refresh; at
  most `MAX_ROWS` are listed.
  Refreshes every 30 s; `next_range()`.

## Test suite

- `conftest.py` — autouse `_quiet_escalation_monitor` fixture: patches
  `EscalationMonitor.poll` → async no-op for all tests EXCEPT
  `test_sre_escalation.py` (exempted by `request.node.path.name`
  check); prevents unmocked `get_verdicts` round-trips from doubling
  suite runtime when escalation poller fires during `BenchApp.run_test`.
  Autouse `_quiet_operator_check` does the same for the app's `GET /whoami`,
  and clears `NTHLAYER_CORE_TOKEN`.
- `smoke/test_imports.py` — walks every module under `nthlayer_bench`
  via `pkgutil`; asserts every `__all__` symbol resolves via
  `getattr`.
- `smoke/test_cli.py` — asserts the `nthlayer-bench` console script is
  on PATH and `--help` exits 0 with non-empty stdout.
- `test_app.py` — `_empty_case_bench()` context manager;
  TestConnectionStatus, TestReconnectBackoff (pure
  `_compute_next_interval` tests), TestConnectionStatusBackoffState,
  TestConnectionInHeader (every screen's header, changes of state,
  colours, an answer to the breach poll ending the backoff),
  TestBenchApp (creates, stores initial_case_id, closes client on
  exit, chains super on close error, exit without client, pushes
  CaseBenchScreen when no initial_case_id, pushes CaseDetailScreen on
  mount when initial_case_id set, deep-link pop returns to case bench,
  write queue + escalation integration, recorded operator and its
  subtitle).
- `test_cli.py` — `_validate_case_id`: unset/empty/whitespace → None,
  strips whitespace, passes normal IDs, rejects /, ?, #, leading `..`;
  `--operator` / `NTHLAYER_OPERATOR` reach BenchApp hashed unless
  `--plaintext-operator`, a non-printable name exits.
- `test_screens_*.py` — one file per screen (`test_screens_reject_proposal.py`
  and `test_screens_approve_proposal.py` drive the reject and approve
  flows through CaseDetailScreen; `test_screens_operator_check.py` drives
  both against each answer core gives about who the operator is).
- `test_workflow_actions.py` (opensrm-8js76) — every action from outside
  GitHub is pinned to a commit with its version beside it, nothing merges a
  pull request by itself, and the jobs that can write or read a secret, with
  their steps and permissions, are a known list and use no uv cache.
- `core_read.py`, `threshold_fixtures.py`, `remediation_fixtures.py`,
  `track_record_fixtures.py`, `case_fixtures.py`, `respond_read.py` — fixture helpers traced to core, to respond (its
  `read_decision`, copied from nthlayer-workers 5.4.0) and to the
  producers, not to bench.
- `fixtures/case_producer_outputs.json` — cases as measure, correlate and
  respond write them; `fixtures/generate_case_fixtures.py` runs their code to
  make it, and `case_fixtures.py` serves it as core would.
- `fixtures/lease_answers.json` — core's own answers about a named lease;
  `fixtures/generate_lease_answers.py` asks it, and `deciding_core.py` serves
  them, with the case, to two Benches.
- `fixtures/notes_1_17_0/` — a queued note as the released 1.17.0 left it on
  disk (`fixtures/generate_stored_note.py`): its place and format must go on
  being found.
- `fixtures/core_auth_answers.json` — core's own answers about who calls, and
  its refusals of a note;
  `fixtures/generate_core_auth_answers.py` asks it, and `core_auth.py`
  reads them through nthlayer-common's client.
- `test_sre_*.py` — one file per SRE logic module; defensive guards
  pinned. Across the modules that read a case: `test_sre_case_chain.py`
  (against what the producers write) and `test_sre_case_hostile.py` (every
  field of it given every kind of value).
- `test_quit_waits_for_decisions.py` — a quit while a decision is on its way to
  a core that holds, refuses or never gets it [opensrm-5b6eg].
  `test_quitting.py` — the wait for the earlier keys, on slow widgets.
- `test_notes_across_restarts.py` — an unsent note or a draft from one Bench to the
  next: the app run and quit as the command does it, against a core on a
  socket that refuses, says nothing, or stores the note and says nothing
  [opensrm-09d3].
- `test_panels_hostile_core.py` — every panel, screen and toast against
  payloads core accepts but bench does not expect, escape sequences, and
  connections dropped mid-answer.
- `test_widgets_*.py` — one file per widget; lifecycle, error states,
  `markup=False`, reentrant guard, double-submit guard, timer
  unmount.

## Per-feature design

### `case_bench` — P4 operator queue (opensrm-81rn.3)

Priority-grouped list of active cases. Operator home view.

- `PRIORITY_ORDER = ("P0", "P1", "P2", "P3")` — single source of truth
  for display order and membership test.
- Unrecognised priority strings land in "Other" bucket at end —
  operators never lose visibility on malformed cases.
- Bucket sort: oldest `created_at` first within each priority
  (longest-waiting cases top of bucket).
- `_age_minutes` fail-closed to None on malformed ISO 8601 / mixed
  naive/aware datetimes (mirrors `post_incident.py` pattern).
- `CaseBenchError` inherits `BriefError` — single widget-level catch
  covers all SRE surfaces.
- Logic module (`sre/case_bench.py`) has no Textual import; widget
  (`widgets/case_bench.py`) has no logic beyond calling
  `fetch_case_bench`.
- Widget double-push guard: `CaseBenchScreen` skips pushing
  `CaseDetailScreen` if topmost screen is already that case —
  operator can mash Enter without stacking duplicates.
- Core accepts any non-blank string as a case id, Textual only letters,
  digits, `_` and `-` as a widget id. Each `CaseRow` therefore carries
  its own case, and selection reads it from the row: a refresh between
  the key press and the handler cannot open another case
  [opensrm-9t7p].
- A refresh never moves the operator's cursor [opensrm-8545]. The same
  cases in the same order are updated in place; any other change
  rebuilds the list and `_restored_cursor` puts the cursor back on its
  row, or on the nearest case if that row is gone. A list the operator
  had scrolled away from the cursor keeps its scroll position instead.
- Text from core goes through `one_line` (`sre/thresholds.py`) before it
  is shown in the queue: an id or a briefing may hold escape sequences.
  The case keeps the id as sent.
- The scroll after a rebuild waits until the new rows are laid out
  (`screen_layout_refresh_signal`): an after-refresh callback can run
  before that, most often under an open case.
- An unexpected exception in a refresh is logged and shown inline, and
  the next tick tries again. Leaving the timer callback, it would end
  the app, on every relaunch while the same data is open.

### `brief` (opensrm-81rn.4) — P4 SRE operator surface

Spec:
`nthlayer/docs/superpowers/specs/2026-04-28-p4-bench-brief-design.md`.

Migrated from `nthlayer-respond/feat/opensrm-0rg-cli` (sre/brief.py).
Highest-priority SRE command.

- Input: `case_id` (not incident_id or verdict_id) — cases are the
  Tier 1 first-class concept.
- Lineage anchor: `case.underlying_verdict`; walks **descendants** to
  find the response chain.
- Brief shape: current-state snapshot — latest verdict per role
  (triage / investigation / remediation: respond's `AgentRole`), filtered
  on `subject.type`. Until opensrm-yur3 it looked for `correlation`, which
  nothing writes, so no brief showed a cause or a recommendation.
- Severity and blast radius are in triage's `metadata.custom.result`
  (workers 8.2.0 and later; an older one stores neither). A breach verdict
  has no reasoning, so a new case shows its subject summary.
- Only the case's own verdicts: `own_chain`, see `case chain` below.
- After an approval, respond writes a second remediation verdict, naming
  the action as `approved_action`: `approval_result` holds its summary, and
  there is no recommendation.
- A failed agent (`judgment.tags` holds `degraded`) writes its own error as
  the reasoning, and respond then hands the incident to a person, whichever
  agent it was. The brief does not show that error, awaits no proposal, asks
  for manual intervention, and names the agent in its status line
  (`Status: investigation failed`). When respond's closing communication fails,
  after the proposal, only the status line changes. Only a failed agent escalates: a
  low-confidence answer goes on to approval. An incident respond gives up on
  (a step timeout) has no verdict to say so, and the brief goes on waiting
  (opensrm-g8eaa) [opensrm-m81ag]. When the failed triage is itself the anchor (no
  breach verdict), the summary is the case's `briefing`.
- `triggers_outside_chain`: what opened the incident and is not in the case's chain, for
  the Context block. Empty when respond's fallback opened it from a breach
  alone, and then no snapshot is looked for [opensrm-1krqj].
- `BriefState`: minimal → triage_complete → investigation_complete →
  remediation_proposed.
- `severity` is None when missing — never fabricated (legacy
  defaulted to 3).
- Tie-breaking on identical `created_at`: by `verdict_id`
  (deterministic).
- State derivation uses `_STATE_TABLE` lookup dict keyed by
  `(triage_present, investigation_present, remediation_present)` — no
  regex, no conditional chains.
- Logic module (`sre/brief.py`) has no Textual import; widget
  (`widgets/case_brief.py`) has no logic beyond calling
  `build_paging_brief` and reading the context once.

Migration receipt (legacy → v1.5):

- Sync + SQLiteVerdictStore + incident_id → async + CoreAPIClient +
  case_id.
- `by_lineage(direction="both")` → `get_descendants` only.
- No explicit BriefState field → explicit `BriefState` + `awaiting`
  list.
- `severity` defaults to 3 → None when missing (never fabricated).

Blocking dependency (Bead 1): "Respond — structured remediation
emission" must land and soak 24h before this bead. Bead 1 adds
`proposed_action` and `target` to `metadata.custom` at 4 emission
sites in nthlayer-workers respond module. The brief reads those
fields for `recommended_action` / `recommended_target`.

### case chain (opensrm-ohn6)

A case's verdicts are its `underlying_verdict` and that verdict's
descendants, and two cases can have the same one. respond skips a snapshot
only when every breach in it has an incident already; when the fallback
opened one on breach A and the snapshot holds A and B, a second incident
opens, and its case is anchored on A too. The descendants of A are then
both incidents' verdicts, so an approval or a reject could reach the other
incident's proposal.

- `own_chain(case_id, chain)` leaves out what belongs to another case, and
  the brief, the review, the notes, `x` and `a` all read through it.
- Whose a verdict is comes from the verdict: respond's name their incident
  in `subject.ref`, and respond opens every case as `case-<incident id>`;
  an operator note's `subject.ref` is the case id. An approval or an
  outcome names only its parent, so it goes where its parents go.
- A verdict that names no case (the breach, a respond row with no `ref`)
  stays.

### `case_context` (opensrm-tko8.6) — the Context block

Design: `nthlayer/docs/superpowers/specs/2026-12-16-deterministic-context-design.md`.

- Shows what correlate resolved from the breached service's manifest and
  stored on the snapshot (`data.context`): runbook, documentation, breached
  SLO queries, in full, each with the manifest field it came from; then how
  many changes correlate found before the breach, and whether that count is
  complete (`change_lookup.status`). correlate also keeps the changes of the
  minute after the breach (`change_skew_seconds`); those are not counted.
- The snapshot is the one respond's verdicts name (`lineage.context`), not
  the nearest in time. An incident the breach fallback opened names none,
  and shows no context.
- Core has no read by id for an assessment: `find_snapshot` looks through
  the service's newest 100 snapshots, then 1000, core's cap. Older than
  that, or deleted by retention (90 days), it is not found, and there is no
  block.
- One read per case screen, not per refresh: a snapshot never changes. It
  runs in a worker, outside the refresh lock: a slow one would otherwise
  hide a new proposal until it ended. A
  read that fails is tried again at the next refresh, and says so in the
  block's place without touching the brief.
- The block appears once respond's first verdict is in core, moments after
  the case opens.

### `post_incident` — P4 SRE operator surface

Spec:
`nthlayer/docs/superpowers/specs/2026-04-26-respond-sre-cli-inventory-for-bench.md`
(section 5).

Migrated from `nthlayer-respond/feat/opensrm-0rg-cli`
(sre/post_incident.py). Second-highest-priority SRE command.

- Input: `case_id` (same anchor as brief — `case.underlying_verdict`).
- Timeline: chronological ascending by `created_at`; ties broken by
  `verdict_id` (deterministic).
- Accuracy: from core's derived read, never by finding outcome children
  (opensrm-i0jq). Core returns each verdict with its outcome in effect
  (the latest outcome child) and names that child in
  `derived.outcome_in_effect_id`; when it is set, `outcome_status` is
  that outcome's status. Needs nthlayer-core 4.2.0 or later: against an
  older core no decision reads as resolved, except a pre-9pz6 in-place
  override. When no verdict in the chain carries a `derived` mapping
  (such a core returns rows as stored), `PostIncidentReview.core_lacks_derived`
  is set and the renderer, and so the review panel, shows
  `CORE_LACKS_DERIVED_NOTE` (opensrm-j5fy). Nothing is logged: the panel
  rebuilds the review every 5s.
- `_is_outcome_resolution()` checks the top-level `type` (core 4.2.0+
  writes its children with common's `to_dict`, `subject.type` `custom`),
  `subject.type` and `verdict_type`; such rows get no accuracy row.
  Neither do operator notes (`is_operator_note()`), which decide nothing.
- An entry's role (`_role()`) is its own `type`; its `subject.type` says only what it is about (`evaluation`
  for a breach, `custom` for a note or an approval) [opensrm-wawm.1].
- `worked`/`to_improve` classification: confirmed → worked,
  overridden → to_improve; `partial`/`superseded`/`expired`/None
  silently skipped (surface only clear signals).
- `severity` from latest triage verdict's
  `metadata.custom.result.severity` — must be `int`, never fabricated.
- `duration_minutes`: `case.created_at` → latest verdict
  `created_at`; fail-closed (None) on malformed ISO 8601, mixed
  naive/aware datetimes, or empty chain.
- `PostIncidentError` inherits `BriefError` — widget-level catch
  covers both brief and review surfaces.
- Partial review for in-progress cases: `state="in_progress"`, DRAFT
  banner rendered; no blocking wait for resolution.
- `render_post_incident_review()` produces markdown-shaped output;
  `[bold]` markers NOT parsed (markup=False in widget).
- `VerdictAccuracy` carries 5 `override_*` fields (jmy.19):
  `override_by`, `override_at`, `override_action`,
  `override_reasoning`, `override_original_action` — populated from
  the `override` of the outcome core reads in effect (an override
  child's), or of a pre-9pz6 in-place override on the original; all
  None when no override. A later outcome child is in effect over an
  in-place override, override included (A1 §4.6 C3). The in-place
  `overridden` status is surfaced only when no outcome child exists AND
  `outcome.override.by` is non-empty (prevents empty-override
  fabrication). `render_post_incident_review()` emits `## Overrides`
  section showing attribution (by, at), action transition
  (`original_action → action`), and reasoning; section omitted
  entirely when no accuracy record has `override_by` set.

Navigation: accessed via `r` key on CaseDetailScreen → pushes
CaseReviewScreen; escape returns to case detail.

### `reasoning_capture` — P4 operator note feed (opensrm-81rn.4)

Bench's **first write path**. Operator notes attached to a case,
persisted to core as `operator_note` verdicts.

- Input: `case_id`; verdict hangs off `case.underlying_verdict`
  (parallel sibling to triage/correlation verdicts — not chained
  serially).
- Verdict shape: `subject.type="custom"` (operator_note not in
  VALID_SUBJECT_TYPES), `verdict_type="operator_note"`,
  `judgment.action="flag"`, `confidence=1.0`, `metadata.custom.author`.
- Core returns the type as the top-level `type`; it has no
  `verdict_type` key, and looking for one hid every note until
  opensrm-rnlg. `is_operator_note()` also takes a row with the type only
  on `subject.type`.
- The note names the case verdict twice: an `annotates` relation says what
  it is about (verdict-wire-shape.md, decision 3), and `parent_ids` is how
  it is read back, since core's descendants route walks nothing else
  [opensrm-fl8y]. `parent_ids` goes when core can be asked for verdicts by
  relation [opensrm-62qy].
- Text typed while a note is being sent stays in the input
  [opensrm-2ton].
- Empty/whitespace author normalised to `DEFAULT_AUTHOR="operator"` at
  submit boundary — prevents round-trip mismatch (submit writes `""`,
  fetch reads `"unknown"`).
- `ReasoningCaptureError(BriefError)` — single widget-level catch
  covers all SRE error paths.
- Widget `_submit_in_flight` bool guard: set synchronously before task
  spawn, cleared in try/finally — prevents double-POST on rapid Enter
  presses.
- On submit failure the note becomes a draft (`drafts.py`), kept until the
  operator sends or discards it [opensrm-ga2a, opensrm-2fq3t]. It stays in the
  input or goes back into one emptied meanwhile. If the operator has typed
  something else there, it is shown below every error (`_unsaved`; the
  first two and a count) and goes back into the input once the next note is
  stored or queued, or on Enter in an empty input. Not as soon as the input is
  empty: a held Backspace would discard one after the other.
- The input does not select its text on focus, as Textual does by default: the
  first key would replace a note that was given back.
- The draft in the input (`_draft`) is what the input says: each edit is
  written to disk, and emptying the input discards it. Typed text that was
  never submitted is no draft, and leaving the case drops it.
- The panel shows a case's drafts when it opens, and again when core names
  another operator: those of the operator core named, and those under the name
  they gave, written before core had answered. A note is on disk once while it is sent: as a queued note
  if it could be built, else as a draft. So a Bench that quits meanwhile does
  not both send it and give it back.
- A note refused after its case was closed is announced in a toast.
- One malformed note does not hide the others: a field of the wrong type
  reads as missing.
- `_render_error()` does not clear the notes list: stale notes are
  more useful than a blank pane during a network glitch.
- Logic module (`sre/reasoning_capture.py`) has no Textual import;
  widget has no logic beyond calling `fetch_operator_notes` /
  `submit_operator_note` / `build_operator_note_verdict`.
- `fetch_case()` public companion exposes the private `_get_case()` so
  the panel can cache the case dict for offline queuing without a
  fresh fetch (which would itself fail during an outage).
- `build_operator_note_verdict()` pure factory: called once at
  submit-time or at enqueue-time, never at drain-time — stable ID is
  the contract that makes 409-idempotent replay correct.
- The operator's own notes read `<name> (you)` (opensrm-ss3b): since
  opensrm-mww9 core stores a hash as their author, which the operator
  could not recognise. Matched on the recorded value, so notes written
  under another identity (an earlier plain-text name, say) show as
  stored.

### `escalation` — P4 toast notifications (opensrm-81rn.5)

App-level breach notification surface. `EscalationMonitor` lives on
`BenchApp` so toasts fire regardless of which screen the operator is
viewing.

- Stateful class (not stateless function): delta-detection across
  polls requires per-session memory of seen verdict IDs — `_seen_ids`
  set.
- Cold-start semantics: first successful poll establishes baseline and
  returns [] — operator is not spammed with every breach in history on
  relaunch.
- An answer that is not ok is skipped silently: the operator already has
  inline-error UX on primary panels; `_baseline_done` NOT set on failure
  so a failed first poll doesn't suppress real future events.
- An unexpected exception is logged and announced with one toast until a
  poll works again, which a second toast says: no panel would show that
  alerts have stopped [opensrm-6ec6].
- `BenchApp.notify` shows every toast as plain text with control
  characters escaped; the breach summary is one line, so that it cannot
  forge a breaching row [opensrm-hqe8].
- `ESCALATION_SEVERITIES = frozenset{"high", "critical"}` —
  low-severity breaches stay off the toast queue; only "wake up and
  look" events surface.
- `_seen_ids` grows unbounded at v1.5 scale (demo/single-operator
  sessions); prune-to-last-N deferred for large deployments.
- `_SEVERITY_TO_TEXTUAL` dict in `app.py` maps severity → Textual
  toast severity ("critical"→"error" red/persistent, "high"→"warning"
  orange) — hoisted to module scope so mapping is greppable in one
  place.
- `_escalation_lock` on `BenchApp`: skip-if-locked prevents duplicate
  toast dispatch when a slow core lets the 5s interval fire mid-poll.

### `write_queue` — P4 offline note submission (opensrm-81rn.1)

Deferred write path for operator notes during core outages. Notes
typed during an outage are queued, on disk too, and replayed automatically
when core recovers, by this Bench or by the operator's next one.

- Verdict ID is stable from before the first send:
  `build_operator_note_verdict()` is called once, so
  every replay submits the same ID → core returns 409 on duplicate →
  dropped cleanly.
- 409 is **not** an error: queue drops the entry on 409 so a
  partial-success replay (note accepted on first attempt, core died
  before ACK reached panel) never duplicates entries in the audit
  trail.
- On disk [opensrm-09d3], see `note_store.py` above. The panel puts a note
  there before its first send (`WriteQueue.hold`): the client retries for
  about 7 s when core is down, and for minutes when it hangs, and a note
  whose operator quit meanwhile was lost. A quit closes the client, which
  fails the request in flight, and then cancels what still runs; both leave
  the note on disk.
- Not queued: a note core refused at the first send, and one written before
  the case was first read, which cannot be built yet. Both are drafts
  (`drafts.py`): the operator sends them, never the queue.
- `WriteQueue.drain()` owns its own `asyncio.Lock` (skip-if-locked):
  app-level 5s timer can fire while a previous drain is in progress on
  a slow core; second caller returns `DrainResult(remaining=N)`
  immediately rather than racing the queue.
- A pass stops at the first answer that says core cannot take any note
  (`_CORE_CANNOT_ANSWER`): the client retries each one for about 7 s
  first, so five queued notes held up a pass for 35 s. There is no batch
  size: a core that is up took 200 notes in 0.3 s [opensrm-055e].
- `_drain_write_queue()` on `BenchApp` skips entirely when queue is
  empty (`len == 0`) to avoid unnecessary core round-trips.
- Recovery toast: `_drain_write_queue` emits one `app.notify` when
  `result.submitted > 0` so operator sees confirmation; 409s
  ("already submitted") drop silently to avoid toast spam during the
  recovery window.
- `ReasoningCapturePanel` falls back to legacy inline-error path when
  `write_queue is None` or `_cached_case is None` (first-submit-
  before-first-refresh) — never silently lose operator work.

### `remediation_reject` — reject a remediation proposal (opensrm-5rjv)

In worker mode respond stops at AWAITING_APPROVAL whenever its
remediation proposes an action; respond resolves only the cases of
RESOLVED incidents, so a case nobody decides stays open and learn's
retrospective closes it as `max_age`. Since opensrm-zcup respond reads the
decision from core; the approve is `remediation_approve` below. Rulings:
opensrm-5rjv, 2026-12-12.

- A reject is an override of the remediation verdict, as respond's
  `Coordinator.reject` treats it: `POST /verdicts/{id}/override`
  (`corrected_action="reject"`, `reviewer` the note author value,
  `reason` the operator's text, `decision_id` the verdict's or its id),
  then `PUT /cases/{case}/resolve` with `resolution_id`
  `override-<id>`, the child core writes. No Bench verdict shape.
- Eligibility (`reject_target`): case `pending` or `leased`; the newest
  verdict produced by `nthlayer-respond` (by `created_at`, id) is a
  remediation with `metadata.custom.proposed_action` set and a pending
  outcome in effect (`derived.reversed` false). Only respond's verdicts
  are compared, so an operator note does not hide the action. Each
  refusal is an `Ineligible` member with its own message.
- The override body is built once per confirm and kept for retry:
  core answers an identical replay 200. `UNREACHABLE`,
  `CASE_NOT_RESOLVED`, `LEASE_UNANSWERED`, `CASE_BUSY` and `CASE_UNREAD`
  (`decision_lease` below) keep it on the screen; the next `x` re-reads the
  case first, replays the body with no second dialog if the same
  proposal is still pending, and drops it if the case closed or someone
  else overrode it. Every other outcome clears it; a resolve 404 is
  `CASE_NOT_FOUND`, not retried. A resolve 409 naming our own
  `override-<id>` counts as closed.
- The load and the writes run in Textual workers, never in the key
  handler: Textual awaits async actions in the message loop, and each
  core call may retry for minutes, which would hold every key. The read
  runs on the screen (it dies with it); the writes run on the app
  (`app.run_worker`), so leaving the screen cannot cut a reject off
  between override and resolve. One reject per case at a time: the claim
  is app-level, keyed by case id (`_DECISIONS_IN_FLIGHT`, shared with the approve), because a
  reopened case is a new screen while the first reject may still be
  writing. It is released when the read ends without handing off, when
  the write ends, or on unmount if the read never started.
- Reviewer is the principal core authenticated (opensrm-hz6y,
  `operator_check`), in plain text. Where core authenticates no one, it is
  the name given (opensrm-4ohq: `--operator`, else `NTHLAYER_OPERATOR`, else the role label
  `operator`, which may not decide): a SHA-256 hex of the name unless `--plaintext-operator`
  (opensrm-mww9; the role label is never hashed). Note authors use the
  same value. Core trusts this wire (`pre_redacted`), so the Bench is
  where the privacy default is applied. The hash is a pseudonym, not
  anonymity (unsalted: a guessed name can be hashed and matched), and the
  name is hashed exactly as given, as the override-adapter does.
- A reject that failed after its override landed (the screen holding the
  retry gone, or Bench restarted) is finished: when the remediation's
  outcome in effect is the Bench's own `override-<id>` (action `reject`,
  `source_system` nthlayer-bench), `x` is resolve-only
  (`override_recorded`), with no dialog and no new override
  (opensrm-5rjv, 2026-12-13). Anyone else's override still reads `NOT_PENDING`.
- A refused override (`REFUSED`, another 4xx such as 400
  `decision_id_mismatch`) carries core's reason, `error` plus `detail`,
  escaped onto one line and capped at 200 characters; `outcome_message`
  appends it to the toast (opensrm-58bj). A 422 is split by its code
  (opensrm-c5ik): core sends `override_not_open` when the outcome in
  effect is not open (`PROPOSAL_NOT_PENDING`, no reason; nthlayer-core
  4.6.0, opensrm-921s); a core before that sent a `validation_error`
  with no `detail`, still read as `PROPOSAL_NOT_PENDING` (opensrm-gdnv).
  Any other 422 (a `validation_error` with a `detail`, `invalid_json`)
  is core refusing the body itself and reads `REFUSED` with core's
  reason. Only `REFUSED` carries one.
  Every outcome is also logged on the module's stdlib logger, INFO for
  `CLOSED` and WARNING otherwise, in one format: case id, remediation id,
  outcome, resolve-only flag, `core_reason` (core's words only) and `exc`
  (the exception type when the attempt raised, which logs outcome
  `exception` and re-raises; the screen then offers the retry, as for an
  override or approval core did not confirm; a resolve that raised after the
  override landed is `CASE_NOT_RESOLVED`, not an exception [opensrm-6ec6]). A missing override body raises ValueError
  unlogged: nothing reached core. The
  Bench configures no log handler, so where that lands is the embedder's
  choice, as for `write_queue` and `escalation`.
- Known limit: a proposal older than learn's 7-day expiry reads expired
  (not pending) and cannot be rejected.
- Fixtures: `tests/fixtures/remediation_producer_outputs.json`, written
  by `generate_remediation_fixtures.py` running respond's agents in
  worker mode from the workers checkout; core's read via
  `tests/core_read.py`.

### `remediation_approve` — approve a remediation proposal (opensrm-bjay)

Respond's worker (nthlayer-workers 5.4.0, opensrm-zcup,
`respond/approval.py` `read_decision`) reads the decision on an
AWAITING_APPROVAL incident from the remediation verdict's children: the
override is a reject, and reject wins; otherwise an `approval` child is an
approve. Design: the zcup design note, rulings 2026-12-14.

- The approval is a verdict sent with `POST /verdicts`: `type`
  `approval`, `parent_ids` [the remediation id], `judgment.action`
  `approve` (`reasoning` the operator's optional text), `producer.system`
  nthlayer-bench, `subject` `custom` with `ref` the remediation id (common
  refuses `approval` as a subject type), `metadata.custom.reviewer` the
  operator as a reject records them. Respond reads only `type`,
  `parent_ids`, `judgment.action`, `producer.system` and `created_at`.
  Not an override: core counts every override as a reversal.
- Its id is `approval-<remediation id>`, as core names its override
  child. The verdict is built once per confirm and kept for retry; a
  replay core already holds, or a second operator's approval, meets 409
  `duplicate` and reads `ALREADY_APPROVED`, so a proposal never gets two.
  `UNREACHABLE` (transport or 5xx) is retried, as are `LEASE_UNANSWERED`,
  `CASE_BUSY` and `CASE_UNREAD` (`decision_lease` below); another 4xx is `REFUSED` with
  core's reason.
- Eligibility (`approve_target`): the reject's proposal
  (`respond_proposal`: open case, respond's newest verdict a remediation
  proposing an action) whose outcome in effect is pending, so neither
  reversed (rejected by anyone, the Bench included) nor settled, read as
  respond reads it (an explicit `status` must be `pending`, so
  `{"status": null}` is not approvable, though the reject takes it as
  pending); and no
  child respond would read as an approval of it already in the chain
  (`ALREADY_APPROVED`; core's descendants are transitive, so it is
  there). No service is needed, unlike the override.
- Approving executes nothing and leaves the case open. Respond runs the
  action only with `RESPOND_APPROVED_ACTIONS` on (default off), then
  resolves the case; off, the proposal keeps waiting and `x` still
  rejects it. A reject that lands before the run starts stops it
  (respond re-checks just before executing).
- Runs as the reject does: read on the screen, write on the app, and one
  decision per case in flight (`_DECISIONS_IN_FLIGHT`, shared with the
  reject, so a reject and an approve of one case never write at once).
  Every outcome is logged, INFO for `APPROVED`, WARNING otherwise.
- Quitting (`quitting.py`) [opensrm-5b6eg]. A quit used to close the client
  under a decision being sent: it was lost, or a reject stored its override and
  left the case open. Now every worker that takes a decision to core is in the
  `DECISION_WORK` group, a retry's read included, and a quit waits for them
  without a time limit. Such a read runs on the app too: `q` `q` leaves the
  case first, which cancelled it. A decision core has not confirmed (any outcome but an
  "information" one, or not sent) is told to the app
  (`BenchApp.decision_not_taken`), and the Bench then stays open: the retry is
  only in memory. The read before a dialog holds up no quit: nothing is
  decided yet. Notes do not either: they are on disk.
- Textual runs Ctrl+Q ahead of an Enter from the same read, so a quit first
  waits for the earlier keys (`earlier_keys`): twice up from the focused widget
  to the app, once for the keys and once for the messages they cause.

### `decision_lease` — one decision on a case at a time (opensrm-o6c5)

An approve and a reject from two Benches could both land, each made without
knowing of the other. The screen now writes through `approve_once` and
`reject_once`, both on `decide_once`: take a lease, read the case again,
write only if it still takes this decision, release the lease. Decision:
`nthlayer/docs/superpowers/decisions/bench-decision-lease.md`.

- The lease is core's named lease `bench-decision-<case id>`
  (`POST /leases/{name}`, core 5.3.0), not the case lease
  (`PUT /cases/{id}/lease`), which would take the case out of the queue
  (`state=pending`), uses the caller's clock, cannot be renewed by its
  holder and may be released by anyone.
- It is held for the check and the write, never while a dialog is open, so
  a dialog left open holds no one up. The second operator learns of the
  first's decision on confirming.
- `HOLDER` is random per process and names no one; core records the token's
  principal beside it. The same Bench renews, so a lease it failed to
  release does not stop its own retry.
- Outcomes added to both enums, in all of which nothing is written:
  - `CASE_BUSY`: another Bench is writing. Kept for a retry, which checks
    again. `free_at` is when core says that Bench's lease runs out.
  - `CASE_CHANGED`: with `why`, an `Ineligible`. The stored decision is dropped.
  - `CASE_UNREAD`: the case could not be read again. Kept for a retry, whose own
    read says why.
  - `LEASE_UNANSWERED`: core did not answer about the lease, or with a 5xx. Kept
    for a retry.

  Core refusing the lease is `REFUSED` with its reason, and nothing is written
  either. `UNREACHABLE` is a write core did not confirm: it may have landed.
- A reject may follow an approval (reject wins in respond), but only by an
  operator who was shown it: `RejectTarget.approved`, which the dialog says.
- A reject with only its resolve left takes no lease: it is decided.
- `LEASE_SECONDS` outlasts the check and one write with common's retries. A
  Bench that stops halfway blocks decisions on that case until then.
- A core before 5.3.0 answers 404: the decision goes on without the lease,
  the check still made.
- Known limits: a write core did not confirm and takes only after the lease
  ran out, or was released, is not covered (it is released so that an outage
  does not also keep the others from deciding); nor is a decision written by
  something other than the Bench.

### `situation_board` — P4 operator dashboard (opensrm-81rn.2)

System-state-at-a-glance view composing three live signals: portfolio
health roll-up, recent quality breaches, and active case queue.

- Three parallel `asyncio.gather` fetches per cycle — portfolio,
  breaches, queue are independent core round-trips, no reason to
  serialise.
- Fail-closed: `status_code==0` on any fetch → CoreUnreachableError
  (single inline error rather than half-rendered dashboard).
- Cold start (worker hasn't produced a `portfolio_status` assessment
  yet) → `portfolio=None`, renderer shows "Waiting for portfolio
  data." — not an error.
- `_project_portfolio`: non-dict row → None; `total_services` not int
  → None (no fabricated counts).
- `_int_or_zero`: missing per-status count fields default to 0
  (partial-payload tolerance for older schema).
- `_to_breach_event`: `_safe_dict()` guards all nested dicts
  (subject, judgment, metadata, custom) — malformed payload never
  raises AttributeError.
- Breach `severity` only set when value is a str — non-string values
  (int, None) silently drop.
- Breaches sorted newest-first by `(created_at, id)` — deterministic
  tie-breaking.
- `SituationBoardError(BriefError)` — single widget-level catch
  covers all SRE surfaces.
- `markup=False` end-to-end on `#body` and `#error`: breach summaries
  embed LLM agent verdict text; stray Rich markup must not reformat
  the dashboard.
- `call_later(_refresh)` on mount for immediate first render —
  operator doesn't wait 5s for the dashboard to populate.
- Navigation: CaseBenchScreen 's' → push SituationBoardScreen; escape
  → pop back to bench.

### `track_record` — what became of respond's proposals (opensrm-c7ix)

Totals, counts by action, and the proposals respond was confident in that
an operator rejected, over the last 24 hours, 7 days or all time.

- A proposal is a remediation verdict of respond's with a
  `proposed_action`; respond's escalations have none and are not counted.
- Its decision is read as core returns it: `derived.reversed` is rejected,
  also after an approval; an approval child is approved; a pending outcome
  is waiting. Any other outcome is "settled otherwise", named only when
  there is one.
- Core has no filter for an approval's parent and no cursor. Remediations
  and approvals are listed separately, newest first, paged by
  `created_before` (inclusive, so pages overlap and rows are kept by id),
  and joined on `parent_ids`. A refresh reads at most `MAX_PAGES` of
  `PAGE` each. Past that it counts only the proposals made after the point
  it reached in both lists, and says so (`counted_since`): a proposal
  whose approval may be unread is never shown as waiting. An approval may
  be dated `CLOCK_SKEW` before its proposal, respond and the Bench having
  a clock each.
- `find_case_id` reads the case by the id respond gives it,
  `case-<incident id>`, the incident being the proposal's `subject.ref`.
  The proposal's ancestors would not do: two cases can share a breach.
- Simulated and human decisions share one track record for now (Rob,
  2026-12-16). The screen says how many a simulator made and that a
  simulator's approval rate says nothing more about the proposals.
  `ProposalRecord.simulated` and counts over any list of rows leave room
  to split them.

## Runtime dependencies

- `nthlayer-common` (editable local) — shared utilities.
- `textual>=6.0` — Textual TUI framework (6.0 is the first with
  `Static.content`; CI tests the floor).
- `httpx>=0.27` — HTTP client for core API.

Dev: `pytest>=8.2`, `pytest-asyncio>=0.23`, `ruff>=0.8`.

`pyproject.toml` is authoritative.
