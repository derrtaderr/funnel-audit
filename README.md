# funnel-audit

See what your lead funnel hides, using your own CRM exports. One Python file, standard library only, nothing leaves your machine, no API key.

It answers five questions an MQL dashboard can't:

1. **How many people sit on each deal?** A lead funnel counts every one of them as a separate lead and credits the deal to one.
2. **How much won revenue has no contact attached?** In Salesforce and HubSpot, marketing gets credit for a deal only through a contact attached to it. A deal with no contact can never show up in a marketing report.
3. **What does conversion look like counted by leads, by accounts and by opportunities?** Same won deals, three denominators, three very different stories.
4. **Which leads were worked but never converted?** Recent activity, no conversion, and a matching deal created after them. That's the signal marketing never gets back.
5. **How much won revenue can marketing actually trace to a lead?**

## Try it on sample data (30 seconds)

```bash
git clone https://github.com/derrtaderr/funnel-audit && cd funnel-audit
python3 make_sample.py
python3 funnel_audit.py --leads sample/leads.csv --opps sample/opportunities.csv \
  --roles sample/contact_roles.csv --contacts sample/contacts.csv --today 2026-12-18
```

The sample is synthetic. Every company, person and number in it is made up.

## Run it on your own CRM

**Salesforce.** Export four reports or Data Loader extracts to CSV:

| File | Fields |
|---|---|
| Leads | Id, Email, Company, IsConverted, ConvertedOpportunityId, LeadSource, CreatedDate, LastActivityDate |
| Opportunities | Id, Account Name, CreatedDate, StageName, IsClosed, IsWon, Amount |
| Opportunity Contact Roles | OpportunityId, ContactId |
| Contacts | Id, Email |

```bash
python3 funnel_audit.py --leads leads.csv --opps opportunities.csv \
  --roles contact_roles.csv --contacts contacts.csv --out report.md
```

**HubSpot.** Export contacts (include Email, Create Date, Last Activity Date, Lifecycle Stage and **Associated Deal IDs**) and deals (Record ID, Deal Stage, Amount, Create Date, Associated Company):

```bash
python3 funnel_audit.py --leads contacts.csv --opps deals.csv --out report.md
```

Report labels (`Lead Source`, `Created Date`) and API names (`LeadSource`, `CreatedDate`) both work. If a required column is missing, the script names it and lists the headers it found.

Options: `--activity-days 90` sets how recent counts as worked. `--today YYYY-MM-DD` pins the date for repeatable runs.

## Reading the result

- **Section 2 or 4 is large:** fix the data before arguing about MQLs. Create the opportunity and attach the person automatically when the first meeting is booked, so a rep only ever disqualifies and never converts.
- **Section 3's lead rate is far below the opportunity rate:** your funnel is mostly measuring how many people are on each deal. Report the account and opportunity rates next to it.
- **Rerun monthly.** Section 4 should trend toward zero once the handoff is automatic.

## Limits

- Stranded-lead matching uses email domain and company name. It will miss some and catch a few false matches, so read the list before acting. Free email domains (gmail.com and others) are ignored.
- "Traced to a lead" means a contact on the won deal had the same email as a lead record. It says nothing about which campaign caused the deal.
- It reads exports, so it's a snapshot. It doesn't write to your CRM.

## Tests

```bash
python3 -m unittest -v
```

Written alongside the derr.ai post *The next MQL is already on your dashboard*. MIT licensed.
