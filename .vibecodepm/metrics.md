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

## People put on a deal

Verified rows miss some. A write whose answer was lost, or that a crash cut off, is found later and never gets a
`verified` line. Every write that happened has exactly one `done` line, so count those and take off the undone ones:

```bash
grep -c '"state": "done"' undo.jsonl
grep -c '"state": "undone"' undo.jsonl
```

How many of them were only found by looking, so someone may have added them by hand:

```bash
grep -c '"found": true' undo.jsonl
```

## The number it is meant to move

Section 6 of the report, before and after. Hand-raisers on a deal should rise by the demo requests put on a deal,
and only by those.

Hand-raisers left off a live deal should fall, but it can fall by less. The first person on a deal tells the report
that company's email domain, and it can then find a colleague who was left off too. The same goes for section 4.

It should not be compared with all the people put on a deal. `stranded_leads.csv` also holds leads that never asked
for a demo, such as webinar leads, and section 6 doesn't count them. Putting one of those on a deal lowers section 4
(stranded leads) instead.

It is a measure of what marketing can see, not of deals won.

## What we don't collect

No telemetry. The script talks only to the Salesforce address it is given. We know someone uses it only if they
tell us, for example in an issue. Clones and stars don't show use.

## Instrumentation

| Row | Where | Tested by |
|---|---|---|
| `verified` in the undo record | `apply` | `test_fix_apply.UndoRecordTests` |
| `done`, `undone` and `found` in the undo record | `apply` and `undo` | `test_fix_apply.CrashTests` |
| Counts on the last line of `apply` | `apply` | `test_fix_apply.FailureTests` |
| Section 6 before and after | the report | `test_demo.DemoTests` |
| What a lead that isn't a demo request moves | the report | `test_demo.SuccessMeasureTests` |
