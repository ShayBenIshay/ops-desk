# Plan: UI and the stage

Status: stage slices 1, 2, 3 and 6 are built (see CLAUDE.md and docs/design/); the rest is a plan.

**Where this sits in the [roadmap](roadmap.md) (2026-12-03):** the UI redesign, including stage
slices 4 and 5 below, is **postponed**. Milestone M3 builds only what operating from a phone needs:
a login, minimal mobile pages (ask, watch the answer live, list proposals), the "ask from the UI"
route, and alert acknowledge (the task at the end of this file), all behind the same access gate.

## A UI (later, not a phase)

The owner wants a UI over the agents, clients, tasks, payments and so on, with dashboards and
monitoring. The phase 4 dashboard is its first slice (read-only, localhost, traces, overview,
proposal metadata). Everything beyond that is deliberately not designed or scheduled: do not add it
as a phase or start it unprompted. It needs to be designed together with the owner when the time
comes, and it should be broken into small, independently useful slices.

Already agreed (build on this, do not re-argue it):

- Server-rendered Python (Flask) first; React only if the "operate" half later needs rich
  interactivity. The data layer returns plain data and a JSON API exists, so only the front end
  would be replaced.
- Next slices, each needing the owner's go-ahead: pages for clients, payments and tasks (these show
  real business data, so they are the **sensitive tier** behind a login), and proposal diffs.
- The owner wants to use it from their phone eventually, mainly to tell agents what to work on while
  away. That is a different category from read-only: it needs real auth before anything leaves
  localhost, and it must keep the rule that an agent only files proposals and the owner applies them
  deliberately. Not urgent. Phone priorities: watch what agents are doing, ask
  the desk, and add the `agent-approved` label / review PRs (GitHub mobile app covers the last one).

## Stage plan (slices 1, 2, 3 and 6 built; 4 and 5 not)

Ideas taken from two MIT projects, reviewed by the owner. From `harishkotra/agent-office` (presentation
only): click-to-follow plus an inspector, persistent emote bubbles, a layout editor saved as JSON,
a recap card, eval-as-game, meters driven by real numbers only. Skipped: autonomous think loops,
agents hiring agents, `code_execute`, personalities, random meters. From `pablodelucca/pixel-agents`:
one normalized event model, a "needs you" bubble, a tile office with BFS pathfinding, asset
manifests, a provider interface. Pixel Agents itself cannot show ops-desk (it reads Claude Code CLI
sessions through hooks); we write our own on the pure, Node-tested core. The goal is unchanged:
learn by building it by hand (tool layer, gateway, traces, evals), not by rebuilding on MCP.

Decisions (do not re-argue): the stage complements the dashboard (dashboard = numbers and
monitoring, stage = watch and operate); the inspector and recap live on the stage page; live mode on
localhost comes before the login; the GitHub dev agent joins the same stage later through a provider
interface; stage work is independent of the VPS and stays on localhost; art is drawn in code, or
from CC0/MIT packs whose licence is checked first (Metro City by JIK-A-4 is unchecked, so off).

Slices, each useful alone and needing the owner's go-ahead and a design first:

1. **Shared event format**: one `StageEvent` type (`turn_start`, `tool_start`, `tool_end`,
   `delegate_start`, `delegate_end`, `needs_you` = a proposal was filed or a call denied,
   `turn_end`). Replay builds it from spans; live will emit it. **Built** (see
   `docs/design/stage-events-and-live.md`); `StageEvent` stays text-free.
2. **Inspector and follow**: click an agent, follow it, side panel with tools, tier, model, cost,
   denials from the trace. Same page, GET only, strict CSP. **Built** (see CLAUDE.md, "Stage inspector and recap").
3. **Recap card** after a replay: steps, cost, delegations, denials, proposals filed. Numbers from
   the trace, never from model text. **Built.**
4. **Top-down prototype** beside the side-scroller: tile map in `stage-map.json`, BFS in the pure
   core, idle/walk/work/read poses. The owner picks one afterwards. Core stays pure.
5. **Eval-as-game**: replay a scripted injection case and watch the guard block it. Evals still
   refuse `private/`.
6. **Live view on localhost**: the tracer emits slice-1 events, streamed over a GET-only channel
   through the same localhost gate, watching runs started from the CLI. Read-only. Asking from the UI
   is a separate later slice with its own design (POST route, cost cap, CSRF).

Later: layout editor; dev agent in the stage (with VPS stage 3); login and phone (with the VPS).

## Task: acknowledge alerts from the dashboard

Problem: old alerts (for example errors from an earlier day) stay in "Recent alerts" on the overview
forever, and there is no way to clear them from the web UI.

Wanted: an "Acknowledge" button per alert, plus "acknowledge all", so the owner can tidy the list now
and then.

Design notes (to confirm before building):

- **Acknowledging hides, it never deletes.** Traces stay as recorded. The ack is a separate small
  state file next to `alerts-sent.json` (gitignored), keyed by the alert's stable `key`. Acknowledged
  alerts are hidden or greyed out, with a "show acknowledged" toggle.
- **Independent of Telegram.** The sent-state and dedup are untouched, so an ack never causes a resend
  and a resend never un-acks.
- **First write route in the dashboard.** Everything so far is GET only, so this needs its own design:
  a POST route, a CSRF token, an Origin and Host check on top of the localhost gate, and a new access
  tier or flag for "changes local state". It writes only the ack file, never data, traces or
  proposals. The "all routes are GET" tests and the CSP notes need updating on purpose.
- **CLI first, optional.** `opsdesk alerts ack <key>|--all [--before YYYY-MM-DD]` gives the same thing
  with no web risk and could ship before the button.
- **Tests:** an ack survives a restart, an unknown key is refused with a message naming the field, a
  planted alert text never appears in the response, a cross-origin POST is refused.
