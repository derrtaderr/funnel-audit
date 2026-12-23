#!/usr/bin/env python3
"""Write a synthetic Salesforce-style export to sample/ so you can try funnel-leak-report
before pointing it at your own CRM. Every company, person and number here is made up.

    python3 make_sample.py && python3 funnel_audit.py --leads sample/leads.csv \
        --opps sample/opportunities.csv --roles sample/contact_roles.csv \
        --contacts sample/contacts.csv --today 2026-12-18
"""
import csv
import datetime as dt
import os
import random

R = random.Random(7)
TODAY = dt.date(2026, 12, 18)
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample")
SOURCES = ["Paid Social", "Webinar", "Content Download", "Organic Search", "Event", "Demo Request"]
WORDS = ["North", "Ridge", "Harbor", "Atlas", "Copper", "Summit", "Lumen", "Vector", "Cobalt", "Pine",
         "Granite", "Beacon", "Orbit", "Meridian", "Keystone", "Juniper", "Falcon", "Ember", "Quarry", "Tidal"]
TAILS = ["Systems", "Logistics", "Health", "Analytics", "Software", "Labs", "Industrial", "Partners"]


def day(lo, hi):
    return TODAY - dt.timedelta(days=R.randint(lo, hi))


def main():
    os.makedirs(OUT, exist_ok=True)
    companies = sorted({f"{R.choice(WORDS)} {R.choice(TAILS)}" for _ in range(160)})
    leads, contacts, opps, roles = [], [], [], []
    n = 0
    for ci, co in enumerate(companies):
        dom = co.lower().replace(" ", "") + ".com"
        people = [f"p{k}@{dom}" for k in range(R.randint(2, 6))]
        for e in people:
            n += 1
            created = day(30, 360)
            leads.append({"Id": f"00Q{n:05d}", "Email": e, "Company": co, "LeadSource": R.choice(SOURCES),
                          "CreatedDate": created.isoformat(), "IsConverted": "false",
                          "LastActivityDate": ""})
        if R.random() > 0.38:
            continue  # most accounts never open a deal
        oid = f"006{ci:05d}"
        o_created = day(10, 240)
        state = R.choices(["won", "lost", "open"], [0.3, 0.35, 0.35])[0]
        stage = {"won": "Closed Won", "lost": "Closed Lost", "open": R.choice(["Discovery", "Proposal", "Negotiation"])}[state]
        opps.append({"Id": oid, "Account Name": co, "CreatedDate": o_created.isoformat(), "StageName": stage,
                     "IsClosed": str(state != "open").lower(), "IsWon": str(state == "won").lower(),
                     "Amount": R.choice([18000, 24000, 36000, 48000, 60000, 90000])})
        on_deal = R.sample(people, k=min(len(people), R.randint(1, 4)))
        for e in on_deal:
            lead = next(l for l in leads if l["Email"] == e)
            lead["CreatedDate"] = min(lead["CreatedDate"], (o_created - dt.timedelta(days=5)).isoformat())
            if R.random() < 0.3:
                # The rep never converted this one: it stays a lead, worked but invisible to the deal.
                lead["LastActivityDate"] = day(1, 80).isoformat()
                continue
            lead["IsConverted"] = "true"
            cid = f"003{len(contacts):05d}"
            contacts.append({"Id": cid, "Email": e})
            roles.append({"OpportunityId": oid, "ContactId": cid})
        if R.random() < 0.12:
            roles[:] = [r for r in roles if r["OpportunityId"] != oid]  # deal created with nobody attached

    for name, rows in [("leads", leads), ("contacts", contacts), ("opportunities", opps), ("contact_roles", roles)]:
        with open(os.path.join(OUT, f"{name}.csv"), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    print(f"Wrote {len(leads)} leads, {len(opps)} opportunities, {len(contacts)} contacts, "
          f"{len(roles)} contact roles to {OUT}")


if __name__ == "__main__":
    main()
