# Case data builder: decisions

Every decision the case data builder depends on: what the owner has decided (with the date),
and what is still open. Companion to [case_data_field_map.md](case_data_field_map.md) (which
field comes from where). Started 2026-11-25. When an open item is decided, move it to
"Decided" with the date and the decider.

## Decided

| # | decision | decided | notes |
|---|---|---|---|
| D1 | Itemization date for the validation notice = **charge-off date** (rule `lifecycle.validation.itemization`) | owner, 2026-11-25 | needs attorney confirmation (rule flag) |
| D2 | Amount on the itemization date and interest / fees / payments since then come from the **client's reported figures** (`accounts.extra_data.itemization`) plus any `account_transactions` after them. If the client reported none, the build **fails**; it never prints `$0.00` by assumption. Amount + interest + fees - payments must equal `accounts.current_balance` | owner, 2026-11-25 | needs attorney confirmation |
| D3 | Validation period end = letter date + 5 business days (no Saturdays, Sundays, legal public holidays) + 30 days; no cushion; no roll-forward when it lands on a weekend (rule `lifecycle.validation.period_end`) | owner, 2026-11-25 | needs attorney confirmation; holiday list is per year in the rule |
| D4 | The notice must be mailed on its letter date. If `mail_notice` runs on a later day (a hold delayed it), it does not mail; the notice is regenerated with a new date | owner, 2026-11-25 | outcome `letter_date_passed` -> `step:generate_notice` |
| D5 | Dates print in the case's jurisdiction time zone (rule `documents.jurisdiction_timezone`, by the consumer's mailing state; OH = America/New_York; unmapped state fails) | owner, 2026-11-25 | needs attorney confirmation |
| D6 | NPF's sample file lacks the account number, original creditor and charge-off figures; real YGC files carry them. **No notes parsing.** Intake will map them when the real layout is supplied (O1). Until then NPF cases fail at `generate_notice`, naming the missing fields | owner, 2026-11-25 | |
| D7 | A template package covers one state. The builder **refuses** a letter for a consumer whose mailing state is not the package's state (L01 is not approved for NY/NJ) | owner, 2026-11-25 | owner answered "disapprove" to using L01 for NY/NJ as is |
| D8 | A template's field list is taken from the **template source** (scan of the template, its layout, partials and block overrides), not from `manifest.json` | owner, 2026-11-25 | manifest fix is O3 |
| D9 | `build_case_data(case_id, template_key, *, as_of)`: the builder never reads the clock; the lifecycle passes the moment the gate let the generate step run (`workflow.now()`, passed as `StepInput.as_of`); a hold that blocks the step does not age the letter date | owner, 2026-11-25 | |
| D10 | Masked account number and how many digits print depend on **client settings** (`account_number_display` in `config/clients/<id>.json`) | owner, 2026-11-25 | values per client are O2 |
| D11 | Account type wording (C01, C19) lives in **client settings** (`account_type_labels`), versioned with the template package | owner, 2026-11-25 | wording is O4 |
| D12 | Names print **exactly as stored** (no title-casing). A consumer name that exactly fills the client's name field (NPF: 43 characters) is treated as cut off: intake FLAGs it (`name_may_be_truncated`) and the builder refuses it | owner, 2026-11-25 | overrides the client's test case 003945353 (CSV says ACCEPT; now FLAG) |
| D13 | Attorney bar number and phone go in the firm settings file (`config/firm.json`, `attorneys` keyed by email). No schema change | owner, 2026-11-25 | not built yet (no court document is buildable) |
| D14 | L01 is stored as `approved`, linked to the approved attorney pre-demand review (approval id on the step result and the `document.generated` event). Every other template starts as `draft` according to its review field; court filings always need a per-document attorney approval | owner, 2026-11-25 | |
| D15 | Co-borrowers: **not decided** until a real placement file shows them (one consumer per case today) | owner, 2026-11-25 | see O6 |
| D16 | Garnishments: **deferred**; no stage needs them yet | owner, 2026-11-25 | see O7 |

## Open

| # | decision needed | who | blocks |
|---|---|---|---|
| O1 | The real YGC layout for each client: positions of the account number (client's and original creditor's), original creditor name and address, charge-off date and balance, interest / fees / payments since charge-off, purchase / bill-of-sale date and seller | owner / client | L01 for every YGC client; chain of title for C01 |
| O2 | `account_number_display` per client: how many digits (Amex 5, others 4?) and the mask (proposed `xxxx` + digits). All 15 client files carry the proposed default now | attorney | correct masking per client |
| O3 | Fix `manifest.json` `fields` to match the templates (`served_document` is listed for 55 templates but only C18 reads it; `defendants` / `party_represented` are listed on every letter but no letter reads them; `claim.principal`, `consumer.name`, `recipient.firm`, `defendants[].attorney_address`, `plaintiff.address`, `cease.remedy`, `claim.interest_from` are read but not listed). A package change: every template gets a new version on the next `make load-templates by=<attorney>` | attorney | nothing (the builder uses the scan) |
| O4 | Account type wording for court filings (`account_type_labels`): proposed credit card, retail credit card, personal loan, auto loan deficiency | attorney | C01, C19 |
| O5 | Attorney confirmation of rules D1-D5 (`needs_attorney_confirmation: true` until then), including the yearly legal-public-holiday list | attorney | production use of L01 |
| O6 | Co-borrowers / second defendant: `accounts.extra_data` list of consumer ids, or a link table (schema change) | owner, when a real file has them | second-borrower notices, C01 with two defendants |
| O7 | Garnishment storage: `court_activities` rows with metadata, or a `garnishments` table (schema change) | owner, when stages 09-10 start | C22-C25, C28, L21, L22 |
| O8 | Where counsel details live (consumer represented by an attorney): proposed `payload.counsel` on the `attorney_representation` event | owner | every letter to a represented consumer (the builder refuses those today) |
| O9 | Received dates for disputes / cease / hardship / complaints: proposed `payload.received_on` on those events (today only the time it was reported) | owner | L02, L04, L05, L14, L15, L17, L18 |
| O10 | Firm rules P7-P20 in the field map (letter signer, mini-Miranda, settlement windows, hardship list, litigation defaults, judgment interest, garnishment defaults) | attorney | the letters and court documents that use them |
| O11 | Gap homes G3-G5, G9-G11, G14, G15, G17 in the field map (all existing columns / package settings) | owner | the templates listed there |
