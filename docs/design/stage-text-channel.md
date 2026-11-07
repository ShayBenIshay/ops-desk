# Stage text channel: showing what was asked and answered

Status: **built (2026-11-07), all six steps.** See CLAUDE.md "Stage text channel" for the final state. Addendum to `stage-events-and-live.md`. Written 2026-11-07
after the user decided to reverse the "only allow-listed words leave" rule for their own use.

## 1. Decisions already made (do not re-argue)

Final answers (2026-11-07): Telegram gets today's alerts plus a snippet of the question and a
"proposal filed" message, not one message per request (tune up or down later); a single
`stage.text` setting for stage and Telegram; default on; log lines up to 4000 characters.
Refinements made while planning the build: (a) the `ask` line is written right BEFORE its
`run_start` (not after), so the gapless-prefix rule guarantees a visible `run_start` already has
its question; (b) the text routes return the **whole scene** (events plus speak steps), and the
page uses either the open routes (text off) or the text routes (text on), never both, so there
is no merging of two step lists; (c) a `sensitive` route with the switch off is refused with
403, like any tier that is not available, not 404.

- The stage and Telegram may show record text: client names, payment amounts, questions, answers.
  This is personal use for the user's own businesses (Acme demo data and the user's private data).
  Turning it off is kept as a setting for a future product or a real client, but nobody works on
  that now.
- Free text lives in a **separate text channel**. `StageEvent` stays free of text, and its schema
  test and planted-text tests stay as they are.
- Bubbles are short; the full text goes in a **side log**.
- Tool steps show a human phrase ("Looking up payments"), derived from the tool name.
- Transcripts are a new storage, kept like traces (no pruning).
- The text endpoints use the **`sensitive` access tier** from `web/access.py`.
- `ask` and `chat` always record text when the switch is on (no "is a page open?" check).
- Old traces replay without text (it was never stored).
- CLAUDE.md is changed (section 9).

## 2. What text exists, and where it is available

Every agent run goes through `Agent.run(question)` (`agent/loop.py`). The desk's run gets the
user's question; a specialist's run gets the question the desk forwarded (`ask_*` calls
`agent.run(args.question)`); each run ends with `result.text`. So **two texts per run, both inside
`Agent.run`**, cover the whole conversation:

| Moment | Speaker -> listener | Text |
|---|---|---|
| desk run starts | you -> desk | the user's question |
| specialist run starts | desk -> finance | the question the desk forwarded |
| specialist run ends | finance -> desk | the specialist's answer |
| desk run ends | desk -> you | the final answer |

A tool step needs no model text: it is a phrase from the tool name (section 5).

## 3. The `Say` record

A new type `Say` in `tracing/stage_text.py` (pure, no Flask), one JSON line each:

```
Say  v=1, i, trace, span (the run's request span), parent, ts,
     kind   Literal[ask, answer]
     speaker, to   identifier names, or "you"
     text   str, cleaned (see below), at most 4000 chars
```

- `text` goes through `render.clean_text` (control characters, ESC, BEL, CR, C1 and bidi overrides
  stripped, as `chat` does) and is cut at the cap with a visible marker. The stage draws it with
  canvas `fillText`, never as HTML.
- A run that did not finish ok has no model answer; its `answer` is a fixed phrase naming the
  status ("stopped: budget"), never partial model text.
- The type is deliberately a *different* type from `StageEvent`. A test keeps `StageEvent` text-free.

## 4. Capture, storage and the single writer

**Capture without changing trace files.** `Tracer.span(...)` gets an optional `stage_text` argument
(and `Span.stage_text` can be set before the span exits). It is held on the `Span` object and is
never written to the trace line. Observers already get the span on start; on end they now also get
it (`on_end(event, span)`; internal protocol, my own tests are the only other callers).
`Agent.run` passes the question when it opens the request span, and sets the answer before leaving.

**One writer, one counter.** `StageEmitter` already writes `live/<trace>.stage.jsonl`. It also
writes `transcripts/<trace>.say.jsonl` when the switch is on. Both files take their `i` from the
**same per-run counter** under the same lock, so the combined sequence is gapless. The text is
written right after the matching `run_start` (ask) and right before the matching `run_end`
(answer).

**Reader.** Live reads both files (text first, then events) and uses only the **gapless prefix of
the combined sequence**: it stops at the first missing `i`. So a say can never appear after steps
that come later in the run (the steps stay append-only). Replay has no such race and uses
everything. Both place a say by **anchor**: an `ask` right after the `run_start` of its span, an
`answer` right before the `run_end` of its span. One placement rule, one reducer.

**Storage rules.**
- `<trace.dir>/transcripts/<trace id>.say.jsonl`, written in append mode like the trace files,
  gitignored (`traces/` already covers it; add `*.say.jsonl` and `transcripts/` explicitly).
- No pruning (like traces); user said disk is not a concern now.
- Same failure policy as the live emitter: any error is swallowed and logged, three failures in a
  row switch the text channel off for the process, a run is never slowed or failed.
- The transcript folder is never read by `read_events`, alerts or `trace list`.

## 5. Scene steps: bubbles, tool phrases, the log

New step `speak`: `{do: "speak", actor, to, text (short), full_n}`.

- **Short text**: deterministic cut at a word boundary to about 120 characters with an ellipsis,
  made in the reducer. No extra model call and no cost.
- The **full text** is not in every step. Each speak step carries `log` (the cleaned full text, up
  to 4000 chars) only when the text switch is on, because the side log needs it. (A separate fetch
  per line was considered and rejected as more moving parts for no gain.)
- **Tool phrases** (a fixed table plus a rule, no text from the trace): `list_payments` -> "Looking
  up payments", `get_client` -> "Looking up client", `compute_balance` -> "Working out a balance",
  `propose_*` -> "Preparing a proposal", `ask_*` stays "Asking finance". Unknown tool: "Using
  <tool name>". The `work` step's `label` becomes this phrase when text is on; with the switch off
  it stays the plain tool name, as today.
- **Side log** under the canvas (a plain `<ol>`, built with `textContent`): one line per speak step
  up to the current stage time: `desk -> finance: ...`. In live mode lines appear as they happen;
  scrubbing a replay shows exactly the lines before the playhead. A click on a bubble or a line
  highlights its twin. This covers most of what the planned inspector panel was for.

Reducer rules: `speak` steps follow the same lane rule as any step (one actor does one thing at a
time). In `compressed` mode a speak step lasts 1.6 s (longer than a `say`, so it can be read).
The existing fixed phrases ("New request", "Asking finance") stay; with text on, "New request" is
replaced by the question bubble.

## 6. The `sensitive` access tier

`web/access.py` today lets `open` through and refuses everything else. New rule:

- Tier `sensitive` passes the same loopback + Host check, **and** requires `stage.text` (the
  setting) to be on. Today it means "this machine, switch on". When a login exists, the login check
  is added there and nowhere else, exactly as the module docstring already says.
- Tagged `sensitive`: the endpoints that can carry record text. Concretely
  `/api/stage/live/<id>` and `/api/stage/<id>` return speak steps only when the tier passes. The
  simplest honest shape: **separate routes for text** (`/api/stage/text/<id>`,
  `/api/stage/live/text/<id>`) tagged `sensitive`, and the existing routes stay `open` and
  text-free. The page fetches both and merges by step index. This keeps "an `open` route can never
  carry text" true and testable, which is worth one extra request per poll.
- With the switch off the text routes answer 404 and the page shows no log; the stage works as now.
- CSP unchanged (`connect-src 'self'` already covers the new fetches); other pages keep the strict
  policy.

## 7. Telegram (needs your input, see question 1)

Today an alert's text is built only from kind, agent, numbers and rule names, and a test plants
text and checks it never appears. You want client names and amounts in Telegram. Two things must
be decided before I touch it (section 10). Mechanically it is small: `notify.py` already builds
messages from `Alert` fields; an `Alert` would gain an optional `detail` line built from the
transcript (never from an error string or tool arguments), the same switch controls it, and the
dedup keys do not change.

One fact worth stating once: Telegram cloud chats are stored on Telegram's servers and are not
end-to-end encrypted, so whatever is sent there lives on their side. You have decided that is fine
for your own data; this section only records it.

## 8. Tests first

1. `Say` schema: caps, `clean_text` applied (ESC, BEL, CR, bidi planted), fixed phrase for a run
   that did not finish ok, `StageEvent` still has no text field (existing lint stays).
2. Capture: trace files byte-identical with and without the text channel (the golden test from
   `test_stage_live.py`, extended); `stage_text` never appears in any trace line.
3. Single writer: gapless combined `i` with parallel threads; a failing disk switches only the text
   channel off after three failures and never fails or slows a run; switch off writes nothing.
4. Reader: the gapless-prefix rule (a missing line in the middle cuts the sequence there); a torn
   last line ignored; invalid lines dropped; unsafe trace ids read nothing.
5. Reducer: ask/answer anchored after `run_start` / before `run_end`; replay and live give the same
   speak steps for the same run; short text cut at a word boundary; steps stay append-only.
6. Access: text routes refuse a non-local client or foreign Host (403), answer 404 with the switch
   off, are GET only; the `open` routes never contain a planted string even with the switch on
   (the existing planted-text tests stay valid for them and for `StageEvent`/`steps`).
7. The planted-text guard is **inverted for the text routes**: planted text appears in speak steps
   and the log, in nothing else (not in `/`, `/traces`, `/api/overview`, the event file, the trace
   files, alerts until section 7 says so).
8. Tool phrases: table entries, the `propose_*` rule, an unknown tool, a hostile tool name
   (still replaced by `unknown_tool`, since a model can invent one).
9. Node tests: speak steps in `stateAt` (bubble kind, duration), log lines up to a time, merge by
   index with the text routes.

## 9. CLAUDE.md changes (applied with the first build step, not before)

- **Working rules**: add that stage and Telegram may show record text for the user's own use, and
  that this is governed by one switch (`stage.text`, default on). Real client data still never goes
  in tracked files.
- **Phase 4 "Alert text is built only from kind, agent, numbers and policy rule names"**: rewrite
  per section 7 once decided.
- **The stage**: replace "Only allow-listed words leave it ..." with the two-channel rule:
  `StageEvent` and the `open` routes stay text-free; text only through `Say` and the `sensitive`
  routes.
- **Stage plan**: slice 2 (inspector) partly absorbed by the log; slice 1 notes updated.
- Layout list: `tracing/stage_events.py`, `stage_live.py`, `stage_text.py`.

## 10. Build steps (each useful alone)

0. CLAUDE.md edits (above) and `stage.text` setting (default on), nothing else.
1. `Say` type, cleaning, tool-phrase table, with tests 1 and 8.
2. Capture and the single writer, with tests 2 to 4 (the run now leaves a transcript file).
3. Reducer: speak steps, anchors, replay + live merge, tests 5 and Node tests.
4. `sensitive` tier and the text routes, tests 6 and 7.
5. UI: short bubbles, side log, click-to-highlight; browser check on the Acme desk with a delayed
   scripted eval.
6. Telegram, after your answers below.

## 11. Open questions (all answered, see section 1)

1. **What should a Telegram message contain?** Options: (a) keep today's alerts and add the
   request's question (cut to about 100 characters) and, for a denial, which tool and which client;
   (b) additionally send "proposal filed: <client, file, what>" so you can review from your phone;
   (c) additionally a short "request done" message with question and answer for every request
   (noisy; I would not default to it). My recommendation: (a) and (b).
2. **One switch or two?** One `stage.text` setting controlling both the stage and Telegram text is
   simplest and matches "keep it simple". Two (`stage.text`, `alerts.text`) lets you keep Telegram
   quiet while the UI shows everything. My recommendation: one.
3. **Default value**: on in the engine (matches your "on for now") or on only in the two configs you
   use? Recommendation: on in the engine; the product off-switch is one line when needed.
4. **Log length**: full text up to 4000 characters per line, then cut with a marker. Enough, or do
   you have long answers you want in full?
