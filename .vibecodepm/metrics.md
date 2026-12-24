---
date: 2026-12-24
status: draft
phase: metrics
---

```yaml
goal: people who asked for a demo end up on the deal they belong on in Salesforce
user: a RevOps or marketing ops person who has just run the leak report
phase: metrics
critical_assumption: a person will read the plan and approve rows instead of asking for it to run by itself
decision: measure from files on the person's own machine, with no telemetry
hard_gate: none (open)
success_window: one person outside this project reports a verified row
```

# Metrics

## Activation

The first `apply` that ends with at least one verified row. The undo record holds it, on the person's machine:

```bash
grep -c '"verified": true' undo.jsonl
```

## The number it is meant to move

Section 6 of the report: hand-raisers on a deal, and hand-raisers left off a live deal, before and after. The
change should equal the verified rows. If it doesn't, something is wrong.

It is a measure of what marketing can see, not of deals won.

## What we don't collect

No telemetry. The script talks only to the Salesforce address it is given. We know someone uses it only if they
tell us, for example in an issue. Clones and stars don't show use.

## Instrumentation

| Row | Where | Tested by |
|---|---|---|
| `verified` in the undo record | `apply` | `test_fix_apply.UndoRecordTests` |
| Counts on the last line of `apply` | `apply` | `test_fix_apply.FailureTests` |
| Section 6 before and after | the report | `test_demo.DemoTests` |
