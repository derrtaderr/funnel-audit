---
date: 2026-12-24
status: draft
phase: flow
---

```yaml
goal: people who asked for a demo end up on the deal they belong on in Salesforce
user: a RevOps or marketing ops person who has just run the leak report
phase: flow
critical_assumption: a person will read the plan and approve rows instead of asking for it to run by itself
decision: plan, approve in a spreadsheet, apply, read back, undo
hard_gate: nothing is written without a yes in the approve column
success_window: the first apply ends with at least one verified row, and the next report shows it if it was a demo request
```

# Flow: from a list of missed demo requests to a corrected deal

## Entry

- The report says "Hand-raisers left off a live deal" is more than zero and has written `hand_raisers_off_deal.csv`.
- Or a stranger runs `python3 demo.py` from a clean clone, with no account.

## Happy path

1. Set `SF_INSTANCE_URL` and `SF_ACCESS_TOKEN`.
2. `export`, then the report with `--fix-lists`. This is the "before".
3. `plan`. It prints how many are proposed, need a person, or are skipped.
4. Open `plan.csv`, read the `why` column, type `yes`, save.
5. `apply`. Contacts are attached. Conversions are listed.
6. `apply --convert-leads`, if the person accepts that those are final.
7. `export` and the report again. Section 6 has moved by the demo requests that were put on a deal. Other stranded
   leads show up as a lower section 4 instead.

## States

| State | What the person sees |
|---|---|
| Nobody to fix | "Nobody in these lists, so there is nothing to approve." |
| Nothing approved | "No rows are approved, so nothing was written." |
| Written | "attached and verified" or "converted and verified" |
| Found | The write got no clear answer, but the person is on the deal. Undo will leave an attached one to you |
| Waiting | A conversion without `--convert-leads`, and the flag to add |
| Already done | A second run, or someone fixed it by hand |
| Not done | One plain reason, and the other rows still run |
| Written but not verified | What didn't look right when it was read back |
| Unknown | The write got no clear answer and can't be found. The run stops and says to wait a few minutes |

## Recovery

| What went wrong | Way back |
|---|---|
| Token expired, or request limit used up | The run stops. Fix it, then run the same command again |
| Facts changed since the plan | The row says what changed. Run `plan` again |
| Wrong org, wrong file, damaged id | Refused before anything is written |
| No clear answer to a write | Salesforce is checked. If the change isn't there, wait a few minutes and run `apply` again |
| Someone else's run was left unfinished | Nothing is written. Run it again as that user, or check the deal and use a new undo file |
| Stopped halfway | Run the same command again. The undo record is completed first |
| Undo can't see the deal | Nothing is closed. Run undo again as someone who can, or stop there if the deal was deleted |
| The undo record is damaged | It says how many records can't be read, uses the rest, and exits with 1 |
| The wrong person was attached | `undo`. A person whose write was never confirmed is listed with a link and left for you |
| The wrong lead was converted | Can't be undone. The plan, the flag and the README all say so first |
