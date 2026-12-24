# funnel-leak-report

See what your lead funnel hides, using your own CRM exports. One Python file, standard library only, nothing leaves your machine, no API key.

The report only reads. If it finds people who asked for a demo and never made it onto the deal, a [second, separate script](#fix-what-it-found-salesforce) can put them there. That one does connect to Salesforce, and it writes only what you approve.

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

## Fix what it found (Salesforce)

Someone asks for a demo, a rep works the deal, and the person who asked is never attached to it. `fix_deals.py` takes the report's lists and does this:

1. **plan** proposes a deal for each person and says why.
2. You read the plan in a spreadsheet and type `yes` next to the rows you agree with.
3. **apply** writes only those rows, then reads each one back.
4. Run the report again and see the change.

This recovers which leads became revenue. It doesn't win deals.

It is a separate step from the report. `funnel_audit.py` still reads files and sends nothing anywhere. `fix_deals.py` connects to your Salesforce, and only to that.

### See it work without an account

```bash
python3 demo.py
```

This runs the real commands against a small stand-in for Salesforce on your own machine, with seven made-up demo requests:

```text
Hand-raisers on a deal | 1 of 7 (14.3%)
Hand-raisers left off a live deal at their account | 6
...
Plan for Demo Org: 2 proposed, 4 needs a person, 1 skipped.
...
[yes] proposed: Ana Ortiz -> Harbor rollout. The lead's email is the email of a contact on this account.
[yes] proposed: Ben Cole -> Copper routing. The lead's work email matches the account's website.
...
[   ] needs a person: Eli Stone -> Ember seats. Only the company name matches.
...
Ana Ortiz, as contact Ana Ortiz (003000001000007AAA) -> Harbor rollout: attached and verified
Ben Cole -> Copper routing: converted and verified
Cleo Hart -> Ridge clinics: converted and verified
...
Hand-raisers on a deal | 4 of 7 (57.1%)
Hand-raisers left off a live deal at their account | 3
```

The files it makes are in `demo-out/`. To try each command by hand, run `python3 fake_salesforce.py`, paste the two lines it prints into a second terminal, and follow the steps below from "Pull your data".

### Run it on your Salesforce

Try a sandbox first.

**What has been tried so far.** On 2026-12-24 the script was run on a Salesforce developer account with made-up records: 14 accounts, 15 deals and 11 leads. In that run:

- five people were put on the right deals: one existing contact, and four converted leads, one of them on a deal that was already won
- no deal or account was created, and the only thing the script changed on a deal was a blank lead source
- it refused two deals approved for one person, and a row whose deal amount had changed since the plan
- a match that rested only on a colleague's email domain was left for a person to decide
- a second run wrote nothing
- undo took off the attached contact and listed the four conversions

Slow and failed answers from Salesforce have been tested only on the stand-in. **It has not been run on a real company's Salesforce.**

**Set the address and a token.** With the [Salesforce CLI](https://developer.salesforce.com/tools/salesforcecli), `sf org display --target-org YOU` shows the instance URL and `sf org auth show-access-token --target-org YOU` shows the token. The token expires after a while; get a new one when the script says so.

```bash
export SF_INSTANCE_URL=https://yourcompany.my.salesforce.com
export SF_ACCESS_TOKEN=...
```

The script never prints or saves the token. Your user needs API access, and edit access to deals and contacts. Converting leads also needs the Convert Leads permission.

**Pull your data and run the report.** This replaces the four manual exports.

```bash
python3 fix_deals.py export --out export/
python3 funnel_audit.py --leads export/leads.csv --opps export/opportunities.csv \
  --roles export/contact_roles.csv --contacts export/contacts.csv \
  --out before.md --fix-lists fixes/
```

**Make the plan.** Nothing is written to Salesforce here.

```bash
python3 fix_deals.py plan --from fixes/hand_raisers_off_deal.csv fixes/stranded_leads.csv --out plan.csv
```

**Read it and approve.** Open `plan.csv`, type `yes` in the `approve` column of the rows you want, and save it as CSV.

A spreadsheet can turn a deal name like "Mar 2026" into a date as soon as it opens the file. `apply` then refuses the row, because the name no longer matches Salesforce, and planning again doesn't help. Set that column to text and type the name in again, or type the `yes` in a text editor instead of a spreadsheet.

| Status | Meaning |
|---|---|
| proposed | The lead's email is already a contact's on the account, or the email domain is the account's website |
| needs a person | Only the company name matches, the email domain matches a contact but not the account's website, the contact with the lead's email has another name, there is more than one live deal, another account looks the same, the person is a contact somewhere else, or someone with the same name is on the deal or the account, or someone on the deal has the same last name or can't be read by your user. You can still approve it |
| skipped | Already on a deal, already converted, or the lead or deal is gone or lost. Can't be approved |

The `on_deal` column lists the people already on the deal, with their emails. After ten it says how many more there are. If that list has changed by the time you run `apply`, other than by rows you approved in the same plan, the row is refused and you plan again.

The `action` column says what will happen. `attach` puts an existing contact on the deal, and can be undone. `convert` turns the lead into a contact on the deal that already exists, and **can't be undone in Salesforce**. If the deal's lead source is blank, converting fills it from the lead. That also happens on deals that are already won, so reports by lead source for past months can change. The `side_effects` column says so on each row.

People are matched by email, so a contact with the same name and another email, or none, goes to a person: the `why` column names that contact and says whether it's already on the deal. Names are compared as typed, so a nickname, a changed surname, another spelling or a typo under another email is not caught, and the `on_deal` list is there for you to check for them.

If a lead and a contact have the same email, the contact is attached and the lead is left as it is, so you don't get the same person twice. If their names differ, as with a shared address like info@, the `why` column names the contact and the row goes to a person. If one person has two leads for the same deal, the `why` column says so on both rows, and you approve one of them.

**Apply it.**

```bash
python3 fix_deals.py apply plan.csv
python3 fix_deals.py apply plan.csv --convert-leads
```

The first line attaches contacts and lists the conversions without running them. Add `--convert-leads` when you want those too. Running either again writes nothing new.

**See the change.** Run `export` and the report again, with `--out after.md`, and compare section 6. It counts demo requests only. A stranded lead that never asked for a demo lowers section 4 instead.

**Undo it.**

```bash
python3 fix_deals.py undo undo.jsonl
```

This takes off the people it attached. Conversions are listed, not reversed. It removes only contact roles that Salesforce confirmed this tool created, and only if nobody has given them a role name or made them primary since. If the answer to a write got lost, someone may have added that person by hand, so the row says `LEFT FOR YOU` with a link to the deal, and you decide.

| Option for `apply` | What it does |
|---|---|
| `--convert-leads` | Also run the approved conversions |
| `--converted-status NAME` | The lead status to use. Without it, your org's first converted status is used |
| `--undo-file FILE` | Where to keep the undo record. Without it, `undo.jsonl` next to the plan |

### What it won't do

- Create a deal, or change a deal's owner, stage or amount. It checks those three after each write, and tells you if automation in your org changed one.
- Write a row whose facts changed since the plan. It says what changed, and you plan again.
- Use a plan or an undo record from another Salesforce org.
- Send notification emails for a conversion. Automation in your own org can still send its own.
- Attach someone who was already converted without the deal. It gives you the contact's id, and you add it by hand.

If it stops halfway, run the same command again. It keeps a record on disk before each write and checks Salesforce for anything unfinished before it writes more. If any row fails, the others still run and the exit code is 1.

If Salesforce gives no clear answer to a write and the change can't be found, the row says `UNKNOWN` and the run stops, because the write can still finish late. Wait a few minutes and run the same command again. It won't write anything until 10 minutes have passed or it finds the change. Keep using the same undo record, which the message names in full. If you move the plan or make it again in another folder, add `--undo-file` with that name. A new undo record knows nothing about the open write, so the person could be put on the deal twice.

### Using HubSpot?

The fix step is for Salesforce only. In HubSpot, [a workflow can create the deal](https://knowledge.hubspot.com/workflows/how-can-i-create-deals-with-a-workflow) when a demo meeting is booked, on Professional and Enterprise plans.

## Reading the result

- **Section 2 or 4 is large:** fix the data before arguing about MQLs. When the first meeting is booked, convert the lead and create the opportunity with that person attached, in a stage that doesn't count as pipeline until the rep qualifies it. The rep then only ever disqualifies and never converts.
- **Section 3's lead rate is far below the opportunity rate:** your funnel is mostly measuring how many people are on each deal. Report the account and opportunity rates next to it.
- **Track section 6 monthly.** It's the before and after for that fix: more hand-raisers on a deal, fewer left off, fewer days in between.

## Limits

- Stranded-lead matching uses linked company ID first, then email domain, then company name. Company-name matches can pair two different companies with the same name, so the report and fix list say which match each row used. Personal email domains (gmail.com and others) are ignored.
- The list of personal email domains is longer than it was (yahoo.es, gmx.at, cox.net and many others). If you ran the report before, some people it matched by one of those domains may now be matched by company name or not at all, and the number of accounts can change.
- Leads with no activity date can't be checked for stranding. The report counts them so a zero doesn't look like a clean bill of health.
- Amounts in different currencies are added together as if they were one currency.
- "Traced to a lead" means a contact on the won deal had the same email as a lead record. It says nothing about which campaign caused the deal.
- The report reads exports, so it's a snapshot. It doesn't write to your CRM.
- Run one `apply` at a time. Two runs with the same undo file can't overlap, except on Windows. Two runs with different undo files can, and could add one person twice. If both copies have the same email or the same typed name, at least one of the two runs says so and exits with 1. If they differ in both, it can go unnoticed.
- A new undo file doesn't know about a write that is still open in another one. Until that write is settled, use the file that has it.
- Three exit codes of 1 don't clear by themselves. `undo` repeats `LEFT FOR YOU` for a person you decide to keep. `undo` repeats that there is no telling when the deal was deleted, or when you can't see any contact roles. And `apply` repeats that a record can't be read after a line in the undo file was cut off. Once you've checked those deals by hand and nothing says `UNKNOWN`, rename the undo file. The next `apply` starts a new one. Keep the old file, because undoing what it lists still needs it.
- If a write couldn't be checked and someone then takes that person off the deal by hand, `apply` keeps saying the contact role "has never shown". Run `undo`, then `apply`. That `undo` also takes off the others it attached, and `apply` puts back everyone who still has a yes. If `undo` says you can't see any contact roles, look at the deal yourself, then rename the undo file and run `apply`.
- A contact with a similar name who is on the account but not on the deal, such as "A. Lee" for the lead "Ann Lee", isn't flagged. Only the same full name is, so converting can make a second contact there.
- `fix_deals.py` sees only what your Salesforce user can see. If a contact is hidden from you, it can't warn you about a duplicate.

## Tests

```bash
python3 -m unittest
```

No network and no key. The tests for the fix step run against `fake_salesforce.py` on your own machine.

Written alongside the derr.ai post *The next MQL is already on your dashboard*. MIT licensed.
