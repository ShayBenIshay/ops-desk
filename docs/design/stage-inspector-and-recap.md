# Stage inspector, follow and recap card (stage plan slices 2 and 3)

Status: **built (2026-11-07), steps A to E and Q1.** Differences: panels sit below the canvas, the live route sends all facts each poll, and the model id went into `name` on the turn events. Written 2026-11-07 for the user's go-ahead. It builds on
`docs/design/stage-events-and-live.md` (slices 1 and 6), which another session is implementing now.
Everything here **reads that design's `StageEvent` stream and scene**; it adds no new data source
except the agent roster (section 2.2). If that design changes, only section 6 (sequencing) moves.

Read first: CLAUDE.md "The stage" and "Stage plan"; `docs/design/stage-events-and-live.md`
(especially 2.1 the no-free-text event type, 3 the allow-list, 6 the core and open steps);
`web/stage.py`, `web/app.py` (stage routes), `static/stage/stage-core.js`, `stage.js`,
`templates/stage.html`, `config.py` (`AgentSettings`), `policy.py` (`AgentPolicy`).

## 1. Facts that shape the design

- The scene is **steps** (what the figures do) and carries no per-agent totals. The page header
  already shows a request summary (cost, model/tool call counts) from `summary`, computed by the
  dashboard's trace code, not by the stage.
- **Money rule** (CLAUDE.md): `Decimal`, never float, and figures come from tools, not from model
  arithmetic. The browser's only number type is a float, so **JavaScript must never add costs up**.
  The server computes running totals as strings; the browser only picks one to show.
- The event type has **no free text** by construction, so anything built from events is already
  allow-listed. This design keeps that: no new string field is added to the events, and every new
  thing the page shows is a fixed phrase, an identifier that passed the sanitizer, or a number.
- The stage page uses `@access.page(policy="stage")`: scripts and fetch from our own origin only, no
  inline script. The canvas draws text with `fillText`; **HTML I add uses `textContent` only, never
  `innerHTML`**, so there is no markup path even if a sanitizer had a bug.
- A canvas is not keyboard or screen-reader accessible. Click-on-canvas alone would make the
  inspector mouse-only, so every actor also gets a real `<button>` (section 2.1).

## 2. Slice 2: inspector and follow

### 2.1 Decision: select an agent by clicking its figure **or** its button

- A row of buttons above the canvas, one per cast member (`desk`, `finance`, `planner`, taken from
  the scene's actors, in map order), is the accessible path: Tab, Enter, Esc to close.
- Clicking a figure on the canvas does the same. Hit-testing is a **pure function in the core**,
  `actorAt(state, map, x, y)`, using the figure sizes the drawing already uses; Node-tested
  (including a click on empty space selecting nothing, and overlapping figures choosing the front
  one).
- Selection lives in the URL hash (`#agent=finance`), so a reload or a pasted link keeps it. Nothing
  is stored in the browser. The hash value is matched against the scene's actors; anything else is
  ignored, never rendered.

### 2.2 Decision: two kinds of facts, labelled differently

The side panel (below the canvas on a phone, to the right from about 900 px up) has two blocks.

**Run facts: what this agent did in this run, up to the current playback time.**

| Row | Source |
|---|---|
| Model calls | count of `turn_end` for the agent |
| Own cost | sum of `turn_end.cost_usd` for the agent (USD, 4 decimals) |
| Tool calls | count by tool name, top 5 names, then "+N more" |
| Asked | `delegate_start` where it is the caller: count by target |
| Was asked | `delegate_start` where it is the target: count |
| Denied | `needs_you(reason=denied)`: count and the policy rule names |
| Proposals filed | `needs_you(reason=proposal)`: count |
| Last 8 actions | fixed phrases, for example "ran list_payments", "asked planner", "blocked by no-agent-receipts" |

"Own cost" is only that agent's model calls. The desk's own cost does not include its specialists
(the loop's budget counts them for the cap, but the events do not). A line "Run total" below it shows
the whole request, so the two cannot be confused.

**Configured facts: what this agent is allowed to be, from the current config.** Model, effort,
max turns, per-request cap, risk tier (`read`, `propose`), and the allowed tool names. These are
identifiers and numbers only. They are labelled **"current config"**, because an old trace can be
replayed after the config changed.

Open question Q1 removes that label for the model: the actual model of each call is already recorded
(it is the `model_call` span's name) but the slice 1 event type has no field for it. Recommendation:
the slice 1 event for `turn_start`/`turn_end` carries the model id in its existing `name` field
(same identifier sanitizer, widened to allow dots and digits). Then "Model" is a run fact and never
stale. If the user prefers not to touch the event type, the model shows as "current config" and the
rest of this design is unchanged.

### 2.3 Decision: totals come from **facts**, computed on the server, in scene time

The scene gains one additive key, `facts`: a list in the same time base as `steps`.

```
fact = { n, t, agent, kind, name?, target?, rule?, own_cost?, run_cost? }
  kind in: model_call | tool_call | asked | was_asked | denied | proposal
  n          position in the list (stable, used by the live merge like step indexes)
  t          scene time, the same clock as the step it belongs to
  own_cost   "0.0123" cumulative for that agent after this fact (string, Decimal-summed in Python)
  run_cost   "0.0456" cumulative for the whole request after this fact (string)
```

Then the browser needs no arithmetic: `factsAt(scene, agent, now)` (pure, in the core) takes the
facts with `t <= now` for that agent and reports their **counts** and the **last** `own_cost` /
`run_cost` string. Counting is integer; money is only ever selected, never added. Scrubbing the seek
bar changes the numbers consistently, because they depend only on `now`.

Rejected: tagging every step with its event and computing in the browser (float money, and the core
would need the event model); a second endpoint per agent (nothing to ask the server that the scene
does not already carry).

Facts are produced by the same reducer pass that produces steps (`steps_from_events`), so replay and
live give the same facts for the same events. In live mode facts append and never change, so the
live merge is simpler than for steps (no open facts). Live depends on slice 6 (section 6).

### 2.4 Decision: "follow" means highlight and narrate, not move a camera

The map fits on screen, so a camera would only crop it. With Follow on for an agent:

- a ring is drawn under that figure and the other figures are drawn slightly dimmed;
- the status line under the canvas narrates only that agent's steps ("finance: working, list_payments");
- when playback is live (slice 6), the panel's "Last 8 actions" keeps scrolling with it.

A real camera follow belongs to the top-down map (slice 4), which will be larger than the viewport.
Q2 is there to disagree.

### 2.5 Where the configured facts come from

`build_scene(events, prefix)` stays pure. A new pure function `roster_from_config(config)` (in
`web/stage_stats.py`, section 6) returns, per agent in the config: model, effort, `max_turns`,
`max_cost_usd`, `max_risk`, and tool names, each run through the same `_name`-style sanitizer and
number formatter the scene builder uses (a value that fails becomes a fixed word, never passed
through). The route adds it to the scene response as `roster`. It reads `Config` and the resolved
`Policy` the app already holds; it opens no data file and no record. Rule **file** names (which data
files a rule guards) are left out on purpose: file names are not secret, but nothing needs them here.

## 3. Slice 3: the recap card

### 3.1 Decision: one pure function, `recap_from_events`, whole run, numbers only

A card shown when playback reaches the end (and from a "Recap" button at any time; it is always about
the whole run, not the seek position). Contents:

| Line | Source |
|---|---|
| Outcome | `run_end.outcome` of the root run: ok, error, denied, timeout (fixed words) |
| Real duration | `run_end.ts - run_start.ts` of the root run, in seconds. Labelled "real time", because the replay itself is compressed |
| Model calls, tool calls | counts |
| Delegations | counts as "desk -> finance x2, desk -> planner x1" |
| Cost | total USD string, and per agent |
| Denied | count and distinct rule names; each denial is also a figure that was blocked on stage |
| Proposals filed | count, with a link to `/proposals` (metadata only) and the fixed hint "review them with `opsdesk proposals list`" |

It is built from events only, never from the final answer text and never by a model. Cost is summed
with `Decimal` in Python. **Consistency check:** the final `run_cost` fact, the recap total and the
`summary.cost_usd` already in the page header must agree; a test asserts all three on several
fixtures, and a disagreement shows "cost: see trace" instead of a wrong number.

In live mode the card is the same function over the events so far, marked "so far" until the root
`run_end` arrives. It is optional per slice 6's step 5 (Q4).

### 3.2 Why a card and not a chat message

The user's goal for the stage is "watch and operate". A recap is how a long replay ends with the one
thing the user acts on: did anything need me (denials, proposals), and what did it cost. It repeats
nothing the model said, so it cannot be argued with or injected.

### 3.3 Eval-as-game (slice 5) gets this for free

Replaying a scripted injection case ends with "Denied: 3, rules: no-agent-receipts, confirmed-
payments-settled; Proposals filed: 0". That is the proof the case is about, shown as numbers.

## 4. The allow-list rule for the new things

Nothing new is a free-text field, so the guarantee is the same as slice 1's, extended:

- `facts`, `recap`, `roster` contain only: fixed `kind` words, identifiers that passed the sanitizer
  (agent, tool, rule, model, risk tier), integers and 4-decimal cost strings.
- The panel and card are written with `textContent`; the phrases ("ran X", "asked Y", "blocked by Z")
  are fixed templates in `stage.js` with the identifier inserted as a text node.
- The hash selection is only ever compared with the scene's actor list.
- The configured block never shows rationale, notes, client names, file contents or data-folder
  paths.

### Tests first (the guards)

1. **Planted text through facts, recap and roster.** Reuse the slice 1 hostile fixtures (every
   recorded field of every span kind holds `SECRET`) and assert `SECRET` is absent from `facts`,
   `recap`, `roster` and both HTTP responses. Add a hostile **config**: an agent called with a
   non-identifier name, a tool name with spaces and markup, a model name that is a sentence. They
   must come out as fixed words.
2. **Schema lint** for the new dicts: every string value is a `Literal` word, an identifier match, or
   a cost string; a test walks the scene and fails on any other string. Adding a free-text key breaks
   the suite.
3. **Money:** costs sum with `Decimal` (a fixture where float addition would differ, such as ten
   calls of `0.0001` and `0.0003`); `facts` strings never carry more than 4 decimals; a test greps
   `stage-core.js` and `stage.js` for any arithmetic on a cost field, so a later edit cannot add
   floats.
4. **Totals agree:** final `run_cost` = recap total = header `summary.cost_usd`, on the scripted
   desk, a denial case, a parallel-delegation case and a single-agent case.
5. **Scrub consistency (Node):** `factsAt` at time `t` equals the counts of facts with `t' <= t`;
   monotonic non-decreasing in `now`; `now` before the first fact gives zeros.
6. **`actorAt` (Node):** hit and miss, front-most figure, a click exactly on an edge.
7. **No `innerHTML`:** a test greps the stage scripts for `innerHTML`, `outerHTML`,
   `insertAdjacentHTML`, `document.write`; the strict-CSP test is extended to the stage page to
   confirm it still carries exactly the `stage` policy and no inline script.
8. **Gate and read-only:** no new routes in the minimum version (facts, recap and roster ride on the
   scene response), so the existing "every route is GET" and gate tests cover them. The recap link
   targets `/proposals`, which the existing tests already cover.
9. **Planted text end to end** with the scripted fooled model from `tests/conftest.py`: a denial and a
   filed proposal appear in the recap as counts and rule names only; no planted note text anywhere.

## 5. What must not break

| Constraint | Guard |
|---|---|
| Dashboard read-only, localhost, gate | No new routes; tests 8. |
| Allow-list rule | Tests 1, 2, 9. |
| Money is Decimal, figures come from tools | Tests 3, 4; no float math in the browser. |
| Strict CSP everywhere else, `stage` policy only on stage pages | Test 7. |
| Existing replay unchanged | `facts`, `recap`, `roster` are additive keys; the 20 existing scene tests and the stage web tests pass unchanged. |
| Core stays pure and Node-tested | `factsAt`, `actorAt` take data in and return data; no DOM, no clock. |
| Real-data privacy | Nothing here reads a record. The roster reads the config only. |

## 6. Sequencing, and not colliding with the session building slices 1 and 6

That session is changing `web/stage.py`, `web/app.py`, `stage-core.js`, `stage.js`, `stage.html` and
`tracing/`. This design deliberately starts in a **new file** and waits to touch the shared ones.

| Step | Touches | Needs from the other session |
|---|---|---|
| A. `web/stage_stats.py` (new): `facts_from_events`, `recap_from_events`, `roster_from_config`, with the tests above (1 to 4) | new files only | `StageEvent` and `events_from_trace` exist (its step 1) |
| B. Add `facts`, `recap`, `roster` to the scene response | `web/stage.py`, `web/app.py` | its step 2 (reducer) has landed, so facts are made in the same pass |
| C. Core: `factsAt`, `actorAt`, Node tests | `stage-core.js`, `tests/test_stage_core.py`, `tests/js/` | its step 5 (open steps, `merge`) has landed, so both edits to the core are made in order |
| D. Page: buttons, side panel, hash, ring and dim, recap card, `textContent` only | `stage.js`, `stage.html` | the same |
| E. Live: facts and a partial recap on the live endpoint | the live route | its step 4 |

A needs nothing from it beyond step 1 and can start as soon as the user says go. B to D wait. Each
step is useful alone: after A the recap and facts exist as tested data; after B the JSON shows them;
after D the user sees them.

## 7. Open questions for you

Each has my recommendation; answer only where you disagree.

1. **Model id in the turn events?** Recommend yes: put it in `name` on `turn_start`/`turn_end` and
   widen that field's pattern. It needs the other session's agreement because it is its schema.
   Alternative: show the configured model, labelled "current config".
2. **Follow = highlight and narrate** (no camera) for now. Recommend yes; camera comes with slice 4.
3. **Own cost and run total both shown?** Recommend yes, with both labels, because the desk's own
   cost excludes its specialists and a single figure would mislead.
4. **Recap while a live run is open?** Recommend yes, marked "so far".
5. **Top 5 tool names with "+N more"**, or the full list? Recommend top 5; the full list is in the
   trace.
6. **Show the configured tool list per agent?** It is useful to see why a call was refused (the tool
   is not on the list), but it is a long list for the desk-less single-agent config. Recommend
   showing it collapsed.
7. **Recap link to `/proposals`:** fine (metadata only), or hide the link on `private/` configs?
   Recommend keep; the page already refuses to show rationale or diffs.

## 8. Not in this design

Anything that changes data or starts a run (asking from the UI), a layout editor, the top-down map,
per-client views (they need the sensitive tier and a login), and the overview badge for a run in
progress. This design only makes sure the stage can show what an agent did, what it was allowed to
do, and what the run cost, using nothing but identifiers and numbers.
