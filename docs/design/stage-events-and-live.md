# Stage events and the live view (stage plan slices 1 and 6)

Status: **built (2026-11-07).** Differences from this design: no lag speed-up (steps carry real
offsets, so the live stage never falls behind); `--step-delay-ms` is on `eval` only; text was added
afterwards, see `stage-text-channel.md`. Written 2026-11-07 for the user's go-ahead. Slice 1 (one
`StageEvent` format) and slice 6 (live view on localhost) are designed together because live is the
reason the event format exists.

Read first: CLAUDE.md "The stage (UI slice 1)", "Stage plan", and the code this touches:
`tracing/tracer.py`, `tracing/sinks.py`, `web/stage.py`, `web/access.py`, `web/app.py`,
`static/stage/stage-core.js`, `static/stage/stage.js`, `agent/loop.py`.

## 1. What the code does today (facts that shape the design)

- **A span is written when it ends** (`Span.__exit__` -> `Tracer._emit` -> `JsonlSink.write`). A
  parent line lands after its children. So the trace file alone cannot say "the desk just started
  asking finance"; it only learns that once finance has finished. Tailing the file cannot be
  live. This single fact rules out the cheapest channel (section 5).
- `Tracer` has one `Sink` with `write(event)`; failures are logged and swallowed (`_emit`).
  `Span.__enter__` has no hook. `Tracer.event()` makes instant events (`policy_decision`).
- `build_scene` (web/stage.py) walks the span tree depth-first, sorted by start time, and lays
  steps on **one global compressed clock** (fixed lengths per step kind). Parallel `ask_*` calls
  therefore play one after another. It is pure and well tested (`tests/test_stage.py`, 20 tests,
  including the planted-text test).
- Replay is stateless: `/api/stage/<id>` returns the whole scene; `stage-core.js` is
  `stateAt(scene, map, now)`, pure, Node-tested.
- The gate (`web/access.py`) checks loopback + Host on every request and refuses untagged routes.
  `@access.page(policy="stage")` opts one page into `script-src 'self'`, `img-src 'self'`,
  `connect-src 'self'`. `fetch` to our own origin is already allowed; **no CSP change is needed
  for polling or for SSE**.
- `web.serve` calls `run_simple(host, port, app, use_reloader=False)`. Werkzeug's `run_simple`
  has `threaded=False` by default (checked in this environment). One request at a time.
- The agent loop's `turns` counter counts **model calls**. So "turn" in the plan's
  `turn_start/turn_end` most naturally means one model call.
- `.gitignore` already ignores `traces/` (any depth) and `*.trace.jsonl`; `private/` is ignored.
  A live folder inside the trace folder is covered when that folder is called `traces`; I
  recommend also adding an explicit `live/` line (a one-line change, listed in the build steps).

## 2. The StageEvent type

### Decision 2.1: one small event type, with **no free-text field at all**

An event is the unit that is (a) produced live by the tracer, (b) produced for replay from stored
spans, (c) written to disk for another process to read, (d) reduced into scene steps. Because it is
also what crosses the process boundary, the allow-list is enforced **in the type**, not in each
consumer.

```
StageEvent (frozen pydantic model, extra="forbid", schema version v=1)
  v        1
  i        int >= 0        order within one run (assigned by the writer; replay: list position)
  trace    id              "t_" + 12 hex  (pattern ^[A-Za-z0-9_-]{1,40}$ so test fixtures fit)
  span     id              the span this event is about
  parent   id | None       parent span, for nesting (not shown, used by the reducer)
  ts       ISO-8601 UTC, ms          start time for *_start, end time for *_end
  kind     Literal[run_start, run_end, turn_start, turn_end, tool_start, tool_end,
                   delegate_start, delegate_end, needs_you]
  agent    name            identifier (see 3.1)
  name     name | None     tool name            (tool_*, needs_you/proposal)
  target   name | None     specialist name      (delegate_*)
  rule     name | None     policy rule name     (needs_you/denied)
  reason   Literal[proposal, denied] | None      (needs_you only)
  outcome  Literal[ok, error, denied, timeout] | None     (*_end, run_end)
  cost_usd str | None      "0.0123" 4 decimals   (turn_end only; from the price table)
```

There is no `text`, `error`, `args`, `meta` or `question` field. Phrases ("New request",
"Asking finance") are made by the **step builder** from fixed templates, as today.

### Decision 2.2: the kinds, and two deviations from the plan (need your OK)

| StageEvent | Trace source | Notes |
|---|---|---|
| `run_start` / `run_end` | `request` span | **Added to the plan.** Needed for "New request", for knowing a run has finished (live), and because a delegated agent's own request nests under the desk's `ask_*` call. |
| `turn_start` / `turn_end` | `model_call` span | **Plan deviation:** the plan listed `turn_*` without saying what a turn is. Here it is one model call (matches `turns` in `agent/loop.py`). `turn_end` carries `cost_usd`, so coins stay "numbers from tools". |
| `tool_start` / `tool_end` | `tool_call` span, name not `ask_*` | |
| `delegate_start` / `delegate_end` | `tool_call` span, name `ask_<x>` | `target` = `<x>`. |
| `needs_you` | `policy_decision` named `deny` -> `reason=denied, rule=<rule>`; a `propose_*` tool_end with outcome ok -> `reason=proposal, name=<tool>` | Emitted right after the matching `tool_end`. The "paper to the outbox" step now comes from this event, once. |

A `policy_decision` named `allow` produces no event, as today (it shows nothing).

Recommendation: accept both deviations. They cost nothing and fix real gaps (a finished-run signal;
a defined meaning of "turn").

### Decision 2.3: where the code lives

- `src/opsdesk/tracing/stage_events.py` (new, **pure, no Flask**): `StageEvent`, the sanitizers,
  `events_from_trace(trace_events)` (replay path) and `StageEmitter` (live path, section 4).
- `src/opsdesk/web/stage.py` keeps `build_scene` and gains the reducer `steps_from_events`.
  `build_scene(events, prefix)` keeps its signature and its output shape, so the page, the picker
  and the 20 existing tests are the regression net for the refactor.

### Decision 2.4: how replay and live share one path

```
 replay:  TraceEvent[] --events_from_trace--> StageEvent[] --\
                                                              steps_from_events --> steps --> core
 live:    Span start/end --StageEmitter--> live file --read--/   (same function, different `mode`)
```

Both feed `steps_from_events(events, mode)`. `mode` is only the **scheduling** rule:

- `compressed` (replay): one global clock, fixed step lengths, exactly today's timing.
- `realtime` (live): a step starts at `max(its event's real offset in seconds, when its actor is
  free)`. Each actor has its own lane (an actor does one thing at a time; different actors may
  overlap, which `stateAt` already supports because it applies each step by its own `t`).

Step *content* is identical in both modes; only `t`/`dur` differ.

**Event order in replay vs live.** Replay emits events in the tree order it uses today (depth first,
siblings by start time), so parallel `ask_*` calls stay sequential there. Live emits events in the
real order they happen, so they interleave. To make both look sane the reducer has one rule:
**the desk walks to a specialist only if no other delegation is open; otherwise it just says
"Asking X" and stays home.** Specialists already work in their own rooms. Consequence: a replayed
parallel delegation no longer shows the desk walking to the second specialist. Existing sequential
tests are unaffected; one test is added for the parallel case. Open question Q3.

**Open steps.** In live mode `turn_start` / `tool_start` produce a step that is *open*
(`dur: null`) until the matching `*_end` arrives; the figure keeps thinking or working for exactly
as long as the model or tool really takes. On close, `dur` becomes `max(fixed length, real
length)`. In compressed mode no step is ever open. The scene is **append-only except that an open
step may close**; a property test checks that `steps_from_events(events[:k])` is a prefix of
`steps_from_events(events)` apart from open->closed.

## 3. The allow-list rule, enforced per event type

### 3.1 In the type, one sanitizer per field kind

Every field has exactly one of: a `Literal` (kind, outcome, reason, v), a constrained pattern
(ids), the identifier pattern from today's `_NAME` (`^[a-z][a-z0-9_-]{0,31}$`) for
agent/name/target/rule, an int, an ISO timestamp, or a 4-decimal number string. A raw value that
fails is **replaced by a fixed word** (`unknown`, `unknown_tool`, `unknown_rule`), never passed
through, never truncated into something that still carries text. Same behaviour the scene builder
has today, moved to the one place events are made. The emitter and `events_from_trace` call the
same constructor `StageEvent.make(kind, **raw)`; nothing else builds one.

Per kind, what can ever appear (everything else is absent by construction):

| kind | agent | name | target | rule | reason | outcome | cost |
|---|---|---|---|---|---|---|---|
| run_start | id-name | - | - | - | - | - | - |
| run_end | id-name | - | - | - | - | enum | - |
| turn_start | id-name | - | - | - | - | - | - |
| turn_end | id-name | - | - | - | - | enum | number |
| tool_start | id-name | id-name | - | - | - | - | - |
| tool_end | id-name | id-name | - | - | - | enum | - |
| delegate_start | id-name | - | id-name | - | - | - | - |
| delegate_end | id-name | - | id-name | - | - | enum | - |
| needs_you | id-name | tool (proposal) | - | rule (denied) | enum | - | - |

### 3.2 Read side re-validates

The live file is read back from disk by another process. The reader parses every line through the
same model and **drops lines that fail** (torn write, tampering, a future version). So even a
hand-edited file cannot put a sentence on the page. The browser draws all text with
`canvas.fillText`, never HTML, so there is no markup injection path either.

### 3.3 Tests first (the guards)

1. **Schema lint**: a test introspects `StageEvent`'s fields and fails if any `str` field lacks a
   pattern or `Literal`. Adding a bare `text: str` later breaks the suite, which is the point.
2. **Planted text per kind**, parametrised over `get_args(StageEvent.kind)`: for each kind, a
   hostile fixture puts `SECRET` (the same constant `test_alerts` uses) into every recorded field
   the source span has: request name, `error`, `args`, `meta`, tool name, agent name, rule name,
   client name inside args. The test runs it through **both** producers (replay `events_from_trace`
   and the live `StageEmitter` driven by a real `Tracer` and real spans) and asserts `SECRET` is
   absent from: the events, the live file bytes, the steps, and both HTTP JSON responses.
3. **Coverage test**: `set(kinds in the hostile fixtures) == set(all kinds)`. A new kind without a
   hostile fixture fails the suite, so the extension cannot be forgotten.
4. **Names not identifiers are replaced** (existing test, kept, now for events too).
5. **Every string in a step or event is short and plain** (existing `<= 40`, no newline), extended
   to events.
6. **End to end with the scripted fooled model** (the Phase 5 fixtures in `tests/conftest.py`): run
   an injection case with a live emitter attached; the live file must contain no planted text and
   the data folder stays byte-identical.

## 4. Live emission

### Decision 4.1: observers on the `Tracer`, not a second sink and not a change to events

Add to `Tracer`: `observers: list[SpanObserver]` (default empty) with two optional callbacks.

- `on_start(span)` called at the end of `Span.__enter__` (only reads `kind`, `agent`, `name`,
  `trace_id`, `span_id`, `parent_span_id`, `ts`).
- `on_end(trace_event)` called from `_emit` after `sink.write`, so the trace file is written first
  and an observer problem can never lose a trace line.

Each call is wrapped like `_emit` is today (`try/except Exception`, log, continue). `Tracer.event()`
(instant events) only triggers `on_end`.

**Why not another `Sink`:** `Sink.write` only sees finished spans, so it cannot signal a start.
**Why not write start markers into the trace file:** that changes what existing trace files
contain, which you ruled out, and would break `read_events`, alerts and the dashboard.

`StageEmitter` is the observer: it converts through `StageEvent.make`, assigns `i` from a per-trace
counter (one lock covers the counter and the append, so `i` order equals file order even with
parallel tool threads), and appends one line to the live file.

### Decision 4.2: a separate live file per run, containing only StageEvents

`<trace.dir>/live/<trace_id>.stage.jsonl`, one StageEvent per line.

- `read_events` globs `*.trace.jsonl` in the trace dir only (not recursive), so `trace list`,
  alerts, the dashboard and `chat`'s trace reading are unaffected.
- One writer per file (the process running that trace), so no cross-process write races. The server
  and CLI never write the same file.
- Same open-append-close pattern as `JsonlSink`. On Windows that allows the server to read while
  the CLI appends. The reader ignores a last line without a newline (a half-written line).
- The file holds only allow-listed words, so it is safe to leave on disk even for real-data runs.
  It still lives next to the traces and is gitignored with them.

### Decision 4.3: cannot slow or break a run

- No watcher check, no thread, no queue: one small append per span start and end (about 20 to 60
  per request), tens of microseconds each. The cost of "nobody is watching" is a few KB of disk.
- Every failure is swallowed and logged once. After 3 consecutive write failures the emitter
  disables itself for the rest of the process (circuit breaker) and logs a single warning. A
  read-only disk or full disk therefore costs three failed appends, not a slow run.
- Tests: a sink that raises does not change the agent's result; an observer that raises does not
  change the trace file; a run with `observers=[]` is byte-identical to today (golden comparison of
  the trace file with and without the emitter, timestamps and ids normalised); parallel tool
  threads produce a gapless `i` sequence.
- Retention: when the emitter is created it deletes live files older than 24 h, keeping at most
  the newest 50. Deletion errors (Windows: file open in the server) are ignored.

### Decision 4.4: wiring and config

Wired once in `app.build_agent` (it already builds the `Tracer`), so `ask`, `chat` and `eval` all
emit. New config key `trace.live: true|false`. Recommendation: **default on**, because the file
contains only allow-listed words (Q1). `evals` get it too, which later gives slice 5
(eval-as-game) a live source for free.

## 5. The channel to the browser

The goal: watch a run started in **another process** (a CLI `ask` or `chat` in a different
terminal) from a server process that only reads.

| Option | Verdict |
|---|---|
| **Poll a JSON endpoint** (`GET`, every 0.5 s) | **Recommended.** |
| SSE (`EventSource`) | Later, if ever. |
| Tail the trace JSONL | Rejected. |

**Polling.** Plain short GETs: works with Werkzeug as configured today, survives server and tab
restarts with no state, trivially testable with the Flask test client, and 0.5 s is imperceptible
on a cartoon whose steps last 1 s. State lives in the file, so the server is stateless: each poll
re-reads one small file (tens of lines), runs the reducer, and returns the slice after the
client's cursor. Cost is negligible. The client polls every 0.5 s while a run is open, every 2 s
while waiting for a run, and not at all while the tab is hidden.

**SSE.** Lower latency, which does not matter here. Costs: every open stream holds a thread, so it
needs `threaded=True`; a closed tab is only noticed on the next write; the browser caps
connections per origin; and the test client handles streaming awkwardly. The gate and CSP
(`connect-src 'self'`) would work unchanged. Revisit only if a use appears where 0.5 s is too slow.

**Tailing the trace file.** Cannot work live (section 1: parents are written after children, no
start information), and would mean the server process interprets raw records (errors, args) that
the allow-list is supposed to keep away from the page. Rejected.

**Windows and Werkzeug.** `run_simple` is single-threaded as shipped. Polling needs no change, but
a single-threaded dev server plus a browser that opens speculative extra connections can stall;
this is a known pattern, not something I reproduced here. Recommendation: step 0 below switches
`web.serve` to `threaded=True` (every handler is read-only, so there is no shared-state risk) and
verifies it in a browser. If the user prefers not to touch it, polling still works.

### 5.1 Routes (all GET, all `@access.page()` through the existing gate)

| Route | Policy | Returns |
|---|---|---|
| `GET /stage/live` | `stage` | The stage page in live mode (same template, `data-live-url` instead of `data-scene-url`; no inline script). Picks the newest open run, or waits for one. |
| `GET /api/stage/live` | strict | `{"runs":[{"trace":"t_...","state":"running\|finished\|stale","events":N,"age_s":S}]}`, newest first, at most 5. No request name, ever. |
| `GET /api/stage/live/<trace>?after=<step index>` | strict | `{"trace","state","elapsed_s","next","steps":[...]}`: every step with index >= `after`, including a re-sent open step that has since closed. At most 500 steps per call. |

`/stage/live` cannot collide with a trace page: trace ids start `t_`, and Flask prefers the static
route.

**Path safety.** `<trace>` is never joined into a path. The server lists `live/`, matches the
argument against file names with the same prefix rule as `resolve_trace_id`, and only then opens
the file it listed. Test: `..`, `..%2f`, absolute paths, backslashes, very long and empty values
all return 404 and open nothing.

**State.** `running`: last event is not the root `run_end` and the file changed within the
staleness window; `finished`: the root `run_end` is there; `stale`: no `run_end` and no change for
10 minutes (a crashed or Ctrl+C'd run). The window is a constant, Q8.

**Read-only dashboard stays read-only.** The server only reads `live/`; it never creates it
(`opsdesk serve` does not need it to exist), never writes, never deletes. The CLI side is the only
writer. No new POST routes. Every other page keeps the strict CSP (the existing test that checks
that is extended to the new routes).

## 6. How the pure core consumes a growing scene

`stage-core.js` stays pure and stateless. Two small additions, both Node-tested:

1. **Open steps.** A step with `dur: null` is "not done": `stateAt` keeps its bubble/pose for any
   `now >= s.t`. `duration(scene)` ignores open steps' missing end (the head of the scene is
   `max(t + dur)` over closed steps and `t` of open ones). A `walk` is never open.
2. **`StageCore.merge(scene, incoming)`**: pure; `incoming` steps carry their index `n`; steps with
   `n` beyond the end are appended, steps with an existing `n` replace the old one (this is how an
   open step closes). Returns a new scene object; no mutation.

`stateAt(scene, map, now)` is unchanged otherwise, which is the whole benefit of putting scheduling
in Python: the core never learns about arrival times.

**Time in live mode.** The server returns `elapsed_s` (seconds from the run's first event to "now
on the server"); the client keeps `liveNow = elapsed_s + (local time since that response)`. No
client-clock trust, no skew between the two processes' clocks. Because steps carry real offsets,
**joining mid-run needs no catch-up logic**: the first poll (`after=0`) returns everything so far
and `stateAt(scene, map, liveNow)` already shows where everyone stands, with the outbox count and
coins correct. Rewinding is just seeking.

- **Following.** While "following", `now = liveNow` and the seek slider's right end is the head.
  Dragging the slider (or Pause) stops following and shows a "Go live" button; pressing it snaps
  back. When the run is `finished`, following ends and the page offers "Replay compressed"
  (a link to `/stage/<id>`).
- **Speed.** At 1x, live is real time. The speed control only affects scrubbed playback of the
  backlog. Lag handling: when a burst of quick events queues steps behind their lanes, the player
  runs at up to 4x while it is more than 3 s behind the head and returns to 1x when it catches up.
  It never skips a step (a guard block is the point of the exercise).
- **Reduced motion** (already honoured at start) keeps live paused-by-default with "Go live".

## 7. What must not break (and the test that says so)

| Constraint | Guard |
|---|---|
| Trace files unchanged | Golden test: same scripted run with and without observers gives the same trace file (ids/times normalised). `read_events` ignores the `live/` folder. |
| Run never slowed or broken | Raising observer/sink tests; circuit breaker test; `observers=[]` default means zero code on the hot path beyond one empty-list check. |
| No data beyond the allow-list in events, live file, steps, API | Section 3.3 tests 1 to 6, run against both producers and both HTTP routes. |
| Read-only dashboard | The new routes are GET only; a test asserts every route in `create_app` is GET (also covers future ones); server code has no write calls to the live folder (a test runs the server against a read-only temp folder). |
| Gate | The new routes are tagged; a test hits each with a non-local Host and a non-local address and expects 403, and checks an untagged route is still refused. |
| Strict CSP elsewhere | Existing "every other page keeps the strict one" test extended with `/api/stage/live*`; `/stage/live` must carry exactly the `stage` policy and no inline script (reuse the regexes in `test_stage_web.py`). |
| Alerts | Untouched. Alert text still comes only from kind, agent, numbers and rule names. |
| Real-data privacy | Events contain no record text by type. Evals still refuse `private/`. Live files go in the gitignored trace folder. |

## 8. Build steps (small, each useful alone, tests first)

0. **Optional: `serve` threaded.** `web.serve(..., threaded=True)`, a test that two overlapping
   requests complete, and a browser check. Independent of everything else. (Recommended, small.)
1. **`StageEvent` + `events_from_trace` + guards.** Schema-lint test, hostile-per-kind fixtures,
   kind-coverage test, mapping table tests. New module only; no behaviour change anywhere.
2. **Reducer + rewire `build_scene`** to `events_from_trace -> steps_from_events(compressed)`. All
   20 existing stage tests and the web tests pass unchanged; add the parallel-delegation test, the
   prefix-stability property test, `needs_you` -> paper tests. Replay in the browser looks the same.
   Useful on its own: slices 2 and 3 (inspector, recap) can read the same events.
3. **Live emission.** `Tracer` observers, `StageEmitter`, `trace.live` config, retention, golden
   and failure tests, the planted-text test through real spans and the scripted fooled model.
   Useful on its own: a plain file you can read and a base for slice 5. Adds `live/` to
   `.gitignore`.
4. **Realtime scheduling + open steps + the two JSON endpoints.** Gate, path-safety, state
   (`running/finished/stale`) and planted-text tests with the Flask test client; curl-able.
5. **Core + page.** `merge`, open steps in `stateAt` (Node tests), `/stage/live` page, polling
   loop, Live badge, "Go live", lag speed-up. Manual check in a browser: run a scripted `eval` case
   in a second terminal (free, no model call) and watch it.
6. **Polish.** Auto-follow the newest run, stale-run message, "Replay compressed" link, a small
   `--delay`-style option for demos if wanted (Q6), CLAUDE.md update (the user's session; I do not
   touch it now).

Steps 1 and 2 touch no runtime behaviour except the parallel-walk rule; 3 is the only step that
changes the agent process, and it is guarded by the golden and failure tests.

## 9. Open questions for you

Each has my recommendation; answer only where you disagree.

1. **Live files on by default?** Recommend yes (`trace.live: true`), including `private/` configs,
   since the files hold only identifiers and numbers. Alternative: off unless the config sets it.
2. **OK to add `run_start/run_end` and define `turn_*` as a model call?** Recommend yes.
3. **Parallel delegations:** the desk stays home and only speaks when two are in flight (replay of
   old parallel traces changes slightly). Recommend yes.
4. **`needs_you` and proposal ids.** The tracer never sees the proposal id (it is in the tool
   result). Recommend not carrying it; the stage links to `/proposals` (metadata page). Alternative
   needs the propose tools to report the id to the tracer, a bigger change.
5. **Step 0 (`threaded=True`)** now, or leave `serve` as is until it actually stalls? Recommend now.
6. **A demo delay for scripted evals** (so a free run is slow enough to watch)? Scripted models
   answer instantly, so a live watch of an eval flashes by. Recommend a `--step-delay-ms` on
   `eval`/`ask` used only to sleep between model calls in scripted mode. Not needed for real runs.
7. **Overview badge** ("a run is in progress") on the dashboard home? Not in this design; say if
   you want it as a later slice.
8. **Staleness window** for a run with no `run_end`: 10 minutes is a guess (a slow model call plus
   retries can be several minutes). Fine, or pick another value?
9. **After a live run ends**, keep the real-time scene, or jump to the compressed replay? Recommend
   keep real-time and offer the compressed link.

## 10. Not in this design

The inspector and follow-an-agent panel (slice 2), the recap card (slice 3), the top-down map
(slice 4), asking from the UI, login and phone access. This design only makes sure they can read the
same events later.
