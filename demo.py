#!/usr/bin/env python3
"""See fix_deals.py work from start to end without a Salesforce account.

    python3 demo.py

It starts a small stand-in for Salesforce on this machine, fills it with made-up companies, and runs the real
commands against it. The files it makes are in demo-out/ for you to open.
"""
import contextlib
import csv
import io
import os
import re
import shlex
import sys
from unittest import mock

import fake_salesforce
import fix_deals
import funnel_audit

OUT = "demo-out"
LISTS = [f"{OUT}/fixes/hand_raisers_off_deal.csv", f"{OUT}/fixes/stranded_leads.csv"]


def run(module, *argv, show=True):
    """Print a command, then run it."""
    print(f"\n$ python3 {module.__name__}.py {shlex.join(argv)}")
    if not show:
        with contextlib.redirect_stdout(io.StringIO()):
            return module.main(argv)
    return module.main(argv)


def measure(when):
    """Pull the data again, run the report, and show the two numbers this is about."""
    print(f"\n--- {when} ---")
    run(fix_deals, "export", "--out", OUT)
    run(funnel_audit, "--leads", f"{OUT}/leads.csv", "--opps", f"{OUT}/opportunities.csv", "--roles", f"{OUT}/contact_roles.csv",
        "--contacts", f"{OUT}/contacts.csv", "--today", "2026-12-18", "--out", f"{OUT}/report.md", "--fix-lists", f"{OUT}/fixes",
        show=False)
    with open(f"{OUT}/report.md", encoding="utf-8") as f:
        for line in re.findall(r"\| (Hand-raisers (?:on a deal|left off) ?.*) \|", f.read()):
            print(line)


def approve(names):
    """What a person does in a spreadsheet: type yes next to the rows they agree with."""
    with open(f"{OUT}/plan.csv", newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    print("\n--- a person reads the plan and types yes (the demo does it here) ---")
    for r in rows:
        r["approve"] = "yes" if (r["lead_name"], r["deal_name"]) in names else ""
        print(f"[{r['approve']:3}] {r['status']}: {r['lead_name']} -> {r['deal_name']}. {r['why']}")
    with open(f"{OUT}/plan.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main():
    for name in ("plan.csv", "undo.jsonl"):  # left from the last time
        if os.path.exists(f"{OUT}/{name}"):
            os.unlink(f"{OUT}/{name}")
    fake = fake_salesforce.FakeSalesforce(fake_salesforce.demo_org())
    try:
        with mock.patch.dict(os.environ, {"SF_INSTANCE_URL": fake.url, "SF_ACCESS_TOKEN": fake.org.token}):
            measure("before")
            failed = run(fix_deals, "plan", "--from", *LISTS, "--out", f"{OUT}/plan.csv")
            approve({("Ana Ortiz", "Harbor rollout"), ("Ben Cole", "Copper routing"), ("Cleo Hart", "Ridge clinics")})
            failed += run(fix_deals, "apply", f"{OUT}/plan.csv", "--convert-leads")
            measure("after")
            failed += run(fix_deals, "undo", f"{OUT}/undo.jsonl")
            measure("after undo")
    finally:
        fake.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
