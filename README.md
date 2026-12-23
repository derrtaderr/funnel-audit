# funnel-leak-report

See what your lead funnel hides, using your own CRM exports. One Python file, standard library only, nothing leaves your machine, no API key.

It answers six questions an MQL dashboard can't:

1. **How many people sit on each deal?** A lead funnel counts every one of them as a separate lead and credits the deal to one.
2. **How much won revenue has no contact attached?** In Salesforce and HubSpot, marketing gets credit for a deal only through a contact attached to it. A deal with no contact can never show up in a marketing report.
3. **What does conversion look like counted by leads, by accounts and by opportunities?** Same won deals, three denominators, three very different stories.
4. **Which leads were worked but never converted?** Recent activity, no conversion, and a matching deal created after them. That's the signal marketing never gets back.
5. **How much won revenue can marketing actually trace to a lead?**
6. **What happened to your hand-raisers?** Demo and contact-sales requests: how many reached a deal they're on, how many were left off a live deal at their own account, and the median days from hand-raise to deal. These are the numbers to watch instead of MQLs.

Add `--fix-lists fixes/` and it also writes three CSVs your team can work through: stranded leads with their matching deal, deals with no contact attached (won first), and hand-raisers left off a live deal.

## Try it on sample data (30 seconds)

```bash
git clone https://github.com/derrtaderr/funnel-leak-report && cd funnel-leak-report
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

Salesforce lead reports often filter out converted leads by default. Include them, or sections 3 and 5 undercount.

**HubSpot.** Export contacts with Email, Company Name, Create Date, Last Activity Date (or Last Contacted), Original Source, First Conversion, and the **associated deal and associated company** columns. Export deals with Deal Name, Deal Stage, Amount, Create Date, Is Closed Won, and the **associated company** and **associated contact** columns. HubSpot labels association columns a few different ways; the script finds any column starting "Associated Deal", "Associated Company" or "Associated Contact".

```bash
python3 funnel_audit.py --leads contacts.csv --opps deals.csv --out report.md --fix-lists fixes/
```

Include the associated company IDs on both exports. In a real HubSpot portal loaded with demo records, a contact's free-text Company Name differed from the name on the company record it was linked to. Matching on the linked company ID caught those contacts, and name matching caught none of them.

Report labels (`Lead Source`, `Created Date`) and API names (`LeadSource`, `CreatedDate`) both work. If a required column is missing, the script names it and lists the headers it found.

Options:

| Flag | What it does |
|---|---|
| `--since YYYY-MM-DD` | Only count leads and deals created on or after this date, so both sides of section 3 cover the same period |
| `--activity-days 90` | How recent counts as worked for stranded leads |
| `--hand-raiser "Demo Request\|Contact Sales"` | Regex for your hand-raiser lead sources or form names. If none match, the report lists your most common source values |
| `--fix-lists FOLDER` | Write the three fix-list CSVs |
| `--today YYYY-MM-DD` | Pin the date for repeatable runs |

## Reading the result

- **Section 2 or 4 is large:** fix the data before arguing about MQLs. When the first meeting is booked, convert the lead and create the opportunity with that person attached, in a stage that doesn't count as pipeline until the rep qualifies it. The rep then only ever disqualifies and never converts.
- **Section 3's lead rate is far below the opportunity rate:** your funnel is mostly measuring how many people are on each deal. Report the account and opportunity rates next to it.
- **Track section 6 monthly.** It's the before and after for that fix: more hand-raisers on a deal, fewer left off, fewer days in between.

## Limits

- Stranded-lead matching uses linked company ID first, then email domain, then company name. Company-name matches can pair two different companies with the same name, so the report and fix list say which match each row used. Free email domains (gmail.com and others) are ignored.
- Leads with no activity date can't be checked for stranding. The report counts them so a zero doesn't look like a clean bill of health.
- Amounts in different currencies are added together as if they were one currency.
- "Traced to a lead" means a contact on the won deal had the same email as a lead record. It says nothing about which campaign caused the deal.
- It reads exports, so it's a snapshot. It doesn't write to your CRM.

## Tests

```bash
python3 -m unittest -v
```

Written alongside the derr.ai post *The next MQL is already on your dashboard*. MIT licensed.
