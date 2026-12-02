# Security

## Reporting a problem

Please do not open a public issue for a security problem. Email **shaybishay@gmail.com** with what
you found and how to reproduce it. This is an open-source project maintained by one person, so
there is no formal response time, but reports are read.

## Trust boundaries

- **The engine never writes to the data folder.** Agents only file proposals (diffs) in a separate
  folder; the owner applies them.
- **Every tool call passes a policy gateway** that denies by default and enforces per-agent
  allowlists and risk tiers when the call runs.
- **The dashboard and stage are localhost only.** Every request must come from loopback with a
  localhost `Host` header, and `serve` refuses to bind to anything else. There is no login yet, so do
  not put it behind a tunnel or reverse proxy.
- **Model and record text is untrusted.** Output printed to a terminal has control characters
  stripped, and pages escape all recorded text.
- **Secrets** (API key, Telegram token) are read from the environment and never written to traces,
  alerts or error messages.

## Out of scope

Real business data and deployment configs are kept outside this repository. Traces and transcripts
contain request text and should be treated as private.
