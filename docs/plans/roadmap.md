# Roadmap

Status: agreed 2026-12-03. Built so far: M1's hours flags, retainer hours left, the desk preset
and the unknown-field warning (M1's exit check is running); M3 slice 1, asking from the browser;
and M3 slice 2's code, the login, built together with M2's deploy kit (the owner chose a server
over their own machine for 24/7 access). A design is presented before coding each milestone and
each slice, as usual.

## What ops-desk is

An open-source platform for operating agents. A **desk agent** is the single point of contact: it
takes a request and delegates the work to **specialist agents**. Every tool call passes a policy
gateway (permissions and restrictions per agent), every request is traced with its cost, and a UI
lets you watch the agents work and, in later versions, interact with them.

The engine is business-agnostic. A deployment supplies the data, the config and the policy. The
first kind of deployment is a small service business described by a Business KB (see the README).

## Principles that do not change

- **Agents propose, people apply.** The engine never writes to a deployment's data. Agents file
  proposals (diffs); a person applies them. When proposals become pull requests (M3), merging is the
  apply.
- **Deny by default.** The gateway checks every call at execute time; the `execute` tier stays
  hard-denied.
- **Money is `Decimal` plus currency**, and figures come from tools, never from model arithmetic.
- **Error messages name fields and reasons, never data values.**
- **Design before code**, and tests first for anything that guards money, policy or privacy.

## Milestones

Each milestone is useful on its own. They run in this order: M1, **M3, M2**, M4, M5. M3 moved
before M2 on 2026-12-03: operating from a browser comes first, and the owner's own machine serves
the phone over a private network until the server of M2 exists. The milestones keep their names.

### M1: correct on a real Business KB (local, macOS)

Goal: the desk gives answers on a real Business KB that match the KB's own totals.

- Docs and setup for macOS (the repo was first set up on Windows).
- **Hours flags (built).** Real KBs mark hours that are not charged (`billable: false`, default
  true) and hours that count against a retainer's included hours (`covered_by_retainer: true`,
  default false). The engine ignored fields it did not model, so it counted both as billed. Both
  are now on `HoursLog` (`domain/models.py`); `hours_summary` and `HoursSummary` (`domain/calc.py`)
  and the `hours_summary` tool (`tools/builtin.py`) report hours to bill, covered and unbilled
  separately, plus billable and total. Acme hours data, tests and eval cases cover both.
- **Retainer hours left (built).** How many of a retainer's `included_hours` a month has used and
  has left, with a warning when covered hours pass the allowance. Part of `hours_summary`: the
  owner's one active or paused retainer with included hours, never a guess between several.
- **Unknown-field warning (built).** `Record` keeps `extra="ignore"`, so `doctor` reports the
  fields a file carries that the engine does not model (file and key name only, never values).
  That is how the drift above would have been caught. Fields reviewed and safe to ignore are
  listed in the deployment's own config (`doctor: known_unmodeled:`), so only a new one warns.
- The deployment's own config uses the desk setup (`agents:` plus policy entries for desk, finance
  and planner). Built: the setup is a shared preset (`presets/business-kb-desk.yaml`) that a
  config pulls in with one `extends:` line, so a deployment's private config holds only its paths,
  self entity and time zone.

Exit: a week of real questions answered correctly, with costs visible on the dashboard.

### M3: operate from the phone (a web page with a login)

Goal: log in from a phone, ask the desk, watch the answer, and approve its proposals.

Built in slices, each with its own design and go-ahead:

1. **Ask from the browser, on this machine (built).** `/ask` in the dashboard: one question at a
   time, the same agent as `opsdesk chat`, off unless the deployment sets `web: {ask: true}`, a
   daily spend cap (`web.ask_daily_max_usd`, default $2.00) counted from the traces. The first
   route that acts: the `operate` access tier (this machine, the switch on, same-origin), a form
   token, and a content policy that lets only that form post back.
2. **Login, then the phone (code built; deployed together with M2).** A request on one of
   `web.remote_hosts`, arriving through a local HTTPS proxy on a private network (Tailscale serve),
   needs a login for every page: scrypt-hashed passwords in a private users file
   (`opsdesk web add-user`), a signed session cookie (HttpOnly, Secure, SameSite=Strict, 7 days
   from the login), a lockout after five wrong passwords. Owner only; a read-only viewer role
   comes when someone else needs access. Waitress replaces Werkzeug. The owner chose a server over
   their own machine for 24/7 access, so this ships with M2's deploy kit (`deploy/`).
3. **Proposals in the browser.** Read each proposal's diff and discard it. Still no "apply".
4. **Proposals become pull requests** on the data repo (stage 4 of `vps-and-dev-agent.md`): a
   separate GitHub App installed only there, `agent/<proposal-id>` branches pushed from the
   publisher's own clone, statuses following the PR. Merging the PR is the apply.
5. **Acknowledging alerts** (design in [`ui-and-stage.md`](ui-and-stage.md)).

Minimal mobile pages only: this is not the UI redesign, which stays postponed.

Exit: from a phone, log in, ask, get a proposal, merge its PR, and see the change arrive.

### M2: hosted, read-only (VPS)

Goal: ops-desk runs on a server, not only on a laptop. This is stage 2 of
[`vps-and-dev-agent.md`](vps-and-dev-agent.md).

- Provision and harden: its own non-root Unix user (the box may host other small services),
  SSH keys, firewall, automatic updates.
- uv and ops-desk installed, the env file `chmod 600`, `opsdesk serve` under systemd. **Kit
  built**: `deploy/DEPLOY.md`, a hardened `deploy/ops-desk.service`, and
  `deploy/server.config.example.yaml` on the read-only desk preset
  (`presets/business-kb-desk-read.yaml`, no proposals until they become pull requests).
- A read-only copy of the data, refreshed from wherever the KB lives (a scheduled pull of the data
  repo, or a push after each change; the deployment chooses). The engine still never writes to it.
- Reachable over a private network only (Tailscale serve); no public port.
- Encrypted off-box backups of traces, transcripts and proposals; `doctor` runs on the box.

Exit: `ask` and the dashboard work on the server against the clone, and a restore from backup has
been tried.

### M4: the platform core (agents defined by the deployment)

Goal: a deployment defines its own agents, so ops-desk is not tied to one kind of business.

- Specialists come from the deployment's config (name, description, prompt, model, budget, tools,
  the data files each one owns) instead of the `SPECIALISTS` map in `agent/specialists.py`.
  `tools/delegate.py` already builds the `ask_<name>` tools from that map.
- The Business KB tools become one **tool pack** that a deployment switches on. The gateway,
  proposals, tracing and cost tracking stay in the engine.
- Several deployments on one host, isolated from each other: data, traces, keys and users.

Exit: the Acme agents come from config with no engine change, and a second, different synthetic
deployment runs beside it.

### M5: onboarding a new business

Goal: a business that does not keep its records in a Business KB can still use ops-desk.

- Turn a business's raw material (spreadsheets, documents, exports) into a Business KB, filed as
  proposals the owner reviews.
- Later: a guided chat that helps the owner define the files.

## Postponed

- **The GitHub dev agent** (stages 1 and 3 of `vps-and-dev-agent.md`).
- **The UI redesign**, including stage slices 4 (top-down office) and 5 (eval-as-game) in
  `ui-and-stage.md`.
- A local-LLM provider adapter (the `LLM` interface is the seam).

## Last

- **A customer-facing agent** (the people a business serves talking to an agent). Tenant isolation
  in the gateway is designed first.
