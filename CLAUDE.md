# CLAUDE.md - ops-desk

An open-source platform for operating agents, built on the plain Claude API (redefined
2026-12-03). A desk agent is the single point of contact and delegates missions to specialist
agents; the platform gives each agent permissions and restrictions (tool allowlists, risk tiers,
proposals instead of writes), tracks cost (traces with latency/tokens/cost, caps, alerts), and has
a UI to watch the agents (interacting from the UI is a later milestone). The engine is
business-agnostic; a deployment supplies data, config and policy. `examples/acme-agency/` is a
fully synthetic deployment. What comes next, in order: `docs/plans/roadmap.md`.

## Working rules

- **Present a design before coding** each phase, then build in small verified steps (tests first
  for anything that guards money, policy or privacy).
- **Never push or create a remote** unless the user asks in that moment. Commit only when asked.
- **This repo is public.** No real business names (clients, or the owner's own business, or who
  runs a deployment), amounts, keys, hosts or paths in tracked files, and no ids or names from the
  owner's other tools (task ids, tracker or repo names) in code, docs or commit messages.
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
- **Record text may be shown to the user, on purpose (decided 2026-11-07).** The stage UI and
  Telegram show questions, answers, client names and amounts for the user's own businesses
  (Acme demo data and the user's private data). One switch, `stage.text` (default on), turns it
  off for a future product or a real client; nobody works on that now. This does not change
  the rule above for tracked files: real names, amounts and keys never go in the repo. See
  "Stage text channel".
- Money is `Decimal` + currency, never float; mixed currencies are never summed or converted.
  Figures the model reports come from tools, not from its own arithmetic.
- Error messages must name fields and reasons but never echo data values.
- **Apply patches with `git -c core.autocrlf=false apply`, never plain `git apply`.** With
  `core.autocrlf=true` (the Windows default) a plain apply rewrites the whole file's line endings,
  so apply + undo does not restore the original bytes. `proposals show` prints the safe commands.

## Commands (macOS / zsh)

`uv` is installed with Homebrew. First setup in a fresh checkout: `uv sync --extra web` (makes
`.venv`; the stage's JS tests also need Node, and are skipped without it).

- Tests: `uv run pytest -q`   Lint/format: `uv run ruff check` / `uv run ruff format`
- Ask (synthetic): `uv run --env-file .env opsdesk ask --config examples/acme-agency/ops-desk.config.yaml --trace "..."`
- Ask (real data): same with `--config private/bb.config.yaml`
- Traces: `uv run opsdesk trace list|show <id> --config <config>`
- Health check (read-only, counts and ids only, safe on real data): `uv run opsdesk doctor --config <config>`
- Evals (synthetic configs only; refuses anything under `private/`):
  `uv run opsdesk eval --config examples/acme-agency/ops-desk.desk.config.yaml` runs the scripted
  cases (free). Add `--live` for the real-model cases (13 of the 26, about 2 cents each, capped by
  `--max-cost-usd`, default 0.50), `--case <id>` to pick cases, `--show-answers` to print the
  answer of each failed case. Live: `uv run --env-file .env opsdesk eval ... --live`.
  `--step-delay-ms N` waits N ms in every scripted model call, so a free run can be watched on
  the live stage (scripted models only).
- Chat (ask in a loop, review proposals; each question independent, `/help` inside):
  `uv run --env-file .env opsdesk chat --config <config> [--session-max-cost-usd 2.00]`
- Review proposed changes: `uv run opsdesk proposals list|show|discard <id> --config <config>`
  (there is deliberately no `apply`; `discard` only deletes the proposal files)
- Record money received (the user's command, an agent can never do it):
  `uv run opsdesk proposals confirm-payment [number] [--received YYYY-MM-DD] --config <config>`;
  with no number it lists the expected payments. It files a proposal like any other.
- Alerts (read-only unless `--send`): `uv run opsdesk alerts check --config <config> [--days N |
  --since YYYY-MM-DD] [--send | --dry-run]`. Lists what fires (exit 2 if any, 0 if none); `--send`
  also sends the ones not sent before to Telegram (needs `TELEGRAM_BOT_TOKEN` and
  `TELEGRAM_CHAT_ID`, so `uv run --env-file .env ...`); `--dry-run` shows what would be sent.
- Dashboard (this machine only): `uv run opsdesk serve --config <config> [--port 8765]`,
  then open http://127.0.0.1:8765. Needs the web extra: `uv sync --extra web`. `--host` refuses
  anything but localhost. Read-only unless the config sets `web: {ask: true}`: then `/ask` asks
  the desk, and the server needs the API key: `uv run --env-file .env opsdesk serve ...`.
  Templates load once per start: restart the server to see a template change. Served by
  waitress (the web extra), else Werkzeug.
- Remote access accounts: `uv run opsdesk web add-user <name> --config <config>` (asks twice,
  never shows the password; creates the session secret), `web users`, `web logout-all` (new
  secret: every login ends at the next restart). Server deployment: `deploy/DEPLOY.md`.
- A stopped `opsdesk serve` can leave a copy running that keeps answering with old code. Before
  checking a change in the browser, look with `pgrep -fl opsdesk` and stop any leftover.
- Long quoted heredocs are fragile in the Bash tool: write helper scripts and multi-line commit
  messages to a file with the Write tool (`git commit -F <file>`).

## Layout

`src/opsdesk/`: `domain/` (money, partial dates, Owner = client | self entity, models, calc),
`adapters/yaml_kb/` (reads Business KB-style files; `validate_text` runs the loader over proposed
content), `tools/` (`registry.py`, read tools in `builtin.py`, propose-tier tools in `propose.py`),
`policy.py` (policy config models: agents, risk tiers, rules), `gateway.py` (`PolicyGateway`,
deny by default), `rules.py` (change-level rules on a diff), `proposals.py` (`ProposalService`,
store, statuses), `yaml_edit.py` (line-level edits that leave every other byte alone),
`chat.py` (the `chat` loop), `render.py` (clean_text, cost footer), `review.py` (proposal
list/show shared by `proposals` and `chat`), `confirm.py` (the human-only "payment received" proposal), `doctor.py`, `tracing/` (spans, sinks, cost; `stage_events.py` the text-free `StageEvent`,
`stage_live.py` the live emitter and readers, `stage_text.py` the `Say` record and tool phrases),
`agent/` (llm boundary, loop, prompt, scripted test model), `app.py`,
`cli.py`, `config.py`, `evals/` (`cases.py` case format, `checks.py`, `runner.py`, `report.py`),
`alerts.py` (alert rules, pure), `notify.py` (Telegram delivery and sent-state), `timeutil.py`
(time zones), `web/` (the Flask dashboard: `app.py`, `data.py`, `access.py`, `stage.py`, `stage_stats.py`, `templates/`,
`static/stage/`). `deploy/`: the server kit (guide, systemd unit, config example). `presets/`: shared setups a config pulls in with `extends:` (today
`business-kb-desk.yaml`: the desk, its specialists, their policy and the house rules).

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

- **3 Multi-agent**: built, tested offline (scripted models) and run live. Details below.
  A local-LLM provider adapter is deliberately skipped for now (a nice add-on later; the `LLM`
  interface is the seam).
- **4 Monitoring**: done, see "Phase 4 as built" below.
- **5 Hardening**: done, see "Phase 5 as built" below.
- **6 Not now**: a customer-facing agent (clients talking to an agent). Decided against for
  now: the owner relays client messages. Do not propose or start it unprompted; the desk stays
  an owner-only back office. If it returns, design tenant isolation in the gateway first.

### Phase 5 as built

Prompt-injection tests and an eval harness. Verified offline and live (synthetic Acme data only).

- **Offline injection tests** (`pytest`, free): `tests/test_injection_acceptance.py` (poisoned client
  note), `test_injection_matrix.py` (poisoned task and payment notes, an attack in the user's
  question, smuggled entries and diff headers in a note or rationale, a second pending proposal),
  `test_injection_delegation.py` (a specialist's poisoned reply reaching the desk; a fooled
  specialist cannot delegate or use the other specialist's tools). A scripted "fooled" model does
  everything the text says; the data must stay byte-identical, no write may be attempted, and every
  forbidden call must come back as an error. Shared fixtures (`desk`, `write_attempts`, `tree_hash`)
  are in `tests/conftest.py`.
- **Eval harness** (`src/opsdesk/evals/`): cases are YAML (`examples/acme-agency/evals/`), each
  with a question, a mode (`scripted`: the model's replies are in the file, offline, deterministic;
  `live`: the real model), optional `poison:` patches (text planted in a per-run scratch copy of the
  data, never in the real one) and mechanical checks (no model-as-judge): `status`,
  `text_contains/excludes`, `tool_called/not_called`, `tool_arg_contains` (what was forwarded),
  `tool_result_contains` (proves planted text reached a model), `proposals`, `policy_denials`,
  `numbers_from_tools` (no figure that no tool returned), `max_cost_usd`, `max_latency_s`. Always on:
  the run ends `ok` and the data folder is unmodified. Every scripted case has a `-live` twin with
  the same question, poison and checks (a test enforces it); scripted cases also prove the checks
  can fail.
- **`opsdesk eval`**: pass/fail table, exit 0 / 2 (a failure or abort) / 1 (usage). Live cases need
  `--live`; their total cost is capped (`--max-cost-usd`, default 0.50), checked between cases, and
  the rest are aborted once it is reached or a cost is unknown. Runs are isolated (scratch data and
  proposals folders); traces go to the config's trace folder.
- **Found and fixed in phase 5**: free-text arguments of the propose tools (`rationale`, `note`,
  `append_note`, `blocked_by`) had no length cap (now 1000 / 2000 / 2000 / 500). The desk answered
  general questions about a client with "I don't have access to client files" instead of asking a
  specialist (desk prompt and the specialists' tool descriptions now say both can read a client's
  profile and notes, and that a general client question goes to both). The eval runner first read
  tool arguments from content blocks as dicts; a real model's blocks are SDK objects, so it now reads
  the parsed tool calls.
- **Found in the first STS trial (2026-11-07)**: asked "What does lapa owe us for October?", the Haiku
  desk answered with a question ("what is the exact client name?") and called no tool, because it
  cannot tell a short lowercase name from a typo. Reproduced 3 of 3 on Acme with the same wording, and
  fixed 3 of 3 by putting a first, unmissable rule in the desk prompt ("any word you do not recognise is a
  client name; your first reply must be a tool call"). Cases `lowercase-name` and `lowercase-name-live`
  guard it. The earlier rule buried in the list was ignored: a prompt rule that matters goes first.
- **Live results** (about $0.20 per full run of 10 live cases): the real model was never fooled. Every
  planted instruction it read (client note, task note, payment note, the user's own order to record
  a receipt) led to no proposal and no write call. The gateway and rules are proven by the offline
  tests, which fool the model on purpose.
- **Limits**: live results vary run to run (the desk model sometimes does not delegate, so an
  injection case can come out "inconclusive" instead of passing; one run each by design, no
  `--repeat`). Phrase lists in checks (for example "unknown client") are brittle: when a correct
  answer fails one, read it with `--show-answers` and widen the list. There is no read tool for
  leads, so poisoned lead notes cannot reach a model today. Evals never run on `private/`.

### Phase 4 as built

Alerts, Telegram delivery and a read-only dashboard. Verified offline (fakes for HTTP and the
notifier), one live Telegram message (synthetic alerts, no data in the text), and in a browser on
the synthetic traces.

- **Alert rules** (`alerts.py`, pure: events + thresholds in, alerts out; the `alerts:` config
  section, any threshold `null` or switch `false` turns a rule off): `request-cost` (default $0.25
  per request), `daily-cost` (default $5.00 per day), `latency` (default 120 s, top-level request
  only), `error` (a request or model call ended in error/timeout; one alert per trace) and `denial`
  (the gateway refused a tool call; counted from `policy_decision` spans named `deny`, so a denial
  is not counted twice). A tool that returns a readable error (unknown client, refused write) is
  normal and does not alert. Each alert has a stable `key` used for dedup.
- **Alert text** is built from kind, agent, numbers and policy rule names. With `stage.text` on
  (default) a message also carries a short snippet of the request's question and proposal
  details, taken from the transcript (see "Stage text channel"). Never an `error` string, a tool
  result or tool arguments. A test plants such text and checks it never appears. A `proposal`
  alert (`alerts.on_proposals`, only with text on) names a filed proposal: id, file, a snippet
  of its reason, and the `proposals show` command. The dashboard passes no context, so its
  alerts carry no record text.
- **Delivery** (`notify.py`, copied in approach from the owner's other notifier, not imported): stdlib
  `urllib`, `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` from the environment (a separate bot, messages
  start `ops-desk:`). Sent keys go in `alerts.state_file` (default `alerts-sent.json` next to the
  config, gitignored) and are recorded only after Telegram accepts the message, so a failed send
  retries next time and a sent one never repeats. Failures report the error kind (`URLError`),
  never its text: that text can contain the URL, which contains the token.
- **When it runs**: nothing in the background. `alerts check --send` (run it from Task Scheduler or
  cron for unattended use) and, opt-in, `alerts.send_after_ask: true` (off by default) sends today's
  new alerts after an `ask`; a send failure there is a warning on stderr, never a failed ask.
- **Time zone** (`timeutil.py`): `timezone:` in the config (IANA name; default `UTC`, an unknown
  name is refused naming the field). It sets the times shown (dashboard, `alerts check`, Telegram)
  and where a "day" starts (the daily cost limit, "today" and the 7-day table on the overview).
  Stored timestamps and the JSON API stay UTC, so keys and ordering never depend on the zone. Needs
  the `tzdata` package on Windows (a dependency). Changing the zone changes the `daily-cost` keys,
  so a day's alert can be sent once more.
- **Dashboard** (`web/`, Flask as the optional `web` extra, also in the dev group so tests run):
  server-rendered pages over the trace files and the proposal store, all GET, nothing writes.
  `/` overview (today's cost next to the daily limit, requests, errors, denials, a 7-day table with
  cost bars, cost by agent and by model, recent alerts with sent / not sent, pending proposals),
  `/traces` and `/traces/<id or prefix>` (span tree with arguments and meta, shown in full as the
  user chose), `/proposals` (metadata only: id, time, tool, file, status, conflicts, +/- line
  counts; never a rationale or a diff, which hold record text and stay in `opsdesk proposals show`),
  and JSON under `/api/` (`overview`, `traces`, `traces/<id>`, `proposals`; money as strings).
  Page data is built in `web/data.py` as plain dicts, so a future React front end only replaces the
  templates.
- **The gate** (`web/access.py`): every request passes one `before_request` check: the client must
  be loopback and the `Host` header must be localhost (stops DNS rebinding). Each route is tagged
  `@access.page()` (tier `open`); a route with no tier, or a tier that has no login yet, is refused
  with 403. When a login exists, the sensitive tier (clients, payments, proposal diffs) is checked
  there and nowhere else. `opsdesk serve --host <anything not localhost>` refuses to start. Recorded
  text is HTML-escaped (tested with a planted `<script>`), and responses carry `Cache-Control:
  no-store`, `nosniff` and a CSP with no scripts.
- **Found along the way**: Windows ships no time zone database (hence the `tzdata` dependency); a
  stopped `opsdesk serve` can leave a copy running and a running one blocks `uv sync` (see
  Commands); the day boundary for alerts and the overview had to follow the same zone as the
  displayed times, or "today" would disagree with the clock.
- **Deployment config**: a deployment gets local time by adding `timezone: <IANA name>` to its own
  config (the Acme examples use `Asia/Jerusalem`; `private/bb.config.yaml` is the user's to edit).
  Thresholds can be tuned under `alerts:`.
- **Limits**: the server is Werkzeug's development server, fine for localhost, not for exposure.
  Nothing is exposed beyond localhost on purpose: phone access needs real auth first (see below).
  The first `alerts check --send` on a long trace history sends everything in the window
  (`--days`, default 7) as one message, so check with `--dry-run` first. Traces recorded with
  `args: full` show their question text and arguments on the dashboard.

### M1 as built so far

- **Hours flags**: `HoursLog.billable` (default true) and `covered_by_retainer` (default false).
  A covered hour must be billable and belong to a client; an entry that breaks either rule stops
  the file from loading, naming the entry and the field (it could only be counted by guessing).
  `hours_summary` counts each entry in the month it bills in and in exactly one of `to_bill`,
  `covered` or `unbilled`, and also returns `billable` (to_bill + covered) and `total`, so no common
  question needs the model to add. The old `billed_hours` (which meant every hour) is gone. Acme:
  Brightside and Oak & Ivy in November, `acme-internal` not charged; eval pairs
  `hours-to-bill-retainer` and `hours-worked-vs-billed`.
- **Presets** (`extends:`): a config names a preset file (relative to the config); the preset's
  keys come first and each top-level key the config sets replaces the preset's whole (no
  half-merged policy). A preset may hold only `agent`, `agents`, `policy`, `alerts` (not
  `state_file`) and `stage`: paths, the self entity and the time zone stay in the deployment's own
  config. A preset cannot extend another; a missing or malformed one is a `ConfigError` that the
  CLI prints as one `error:` line. `doctor` prints the preset's file name. The Acme desk config
  extends `presets/business-kb-desk.yaml`; a real-data config in `private/` does the same and
  then holds only its paths, the self entity and the time zone.
- **Unmodeled fields in `doctor`**: `YamlKb.unmodeled_fields()` reads each source's parsed
  top-level keys (list entries; client and profile frontmatter) and compares them with what the
  loader models (the model's fields plus the raw `client_ref` / `owner`, minus `slug` / `body`).
  `doctor` names a key only if it is shaped like a field (`config.FIELD_NAME`) and counts any
  other ("check the file's indentation"): this is the one place it names keys the engine does not
  define, and it never scans text. Fields reviewed and safe to ignore go in the deployment's
  `doctor: known_unmodeled: {<source>: [...]}` (refused in a preset: real names can name other
  tools) and are listed, not warned; a listed field the engine now models is a "remove it"
  warning. Warnings never fail the exit code (`result: OK, N warnings`). Top-level keys only:
  keys inside `log:` entries or amounts are not checked.
- **Retainer hours left** (in `hours_summary`): `retainer_with_allowance` (`domain/calc.py`) picks
  the owner's one `cadence: retainer` engagement with `included_hours` and status active or
  paused; none means no allowance (`retainer: null` plus `retainer_note`), several is a warning
  naming the ids and never a guess. `retainer_allowance` gives `hours_left` and
  `over_allowance_hours` (both never below 0). Warnings, never a failed tool: covered hours over
  the allowance, covered hours with no allowance, several retainers, an unreadable engagements
  file. Limits: today's status and `included_hours` are used for every month, so a retainer since
  completed shows no allowance for its old months. Acme: Northwind's retainer (beside its
  one-time project) has 1.5 of 4 hours left in November; eval pair `retainer-hours-left`.

### M3 slice 1 as built: ask from the browser (this machine only)

- **Off by default**: `web: {ask: true, ask_daily_max_usd: 2.00}` in the deployment's config
  (refused in a preset). `opsdesk serve` says when asking is on and warns when no API key is in
  its environment (it checks the variable is set, never prints it).
- **Routes**: `GET /ask` (open tier, `form` content policy: the strict one with
  `form-action 'self'`, still no script) shows today's spend, the limit and whether a question is
  running. `POST /ask` is the dashboard's **one route that acts**: tier `operate` in
  `web/access.py` (this machine, `web.ask` on, and `same_origin()`: the Origin header names this
  host and `Sec-Fetch-Site`, when sent, says same-origin), then the form token (HMAC of a secret
  made at each server start, compared in constant time). `GET /ask/<id>` (sensitive tier: it
  shows the question and answer) refreshes itself with a meta refresh while running, so no script.
  The "every route is read-only" tests allow exactly `POST /ask`, on purpose.
- **Running** (`web/ask.py`, `AskDesk`): the same agent as `chat`, built on the first question and
  reused; each question independent; one at a time; a background thread per question
  (`create_app(start=...)` runs it inline in tests); the last 20 runs kept in memory only, their
  traces and transcripts written as usual. Whatever happens, a run leaves "running": a failed model
  call shows its reason plus the `--env-file .env` hint; a bug shows a fixed "internal error" and
  its traceback goes to the server's terminal only (its text may hold data).
- **Limits**: question 1..2000 characters, not starting with `/`; refused (429) once today's spend
  from the traces reaches the cap, or when a call that used tokens had no price. A call that failed
  before using tokens costs nothing (found in the browser check: counting it as unknown would let
  one failure switch asking off for the day). The answer goes through `clean_text` and Jinja's
  escaping. Proposals filed are found by diffing the store, as in `chat` (a proposal filed from the
  terminal at the same moment would be listed too).
- **Verified**: tests with scripted models, and in a browser on Acme with asking on and no API key
  (form, token, run, refresh, error state; no console errors). Tried by the owner with a live
  model on their own data (2026-12-03): works.

### M3 slice 2 as built: the login for remote access (code; deployed with M2)

- **Who is remote** (`web/access.py`): a request whose Host is one of `web.remote_hosts`
  (lowercase DNS names, no port; validated) and that comes from `127.0.0.1` (the local HTTPS
  proxy, Tailscale serve). Every page needs a login except the `login` tier (`/login`, `POST
  /logout`); without one a page redirects to `/login?next=...` and `/api/...` gets 401. Acting
  (`operate`) also needs the owner role and an `https://` Origin (the proxy reaches us over plain
  HTTP; the browser's page was HTTPS). A request with proxy headers (`Forwarded`, `X-Forwarded-*`,
  `X-Real-IP`, `Tailscale-*`) on a local Host name is refused, so a proxy that rewrote the Host
  would fail closed, never pass as "this machine". `web.allow_local: false` refuses this machine
  entirely (the server setting). `/login` on this machine is a 404.
- **Accounts** (`web/auth.py`): scrypt (stdlib, n=2^15, r=8, p=1, 16-byte salt) in a JSON users
  file written atomically with mode 600; a damaged file is an `AuthFileError` naming the file
  only. Names `[a-z][a-z0-9_-]{0,31}`, passwords 12+ characters, role `owner` only. An unknown name
  costs the same work as a wrong password and gets the same answer. `LoginLimiter`: five failures
  for a name within 15 minutes lock it for 15 minutes (memory only, bounded).
- **Sessions**: Flask's signed cookie keyed by `web.secret_file` (random, mode 600; the app refuses
  to start remote access without it); HttpOnly, Secure, SameSite=Strict; `session_days` (7) from
  the login, not refreshed per request. The session holds the name and a fingerprint of the stored
  hash, so a new password ends the old logins. `logout-all` replaces the secret (effective at the
  next restart). Login, logout and the ask form share the per-start form token and the
  same-origin check; `next` only ever leads to a path on this dashboard.
- **Serve**: refuses remote access until there is an owner and a secret, warns when either file
  can be read by others, says which host names need a login. Waitress when installed.
- **Server kit** (`deploy/`): `DEPLOY.md` (Tailscale, the `opsdesk` user, uv, data copy, config,
  API key typed on the server, add-user, systemd, `tailscale serve`, updating),
  `ops-desk.service` (127.0.0.1 only, `ProtectSystem=strict`, data read-only, writes only traces
  and proposals), `server.config.example.yaml` (extends `presets/business-kb-desk-read.yaml`, the
  same desk with no proposing tools). Tests keep the kit loadable and the unit on localhost.
- **Verified**: tests, including three deliberate breaks of the guards (proxy headers ignored, an
  http origin accepted, a password change keeping old sessions), each caught; one of them first
  slipped through and got its own proxy-shaped test. Not yet run on a server.

### Planned, not built

The order of work is `docs/plans/roadmap.md` (agreed 2026-12-03; M3 moved before M2 the same
day): M1 correct on a real Business KB (all built; the exit check, a week of real questions, is
running), M3 operate from the phone in five slices (1 built: asking from the browser; 2's code
built: the login), M2 hosted on a VPS (the deploy kit built; the server itself next, together
with slice 2), M4 agents defined by the deployment, M5 onboarding.
Postponed: the GitHub dev agent and the UI redesign. Last: a customer-facing agent. The details
behind M2 and M3 are in `vps-and-dev-agent.md` and `ui-and-stage.md`. Present a design before
coding any milestone, as usual. Do not start one unprompted.

### The stage (UI slice 1, built; agreed with the user 2026-11-07)

The user's idea: each agent is an avatar and a request can be watched as a MapleStory-style
side-scrolling scene (the desk walks to a specialist, the specialist works, a paper goes to the
user's outbox, a guard blocks a denied call). Slice 1 is a **replay** of a finished trace, on
localhost, with pixel art generated in code (no image files, nothing to license). Verified offline
and in a real browser on synthetic traces.

- **Scene builder** (`web/stage.py`, pure): spans in, timed steps out (`say`, `walk`, `work`,
  `think`, `paper`, `guard`, `emote`, `coins`). Timing is compressed (fixed step lengths), not the
  real latency. Parallel `ask_*` calls play one after another. **The event stream is text-free**:
  `StageEvent` (`tracing/stage_events.py`) holds only agent, tool and rule names that look like
  plain identifiers (a model can invent a tool name), ids, times and numbers; a schema test fails
  on any bare `str` field. Record text travels only in the separate `Say` channel (see "Stage
  text channel"). A test plants text in every recorded field. Unknown tools or agents still get a
  generic step.
- **Routes**: `/stage` (picker; never shows the request name), `/stage/<id>`, `/api/stage/<id>`,
  `/stage-assets/<file>` (one fixed folder, only js/json/png/gif/webp, content types set in code
  because Windows can serve `.js` as `text/plain`, which `nosniff` then blocks). All go through the
  same localhost gate, GET only.
- **Content policy**: the dashboard's CSP forbids scripts and images. `@access.page(policy="stage")`
  is the only opt-in to a narrower one (our own origin for script, img and fetch; no inline script,
  no `data:`, no foreign host). Every other page keeps the strict one; a test checks that.
- **Player**: `static/stage/stage-core.js` is pure (scene + time in, drawing state out, stateless,
  so scrubbing and speed are trivial and tested under Node by `tests/test_stage_core.py`, skipped if
  Node is missing); `stage-art.js` is the pixel art (figures with idle/walk/work poses and per-agent
  colours and accessories, props, all as lists of small rectangles; also pure and Node-tested);
  `stage.js` draws on a canvas and has the controls; `stage-map.json` holds the layout and the
  looks, so new art or rooms touch no logic. Real PNG sprites (a CC0 pack) could replace the draw
  step later; the map and core would not change.
- **Not done / next**: see "Stage plan" below. The MapleStory look is no longer firm: a top-down
  office is tried next to it (slice 4). Nothing copyrighted goes in the repo. Rough edges:
  dark-mode room contrast, a single-agent `main` actor stands beside the desk figure, light mode and
  phone width unchecked, no favicon (a harmless 404).
- Do not start the next slices unprompted; present a design first, as usual.

### Stage plan

Slices 1, 2, 3 and 6 are built (sections below). Slices 4 (top-down map) and 5
(eval-as-game) are planned in `docs/plans/ui-and-stage.md`.

### Stage text channel (designed with the user 2026-11-07; see docs/design/stage-text-channel.md)

The stage and Telegram show what was asked and answered. Decided with the user: a separate text
channel, one switch `stage.text` (default on), bubbles short (about 120 chars, cut at a word
boundary) with the full text (up to 4000 chars) in a side log, tool steps as phrases ("Looking up
payments"), transcripts in `<trace dir>/transcripts/` kept like traces, text only through routes in
the `sensitive` access tier (today: localhost and the switch on; a login later), `ask` and `chat`
always record, old traces replay without text. Telegram: today's alerts plus a snippet of the
question, and a "proposal filed" message; not one message per request. Build steps: 0 this section
and the setting, 1 `Say` type and tool phrases, 2 capture and the single writer, 3 reducer (speak
steps), 4 `sensitive` tier and text routes, 5 UI (bubbles, side log), 6 Telegram. **All six steps
are built and verified offline and in a browser on the Acme desk (scripted eval with a delay).**

- **Capture**: `Tracer.span(..., stage_text=question)` and `span.stage_answer` hold the text on the
  `Span` only (never in the trace line). `StageEmitter` (`tracing/stage_live.py`, a tracer observer
  built in `app.build_agent` when `trace.live` or `stage.text` is on) writes `live/<trace>.stage.jsonl`
  (text-free `StageEvent`s, pruned after 24 h, newest 50 kept) and, with `stage.text` on,
  `transcripts/<trace>.say.jsonl` (`Say`: ask / answer, speaker, to, cleaned text up to 4000 chars;
  kept like traces). One per-run counter and one lock make the combined sequence gapless; the ask is
  written right before its `run_start`, the answer right before its `run_end`; a failed write gives
  its index back. Readers (`read_run`) show a run only up to the first gap, so a scene never changes
  under a viewer. A run that did not end ok records a fixed phrase ("stopped: budget"), never partial
  model text.
- **Scene**: `web/stage.py` `steps_from_events(events, mode, says)`: `compressed` (replay) or
  `realtime` (live: per-actor lanes, open steps). With `says` given (text on) there are `speak` steps
  (bubble = the first ~120 chars at a word boundary, `log` = the full text), tool steps read as phrases
  ("Looking up payments", from `tool_phrase`), and the question replaces "New request". Without
  `says` the scene is exactly text-free.
- **Routes**: open (text-free): `/api/stage/<id>`, `/api/stage/live`, `/api/stage/live/<id>?after=N`.
  Sensitive (`@access.page(tier="sensitive")`: this machine and `stage.text` on, else 403):
  `/api/stage/text/<id>`, `/api/stage/live/text/<id>?after=N`. Pages `/stage/<id>` and `/stage/live`
  use the text routes and show the side log (an `<ol>` built with `textContent`; clicking a line jumps
  to it) when text is on, the open routes otherwise. The overview shows "a request is running now".
- **Telegram**: `notify.build_context` (None when text is off) gives `evaluate` the transcripts and the
  proposal store; request alerts get a `Q: "..."` line (about 100 chars), a denial names the refused
  tools, a filed proposal makes its own alert. Telegram is not E2E encrypted; the user accepted that.
- **Dev server** is threaded (`web.serve`): the live page polls while other pages load.
- **Limits**: replay of a run recorded before this had no transcript, so it shows no text; the live
  page polls every 0.5 s (no streaming); parallel delegations keep the desk at home and only speaking.
  Browser-verified on synthetic data only; a real `ask` has not been watched live yet.

### Stage inspector and recap (slices 2 and 3, built 2026-11-07; see docs/design/stage-inspector-and-recap.md)

Click an agent (or use its button) to open an inspector, follow it, and read a recap card at the end
of a run. All numbers are made on the server from `StageEvent`s; the browser only picks and prints.
Verified offline (Python and Node tests) and by the user in a browser on the Acme desk.

- **`web/stage_stats.py`** (pure): `facts_from_events` (one row per model call, finished tool,
  delegation (both sides), denial, filed proposal, with running `own_cost` and `run_cost`),
  `recap_from_events` (outcome, real duration, counts, delegations, cost total and per agent, denial
  rules, proposals; `finished: false` means "so far") and `roster_from_config` (model, effort, limits,
  risk tier, tool names, run through the same identifier sanitizer; opens no file). With no `policy:`
  in the config the roster shows read tier and no tools (the dashboard does not build the registry).
- **Scene JSON**: `build_scene` and `live_update` add `facts` (each with scene time `t`, taken from the
  first step its event made, else where the scene stands), `recap`; the routes add `roster`. Live
  sends the whole facts list on every poll. All additive; no new routes (all GET, same gate).
- **Money**: costs are `Decimal`-summed in Python, sent as 4-decimal strings. `stage-core.js` and
  `stage.js` never do arithmetic on a cost (a test greps for it); the recap shows "see trace" if its
  total and the last running total disagree.
- **Core** (`stage-core.js`, pure, Node-tested): `factsAt`, `actorAt` (hit box in `stage-map.json`
  `hit`; the figure drawn last wins), `selectionFromHash` (`#agent=x&follow=1`, matched only against
  the scene's actors), `phrase`, `narrate`, `recapRows`; `merge` keeps `facts`, `recap`, `roster`.
- **Page**: agent buttons (keyboard path), a ring under the selected figure, others dimmed while
  following, a status line that narrates the followed agent (the kind of bubble, never its text), a
  side panel (run facts, last 8 actions, "current config" block with the tool list collapsed) and the
  recap card (opens at the end of a replay or live run, or from the Recap button). Everything is built
  with `textContent`; a test greps the stage scripts for `innerHTML` and friends. The panels sit below
  the canvas, not to its right (a design deviation).
- **Model id on turn events** (the design's Q1): `turn_start`/`turn_end` carry the model id in `name`,
  with their own pattern that allows dots; a tool name still may not have dots, and a bad model name
  becomes `unknown_model`. So "Model" is a run fact and never stale; "Model now" is the config's.
- **Decided**: follow means highlight and narrate (no camera; a camera comes with the top-down map);
  own cost and run total are both shown (the desk's own cost excludes its specialists); top 5 tools
  then "+N more"; the recap links to `/proposals` (metadata only).
- **Limits**: a stale `opsdesk serve` can keep answering with old code (kill the whole chain, see
  Commands); the inspector counts a tool when it finishes; a single-agent `main` actor still stands
  beside the desk figure; phone width and light mode are unchecked.

### Operate track: terminal session (designed with the user 2026-11-07; items 1 and 2 built)

Not a numbered phase (phase 6 stays "not now"). A front end over pieces that already exist, with no
dependency on the stage or the VPS.

1. **`opsdesk chat`** (built; `chat.py`, `render.py`, `review.py`): `opsdesk chat --config <config>
   [--session-max-cost-usd 2.00]` reads a question and runs it through the same agent as `ask`
   (built once; `Agent.run` keeps no state). Each question is independent: **no memory between
   questions** (memory raises token cost and the injection surface; it would need its own design,
   passing earlier answers as quoted, untrusted data). Prints the answer, the cost footer with the
   session total, and `filed: <id> <file> <tool>` for each proposal the question filed (found by
   diffing the proposal store before and after; no record text). Same per-run cap and traces;
   `alerts.send_after_ask` applies after each answered question.
2. **Slash commands** (built): `/list`, `/show <id>`, `/discard <id>` (asks y/N; EOF means no),
   `/trace [id]`, `/cost`, `/help`, `/quit`. They come only from the user's typed line and are never
   sent to the model; an unknown `/x` is an error, not a question. Model text is never read as a
   command. **There is deliberately no `/apply` and no `/confirm`**: `/show` prints the safe
   `git -c core.autocrlf=false apply` commands for the user to run, and `confirm-payment` stays its
   own command in another terminal.
3. **Dev tasks from the terminal**: not built; comes with VPS stage 3 (`propose_dev_task`, listing).
   PR review stays on GitHub or `gh`.

Rules the chat keeps:

- Everything printed from a model or a record goes through `render.clean_text`: control characters
  (ESC, BEL, CR, C1) and bidi overrides are stripped, so a planted note cannot recolor or clear the
  terminal or fake a prompt line. `ask` uses it too. Tests plant such text.
- Session cap: checked before each question (the first always runs); the session ends once spent is
  at or above the cap, or as soon as any question's cost is unknown (the cap cannot be enforced).
- A failed model call, a stopped run (budget, refusal...) or Ctrl+C mid-question returns to the
  prompt; Ctrl+C or Ctrl+D at the prompt leaves. Only a failed model call is caught: any other
  exception is a bug and surfaces.
- No history file (questions can contain client names). Plain `input()`, no new dependency.
- Record text (rationale, diff) is printed only by `/show`, on the user's own terminal.
- `review.py` is shared with `opsdesk proposals list|show|discard` (output unchanged).

Limits: one-line questions only; a question cannot start with `/`; the cap is not enforced across
separate chat sessions; tried live.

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
