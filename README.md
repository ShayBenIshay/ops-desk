# ops-desk

An open-source platform for operating agents, built on the plain Claude API with no agent
framework. A **desk agent** is the single point of contact: it takes your request and delegates the
work to **specialist agents**, while the platform enforces what each agent may do and tracks what it
costs.

- **Orchestration**: the desk delegates to specialists (today finance and planner), each with its
  own model, budget and tools, through a hand-written tool registry and agent loop.
- **Permissions and restrictions**: a policy gateway with per-agent tool allowlists and risk tiers,
  and a rule that agents never write to your data. They file *proposals* (diffs) and you apply them
  yourself.
- **Cost tracking and observability**: a trace per request with latency, tokens and cost, cost
  caps, alerts, and a dashboard.
- **A UI to watch the agents**: a "stage" that replays or live-watches a request as a small
  pixel-art scene. Interacting with the agents from the UI is on the [roadmap](docs/plans/roadmap.md).

The engine is business-agnostic. A *deployment* supplies the data, config and policy.
[`examples/acme-agency/`](examples/acme-agency/) is a fully synthetic deployment (made-up clients,
payments, tasks and hours) that you can run end to end.

## What it works on: a Business KB

A "Business KB" is a plain folder of YAML and Markdown files that describe a small service business:
client profiles, engagements, hours, payments, tasks, leads and reminders. There is no database. The
files are the source of truth, they live in git, and you edit them by hand. ops-desk reads them
(`src/opsdesk/adapters/yaml_kb/`) and answers questions such as "what does this client owe us for
October?" or "which tasks are blocked?".

## How a request flows

```
you ──question──▶ desk agent (cheap model, no data tools)
                     │ ask_finance / ask_planner
                     ▼
              specialist agents (read tools, one owns each writable file)
                     │ every tool call passes the PolicyGateway (deny by default)
                     ▼
              read tools ─ or ─ propose_* tools ──▶ diff + patch in a proposals folder
                                                     (you review and apply it; nothing is written for you)
```

Key rules the code enforces, and tests prove:

- **The gateway checks every call at execute time**, not just in the tool list the model sees. The
  `execute` tier is hard-denied.
- **Writes are proposals.** Changes are built from small structured arguments, checked by the real
  loader and by change-level rules (for example, an agent can never record money as received), and
  filed as a diff outside the data folder. There is deliberately no "apply" command.
- **Money is `Decimal` plus currency**, never float. Figures come from tools, not model arithmetic.
- **Prompt-injection tests**: a scripted "fooled" model does everything planted text tells it to; the
  data must stay byte-identical and every forbidden call must be refused.
- **Error messages name fields and reasons, never data values.**

## Screenshots

All from the synthetic Acme deployment.

**The stage** replays (or live-watches) a request as a small scene. Click an agent to inspect it:
its calls, cost so far, denials and configured limits.

![The stage with the finance agent's inspector open](docs/images/stage-inspector.png)

**The recap card** at the end of a run. Every number is computed from the trace, never from model text.

![Recap card with cost per agent and delegations](docs/images/stage-recap.png)

**The dashboard** shows cost, errors and denials over the last 7 days, cost by agent and model, and alerts.

![Dashboard overview](docs/images/dashboard.png)

## Quick start

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra web
uv run pytest -q                      # offline tests, no API key needed

# ask the synthetic Acme desk (needs ANTHROPIC_API_KEY, e.g. in a .env file)
uv run --env-file .env opsdesk ask \
  --config examples/acme-agency/ops-desk.desk.config.yaml --trace \
  "What does Lakeside Yoga owe us?"

uv run --env-file .env opsdesk chat --config examples/acme-agency/ops-desk.desk.config.yaml
uv run opsdesk trace list --config examples/acme-agency/ops-desk.desk.config.yaml
uv run opsdesk serve --config examples/acme-agency/ops-desk.desk.config.yaml   # http://127.0.0.1:8765
```

Evals run free with scripted models; `--live` uses the real model (a few cents, capped):

```bash
uv run opsdesk eval --config examples/acme-agency/ops-desk.desk.config.yaml
```

## Features

| Area | What you get |
| --- | --- |
| Agents | Desk + finance + planner, each with its own model, budget and tool allowlist |
| Safety | Policy gateway, risk tiers, proposals instead of writes, change rules, terminal-safe output |
| Tracing | Spans for every model and tool call, with latency, tokens and cost; per-request and daily cost caps |
| Alerts | Cost, latency, error and denial alerts; optional Telegram delivery |
| Dashboard | Localhost-only Flask pages over traces and proposal metadata; read-only unless you switch on asking the desk from the browser (one question at a time, daily cost cap) |
| Stage | Replay or live view of a request as an animated scene, with an inspector and a recap card |
| Evals | YAML cases with mechanical checks (no model-as-judge), scripted and live twins |
| Chat | A prompt loop with `/list`, `/show`, `/discard`, `/trace`, `/cost` for reviewing proposals |

## Project layout

```
src/opsdesk/   engine: domain, adapters, tools, gateway, proposals, agents, tracing, alerts, web
presets/       shared setups a config pulls in with `extends:` (the Business KB desk, and a read-only one)
deploy/        running it on a server, reached from your devices over a private network with a login
examples/      acme-agency: a synthetic deployment (data, configs, eval cases)
tests/         offline tests, including the injection matrix
docs/design/   design notes for the stage features
docs/plans/    the roadmap (roadmap.md) and the plans behind it: agreed, not built
CLAUDE.md      working notes for the AI assistant that helps build this repo
```

## Security and privacy

Real deployments keep their config and data outside this repo. The dashboard only answers on
localhost. See [SECURITY.md](SECURITY.md) for the trust boundaries and how to report a problem.

## Status

Built: a single agent with tools, policy and proposals, the multi-agent desk, monitoring,
hardening, chat, and the stage. Next, in order: correct answers on real Business KB data, a hosted
deployment, a web page with a login for operating the desk from a phone, agents defined by each
deployment, and onboarding for new businesses. See the [roadmap](docs/plans/roadmap.md).

## License

MIT. See [LICENSE](LICENSE).
