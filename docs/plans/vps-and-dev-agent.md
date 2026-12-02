# Plan: VPS, dev agent, data proposals as PRs

Status: agreed in discussion, nothing built. A design is presented before each stage.

**Where this sits in the [roadmap](roadmap.md) (2026-12-03):** stage 2 (VPS foundation) is
milestone M2. Stage 4 (data proposals as PRs) and the dashboard login from stage 5 are part of M3.
The dev agent, stages 1 and 3 and the dev alerts in stage 5, is **postponed**.

Present a design before coding each stage.
Principle: **agents propose, the owner approves twice** (start of work, merge of the result), and the
dev zone never sees business data.

- **Two zones.** Ops zone = ops-desk + business data (clients, hours, payments, traces) on the VPS,
  reachable only over Tailscale/WireGuard. Dev zone = GitHub-hosted runs on throwaway clones. The
  dev agent gets a task spec (repo, description, acceptance) and never client profiles, rates,
  payments or notes.
- **Dev agent = option A: the Claude Code GitHub Action, not an engine agent.** It lives in each
  repo's workflow file. The engine side is only a desk tool that files the task. An engine-built
  dev agent (needs the `execute` tier, now hard-denied, plus a sandbox) is a possible later swap
  behind the same `ask_dev` tool.
- **Repo opt-in.** The owner chooses the repos. The agent works only where the GitHub App is installed
  and the workflow file exists. Start with 1-2 internal repos (WordPress themes/plugins, PHP API
  server) and add tests to them first. Repos of organisations that are not the owner's are out of scope.
- **Identity**: a GitHub App (bot, per-repo install, short-lived tokens, contents + pull requests +
  issues write, no workflows permission). Data proposals use a **second, separate App** installed
  only on the data repo, so a compromised dev agent cannot touch the data.
- **Repo rules**: ruleset on `main` (PR required, the owner's approval, no bypass, no force-push);
  the bot pushes only to `agent/*` branches and cannot merge or approve; CODEOWNERS covers
  `.github/` so the agent cannot rewrite workflows or its own limits. Beware: a branch pushed to
  the same repo can trigger CI that sees secrets, so use environment protection.
- **Gate 1 = the `agent-approved` label** on an issue (the workflow checks who added it). The desk
  files the issue but never adds the label. **Gate 2** = reviewing and merging the PR.
- **Cost caps per task**: `--max-turns`, `timeout-minutes`, and a separate Anthropic workspace/key
  for the dev agent with a monthly spend limit (the hard dollar ceiling).
- **Data repo (Business KB) hardening**: stays private, never forked, no Pages, Actions disabled
  on it; 2FA/passkeys; secret scanning and push protection; ruleset as above; the proposals App
  can push only `agent/*`; PR bodies carry ids and rule results, not note text; turn off PR email
  notifications for that repo (emails can carry diff text), use mobile push; read-only deploy key
  on the VPS; App private key `chmod 600` and rotated; disk encryption on the owner's machines.
  Remember git history is permanent.
- **Phone path** (decided 2026-12-03): a web page with a login (roadmap M3), from which the owner
  asks the desk and watches the answer; proposals are approved by merging their PR (the GitHub
  mobile app works for that). Telegram stays for alerts only; Telegram triggers are not planned.

Stages (each useful alone; 1 and 2 are independent):

1. **Dev agent on GitHub, no ops-desk code**: Anthropic workspace + key with limit; GitHub App;
   repo ruleset + CODEOWNERS template; workflow template (label trigger, actor check, caps);
   baseline CI and tests for the 1-2 repos (`php -l`, PHPCS, whatever tests exist or are added);
   pilot with one small issue and read the cost.
2. **VPS foundation**: provision and harden (non-root, SSH keys, firewall, Tailscale, auto
   updates); install uv + ops-desk with a `chmod 600` env file; `opsdesk serve` under systemd on
   localhost; read-only data clone with deploy key + cron pull; encrypted off-box backups; `doctor`.
3. **Desk starts dev tasks**: `propose_dev_task` (creates the issue with spec + cap, never labels)
   and read-only `list_dev_tasks`; client-to-repo mapping in the deployment config; allow-listed
   spec fields; policy entries; injection tests and eval cases (a fooled model cannot label, merge
   or reach other repos); task id linked to the trace.
4. **Data proposals become PRs**: publisher pushes `agent/<proposal-id>` from its own clone (never
   from the data checkout, so "the engine never writes to the data folder" still holds) and opens a
   PR after the usual rules and loader checks; proposal statuses follow PR state; `confirm-payment`
   files a PR the same way; tests against a local fake remote; then rewrite the "apply" rules above
   ("merge is the apply").
5. **Monitoring and UI**: dev alerts (workflow failed, task over cap, PR waiting); dashboard login;
   then UI slices. Dev-agent events join the stage through its provider interface (see
   `ui-and-stage.md`); no stage work for it before stage 3.

UI idea to design later: click a client, ask about it ("X wants a new
form on his page, how long?"). The page passes the client as structured context (an id, not text
the model reads); the answer is read-only and can offer "Create dev task". Needs live progress
instead of a spinner, and the login first.
