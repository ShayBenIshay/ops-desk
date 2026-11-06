# CLAUDE.md - ops-desk

A multi-agent "back-office desk" built on the plain Claude API, as a learning and portfolio
project. It practises: a hand-written tool-calling layer, multi-agent orchestration, observability
(traces with latency/tokens/cost, alerts), and safe agent actions (per-agent tool restriction,
risk tiers, approval). The engine is business-agnostic; a deployment supplies data, config and
policy. `examples/acme-agency/` is a fully synthetic deployment.

## Working rules

- **Present a design before coding** each phase, then build in small verified steps (tests first
  for anything that guards money, policy or privacy).
- **Never push or create a remote** unless the user asks in that moment. Commit only when asked.
- **This repo is public-shaped.** No real client names, amounts, keys or paths in tracked files.
  Tests and examples use the synthetic Acme data only. Real-data config lives in `private/`
  (gitignored) and traces in `private/traces`, filed proposals in `private/proposals`.
- **Never read, print or write `.env`** (holds the API key) or the contents of `private/`.
  Live runs load the key through `uv run --env-file .env`.
- **The engine never writes to the deployment's data folder.** Agents only file proposals (diffs);
  the user applies them. Do not edit files in the data folder either. Local checks of real data
  must print counts, ids, key names and statuses only, never record contents or notes. When
  writing such a check, allow-list what may be printed (see `doctor.py`): a pattern that prints
  "whatever looks like a field name" leaks text from inside notes.
- Real client data reaches the API on live runs. Keep live trials small and say so.
- Money is `Decimal` + currency, never float; mixed currencies are never summed or converted.
  Figures the model reports come from tools, not from its own arithmetic.
- Error messages must name fields and reasons but never echo data values.
- **Apply patches with `git -c core.autocrlf=false apply`, never plain `git apply`.** With
  `core.autocrlf=true` (the Windows default) a plain apply rewrites the whole file's line endings,
  so apply + undo does not restore the original bytes. `proposals show` prints the safe commands.

## Commands (Windows / PowerShell)

`uv` was installed with winget; in a fresh shell tool call refresh PATH first:
`$env:Path = [Environment]::GetEnvironmentVariable('Path','User') + ';' + [Environment]::GetEnvironmentVariable('Path','Machine')`

- Tests: `uv run pytest -q`   Lint/format: `uv run ruff check` / `uv run ruff format`
- Ask (synthetic): `uv run --env-file .env opsdesk ask --config examples/acme-agency/ops-desk.config.yaml --trace "..."`
- Ask (real data): same with `--config private/bb.config.yaml`
- Traces: `uv run opsdesk trace list|show <id> --config <config>`
- Health check (read-only, counts and ids only, safe on real data): `uv run opsdesk doctor --config <config>`
- Review proposed changes: `uv run opsdesk proposals list|show|discard <id> --config <config>`
  (there is deliberately no `apply`; `discard` only deletes the proposal files)
- Record money received (the user's command, an agent can never do it):
  `uv run opsdesk proposals confirm-payment [number] [--received YYYY-MM-DD] --config <config>`;
  with no number it lists the expected payments. It files a proposal like any other.
- Multi-line commit messages: write to a file and use `git commit -F <file>` (PowerShell 5.1
  mangles heredocs).

## Layout

`src/opsdesk/`: `domain/` (money, partial dates, Owner = client | self entity, models, calc),
`adapters/yaml_kb/` (reads BusinessBrain-style files; `validate_text` runs the loader over proposed
content), `tools/` (`registry.py`, read tools in `builtin.py`, propose-tier tools in `propose.py`),
`policy.py` (policy config models: agents, risk tiers, rules), `gateway.py` (`PolicyGateway`,
deny by default), `rules.py` (change-level rules on a diff), `proposals.py` (`ProposalService`,
store, statuses), `yaml_edit.py` (line-level edits that leave every other byte alone),
`confirm.py` (the human-only "payment received" proposal), `doctor.py`, `tracing/`, `agent/` (llm boundary, loop, prompt, scripted test model), `app.py`,
`cli.py`, `config.py`.

## Status and plan

Phase 1 done: tools, tracing, agent loop, verified live against the API and a real KB (read-only).

Phase 2 done: policy gateway and safe writes, verified live on the real KB.

- **Gateway**: `PolicyGateway` enforces per-agent allowlists and risk tiers at execute time (not
  just in the tool list the model sees). The `execute` tier is hard-denied. No `policy:` in a
  config means the read-only default, never allow-all.
- **Writes are proposals**: `propose_task_update`, `propose_task_updates` (up to 10 tasks in one
  diff) and `propose_payment_correction` build the new file text from small structured arguments,
  check it with the real loader and the rules, and file a diff plus patch in `proposals_dir` (kept
  outside the data folder). Notes are append-only (`append_note`).
- **One pending proposal per file**: while one is pending, a second for the same file is refused
  with a message naming it (apply it, or `proposals discard`); the check and save are one locked
  step because tool calls from one turn run on threads. Applied and stale proposals do not block.
- **Rules** (enabled per file in the config): `confirmed-payments-settled`, `no-agent-receipts`
  (an agent may propose expected entries or reversals, never record money received),
  `closed-tasks-append-only` (a done task only accepts appended notes, per the real tasks file's
  own header), `append-only`, `leads-manual-close`. `AGENT_ONLY_RULES` (`no-agent-receipts`) are
  dropped for changes the user files through their own commands (`confirm-payment`).
- **Receipts are human-only**: no agent tool confirms a payment. `opsdesk proposals
  confirm-payment` is the user's command; it still only files a proposal.
- **Editor** (`yaml_edit.py`): finds one entry by its lines and changes only the requested lines,
  then proves it by parsing both versions (all other entries identical; target differs only in the
  requested fields). Handles one-line flow entries and block entries; notes are extended in place
  for `|`/`>` blocks and for double-quoted wrapped prose (the real files' style); dates are
  quoted when the entry quotes its dates. Anything it cannot prove is refused ("edit it by hand").
  Payment entries are written in the style of the file's last entry. Entries can be addressed by
  id or by position (`edit_entry_at`, for files with no ids).
- **Diffs** are written by hand in `proposals.py` with `autojunk=False`: `difflib.unified_diff`
  reports unchanged repeated lines (`amount: ...`) as changed in files over 200 lines.
- **Statuses**: each proposal carries the hashes of the file before and after, so `proposals
  list|show` report `pending`, `applied`, `stale`, `unknown`, and flag `conflicts with <id>`.
- **Verified**: scripted injection acceptance test (a fooled model cannot change the data, with a
  write guard), a seeded fuzz of the editor, live runs on the real KB (one task proposal, applied
  and undone byte-exact; a refused receipt).

Known limits:

- A deployment's policy must list new tools by name: after adding `propose_task_updates` and the
  `closed-tasks-append-only` rule to the engine, a deployment's own config needs both lines.
- Only one proposal per file at a time (by design): the user applies or discards before the next.
- `no-prices-in-push` is specified but only becomes relevant with a Comms agent (phase 3).
- A trailing comment on a one-line flow entry makes it non-editable (reported by `doctor`).
- Only `payments.yaml` and `tasks.yaml` have propose tools; hours, leads and reminders are read-only.

- **3 Multi-agent**: built and tested offline (scripted models); not yet run live. Details below.
  A local-LLM provider adapter is deliberately skipped for now (a nice add-on later; the `LLM`
  interface is the seam).
- **4 Monitoring**: alerts via the existing Telegram notifier (cost, errors, denials, latency),
  small dashboard.
- **5 Hardening**: prompt-injection tests (a string is planted in Acme `clients/juniper-cafe.md`)
  and an eval harness.
- **6 Optional**: tenant-scoped customer-facing agent. Not required; decide after phase 5.

### Wanted later: a UI (not a phase)

The user wants a UI over the agents, clients, tasks, payments and so on, with dashboards and
monitoring. It is deliberately not designed or scheduled: do not add it as a phase or start it
unprompted. It needs to be designed together with the user when the time comes, and it should be
broken into small, independently useful slices.

### Phase 3 as built

- **Shape**: `agents:` in the config (instead of `agent:`) runs a `desk` plus specialists. The desk
  has no data tools: its only tools are `ask_finance` / `ask_planner` (`tools/delegate.py`), read
  tier. Without `agents:` the single `main` agent works as before. Example:
  `examples/acme-agency/ops-desk.desk.config.yaml`.
- **Specialists are defined by the engine** (`agent/specialists.py`: finance, planner), including
  their prompts. A deployment chooses which run, their model/budget (`agents:`) and their tools
  (`policy:`). Comms and Infra are deliberately not built (no data or tools for them yet).
- **Policy checks** (`app.py`): the desk is read-tier and holds only `ask_*` tools; a specialist
  cannot delegate; a data file's propose tools belong to one agent only (finance owns payments,
  planner owns tasks); every configured agent needs a policy entry; no policy fails closed.
- **Trace**: a specialist's run nests under the desk's `ask_*` tool_call span in one trace (the
  registry runs handlers in a copy of the caller's context). Every span carries the agent name.
- **Budget**: each agent has its own `max_cost_usd`; the desk's also counts what its specialists
  spent (`agent/spend.py`). Parallel `ask_*` calls in one turn run on threads.
- **Models**: desk `claude-haiku-4-5`, specialists `claude-sonnet-5-5`. Haiku 4.5 rejects the
  `effort` parameter, so `AnthropicLLM` leaves it out for it. `--model/--effort` on `ask` are
  refused for a desk config.
- **A deployment's own config** needs: `agents:` with desk/finance/planner, and policy entries for
  all three (see the example). `private/bb.config.yaml` has not been updated.

- **Found in the first real-data trials** (all fixed): the desk model took a client name that looks
  like a phrase for filler and dropped it, so prompts now say to forward names verbatim and
  specialists must resolve names with `list_clients` and state whose data they cover. `list_tasks`
  returned full notes, so a few long notes filled the 20,000-char result cap and hid tasks: lists
  now cut notes to 240 chars (`notes_cut`), `task_id` returns one task in full. `list_tasks` leaves
  done tasks out unless `status: done` or `task_id` is given (like reminders). The data is still read
  in full per call (cheap); what matters is what is returned to the model. Splitting done tasks into a
  second file was considered and rejected for now (editor, rules, doctor and `blocked_by` all assume
  one file).
- **Debugging a trace**: with `trace: args: full` in the config, `trace show` prints each tool's
  arguments and the request lines show the first 80 chars of each question (what the desk forwarded).
  Set it back to `hash` afterwards.
- **Phase 5 should cover**: a question naming a client uses only that client's data; an unknown name
  is reported, not answered around; a client with long notes still gets a complete list.

### Phase 3 starting notes (written before the build, kept for context)

- Policy is already keyed by agent name and `Gateway.check(agent, tool, args)` already receives
  it. What is still single-agent: `AGENT_NAME = "main"` in `app.py`, `resolve_policy` requiring a
  `main` entry, and one `AgentSettings` (model, effort) in the config. Give each specialist its own
  policy entry (narrow allowlist and `max_risk`) and its own model setting.
- The orchestrator should have no write tools at all. Specialists hand back proposals; the trace
  should carry the agent name on every span so denials and cost can be attributed.
- `ProposalService` and the rules are shared and file-based, so several agents can use them, but
  proposals on the same file conflict: consider one proposing agent per file.
- Keep the model-facing contract: a tool never raises, failures are readable messages, and error
  text names fields and reasons, never data values.
- Parked ideas: `days_from_today` field on reminders; did-you-mean in unknown-client errors.
