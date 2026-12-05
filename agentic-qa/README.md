# Agent-assisted QA

How I use coding agents (Claude Code-style subagents) in a QA workflow, and where
the human stays in the loop. The definitions in [`agents/`](agents/) are
templates: markdown with a frontmatter block (name, description, tools) and a
body that sets scope and rules. Adapt the tool lists to your agent runtime.

## The rule

**The agent brings evidence, a human decides.** An agent can run tests, read
logs, query data and draft a bug report. It cannot decide that something is a
bug, close a ticket, change test data in a shared environment or approve a
release.

**Reproduce every finding before filing.** A finding reported by an agent is a
lead, not a fact. A human reruns the steps (or the exact query / script the
agent used) and only files the issue once it reproduces.

## Workflow

```
 ticket / change ──► main thread (human + agent)
                        │  splits the work, writes a narrow brief per subagent
          ┌─────────────┼──────────────────┐
          ▼             ▼                  ▼
   e2e-playwright   data-checks      perf-k6-grafana
   (UI flows)       (SQL / dbt)      (load + dashboards)
          │             │                  │
          └──── evidence pack ─────────────┘
                 steps, ids, screenshots, queries, raw numbers
                        │
                        ▼
          human reviews ─► reproduces ─► files / closes / asks for more
```

1. **Brief.** The main thread writes a brief per subagent: goal, environment,
   test data, what is already ruled out, what "done" looks like.
2. **Run in parallel.** Subagents work in isolation (read-only where possible)
   and return an evidence pack, not a verdict.
3. **Review.** The human reads the evidence, not the summary. Anything that
   looks like a defect is reproduced by hand or by rerunning the exact command.
4. **File.** Only reproduced findings go to the tracker, written by the human
   (the agent may draft the text).
5. **Keep it.** Useful checks are promoted into the regular suites
   (Playwright spec, data test, k6 threshold) so the next run does not depend
   on an agent.

## Evidence pack (what every subagent returns)

| Field | Example |
|---|---|
| Scope run | "checkout flow, 3 payment methods, staging" |
| Steps / commands | exact clicks, CLI commands, SQL text |
| Identifiers | order ids, trace ids, run ids, timestamps (UTC) |
| Artifacts | screenshots, HAR/trace files, query output, k6 summary |
| Observed vs expected | one line each, with the source of "expected" |
| Confidence + gaps | what was not checked and why |

## Guardrails

- Least privilege: read-only DB roles, test accounts, non-production targets by
  default. Anything touching production is out of scope unless a human runs it.
- No secrets in prompts or outputs; credentials come from the environment or a
  secret store, never pasted into a brief.
- Agents never write to the issue tracker, merge, deploy or delete data.
- Time-box each run; a stuck agent reports what it tried instead of retrying
  forever.
- Same flaky-test rules as for humans: one failure is not a bug until rerun.

## Files

| File | Role |
|---|---|
| [`agents/e2e-playwright.md`](agents/e2e-playwright.md) | Reproduce UI flows end to end, collect screenshots and traces |
| [`agents/data-checks.md`](agents/data-checks.md) | Data quality checks on warehouse tables and pipelines |
| [`agents/perf-k6-grafana.md`](agents/perf-k6-grafana.md) | Run k6 load scenarios and read the matching Grafana panels |
