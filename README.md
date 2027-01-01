# nthlayer-bench

**Tier 3 of the [NthLayer](https://github.com/rsionnach/nthlayer) ecosystem.** Operator TUI for case management, situation awareness, and incident response. [Textual](https://textual.textualize.io/)-based terminal interface that communicates with [`nthlayer-core`](https://github.com/rsionnach/nthlayer-core) (Tier 1) exclusively via HTTP API — never touches the SQLite store directly.

```bash
pip install nthlayer-bench
nthlayer-bench --core-url http://localhost:8000
```

## What it is

The operator's window into the NthLayer runtime. SREs use it to triage cases, follow situation snapshots, and capture reasoning during incidents. Bench is read-mostly against core — every write goes through the core HTTP API and is subject to the same RBAC + change-freeze rules as worker writes.

- **Stateless** beyond local UI state and the notes core has not taken. All other durable state lives in core.
- **Read-mostly.** Lists are polled with staleness thresholds (case list 10 s, situation board 120 s, heartbeats 60 s).
- **Apache 2.0** licensed.

## CLI

```bash
nthlayer-bench --core-url http://localhost:8000   # launch TUI
nthlayer-bench --operator alice                    # sign your notes, rejects and approvals (core stores a hash)
nthlayer-bench --operator alice --plaintext-operator  # ...or the name itself
NTHLAYER_CORE_TOKEN=... nthlayer-bench             # when core uses tokens: it records the token's owner
nthlayer-bench --keep-notes 14                     # keep unsent notes for 14 days, not 7
nthlayer-bench -V                                  # print version
```

Approving (`a`) and rejecting (`x`) a proposal need to know who you are: a token core accepts, or, on a core without tokens, `--operator` or `NTHLAYER_OPERATOR`. Notes do not.

## What's in v1.5

The first cut establishes the connection model and the shell:

- `BenchApp` — Textual app; Header / Footer / main container.
- Connection state in the header of every screen — `ConnectionStatus`
  polls `GET /health` every 5 s, backing off to 60 s while core is down.
  - **CHECKING** — no answer yet; the first check runs as soon as Bench starts.
  - **CONNECTED** — core returned 200.
  - **DEGRADED** — core returned a non-200 (still reachable, but unhealthy).
  - **DISCONNECTED** — `httpx.RequestError` / `OSError` (network-level failure).

Subsequent v1.5 work (Phase 4 of the [v1.5 epic plan](https://github.com/rsionnach/opensrm/blob/main/docs/superpowers/plans/2026-04-21-nthlayer-v1.5-epic-tree.md)) adds:

- **Situation board** — portfolio health counts, recent quality breaches (with each threshold breach's breaching bounds and segments), the newest evaluation of every judgment threshold (not-evaluable ones listed with their reason, never hidden), and the active queue by priority.
- **Track record** (`t` from the case bench) — what became of respond's proposals over the last 24 hours, 7 days or all time (`r` changes the range): approved, rejected and waiting, in total and by action, and the proposals respond was confident in that were rejected (Enter opens the case). Says how many decisions a simulator made.
- **Case bench** — open cases by priority, oldest first.
- **Case detail** — verdict chain walk and reasoning capture, with the runbook, documentation and SLO queries the service's manifest names; `x` to reject respond's remediation proposal and close the case (the proposal is overridden and the case resolved; the Bench executes nothing, and an action already approved is stopped only if respond has not started it), `a` to approve it. An approval is recorded in core for respond to read; respond runs the action only when its operator switch `RESPOND_APPROVED_ACTIONS` is on (default off), and otherwise the proposal keeps waiting and can still be rejected. The case stays open until respond resolves it.
- **Notification escalation** — a toast for each new high or critical quality breach, carrying its summary and, for a threshold breach, its breaching bounds.

The SRE CLI commands previously stranded in `nthlayer-respond` (`brief`, `post-incident`, `suppress`, `shift-report`, `oncall`, `delegate`) will land here in priority order — `brief` and `post-incident` first, since they map directly onto case-detail and retrospective views. Inventory: [respond SRE CLI inventory spec](https://github.com/rsionnach/opensrm/blob/main/docs/superpowers/specs/2026-04-26-respond-sre-cli-inventory-for-bench.md).

## How it talks to core

Bench is a pure HTTP consumer of core. No direct SQLite access — that boundary is structural, not just convention. The contract is:

| Direction | Endpoint(s) |
|---|---|
| Read state | `GET /whoami`, `GET /cases`, `GET /verdicts/{id}`, `GET /verdicts/{id}/ancestors`, `GET /assessments`, `GET /heartbeats` |
| Operator write | `POST /leases/{name}` and `DELETE /leases/{name}` (one decision on a case at a time), `POST /verdicts` (operator-note verdicts from reasoning capture), `POST /verdicts/{id}/override` then `PUT /cases/{id}/resolve` (rejecting a remediation proposal), `POST /verdicts` (an `approval` child approving one) |

### Notes written while core is down

A note core cannot take is kept in a file under `$XDG_STATE_HOME/nthlayer-bench/notes` (by default `~/.local/state/nthlayer-bench/notes`) and sent when core answers, by this Bench or by the next one you start with the same core URL and operator. It is stored in plain text, readable only by your account, and removed once core has it. One that could not be sent within 7 days (`--keep-notes`) is deleted when the Bench starts, which says so. Decisions are never queued: an approval or a reject either reaches core or tells you that it did not. If you quit while one is being sent, the Bench waits for core to confirm it, and stays open if core does not. When that takes more than a second it says so, and quitting again leaves at once: the decision may then be lost.

A note that core refuses (your token may only read, or core does not know it), or that you wrote before the Bench had read the case, is given back to you instead: it stays in the input, and is there again when you next open the case, also after a restart. It is never sent unless you press Enter. Text you never submitted is not kept when you leave the case. Empty the input to discard a note; Enter in an empty input brings back the next one, if there are more. These are kept the same way, in `nthlayer-bench/drafts`, and for as long. When the Bench starts, it names the cases that have one.

## Why a separate Tier 3 process

Operator UX has different cadence and risk than worker computation. Pulling bench into its own process means:

1. **Deploy independently.** A bench rebuild doesn't affect the runtime; a worker rebuild doesn't drop the operator's session.
2. **Run multiple instances.** Several SREs can attach simultaneously; each instance is a stateless client.
3. **Future-proof for SaaS delivery.** v2 introduces `textual-serve` so bench can be served over the network without changing the underlying app.

## NthLayer ecosystem

| Repo | Tier | Role |
|---|---|---|
| [`opensrm`](https://github.com/rsionnach/opensrm) | — | The OpenSRM specification |
| [`nthlayer-common`](https://github.com/rsionnach/nthlayer-common) | — | Shared library |
| [`nthlayer-generate`](https://github.com/rsionnach/nthlayer-generate) | — | Build-time compiler |
| [`nthlayer-core`](https://github.com/rsionnach/nthlayer-core) | **1** | HTTP API + state |
| [`nthlayer-workers`](https://github.com/rsionnach/nthlayer-workers) | **2** | Five worker modules |
| [`nthlayer-bench`](https://github.com/rsionnach/nthlayer-bench) | **3** | This repo — operator TUI |
| [`nthlayer`](https://github.com/rsionnach/nthlayer) | — | Project front door + meta-package |

## Licence

Apache 2.0
