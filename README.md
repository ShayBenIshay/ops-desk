# ops-desk

A small multi-agent "back-office desk" built on the plain Claude API, to practice and demonstrate:

- a hand-written tool-calling loop and tool registry
- multi-agent orchestration (orchestrator + specialist agents)
- safe agent actions: per-agent tool allowlists, risk tiers, human approval
- observability: a trace per request, with latency, tokens and cost per model/tool call

The engine is business-agnostic. A deployment supplies its own data adapter, config and policy.
`examples/acme-agency/` is a fully synthetic deployment.

Status: phase 1 (tool layer, single agent, tracing) in progress.
