# Case data field map (step 1 of the case data builder)

Every field any of the 56 templates reads, where its value comes from, how it prints, and whether
the database can supply it today. Written 2026-11-25 and updated the same day after the owner's
decisions ([case_data_decisions.md](case_data_decisions.md), D1-D16 decided, O1-O11 open).
The builder is `app/documents/case_data.py`; `make case-data-coverage [case=SYN-00002]` shows
per template what it can build and what blocks it.

> **Court documents (2026-11-26):** the sections `court`, `case`, `plaintiff`, `attorney`,
> `claim`, `affiant`, `military.identifiers_used`, `scra_affiant`, `service`, `service_cert` and
> `served_document` are now built (C01, MID01, C02-C06, C18) from the lawsuit and the litigation
> rules. Their current sources are in [litigation.md](litigation.md) d) and decisions D63-D72;
> where a row below still says "nothing writes it yet" or "gap" for those sections, litigation.md
> is the one to trust (e.g. service results are the `service_perfected` /
> `certified_mail_unclaimed` / `service_refused` court activities, not `service_completed`).

**How it was made.** The field list is the union of `manifest.json` `fields` (228 fields) and a
static scan of each template's Jinja source with its layout, partials and block overrides
(the scan finds 2 fields the manifest misses: `cease.remedy`, `claim.interest_from`). 230 fields,
44 sections. "Templates that use it" comes from the scan, i.e. what the template can actually
read. The manifest and the templates disagree in places; see
[Manifest vs templates](#manifest-vs-templates).

## Conventions the builder will follow

* **Money**: `Decimal` from `numeric(18,2)`, printed `$4,662.07` (thousands separators, always two
  decimals). Derived amounts round half-up to the cent. A negative amount fails.
* **Dates**: printed `November 16, 2026`. `date` columns print as stored. `timestamptz` values are
  converted to the case's **jurisdiction time zone** first (rule P1), never printed in UTC.
* **Names and creditor names**: printed exactly as stored (whitespace collapsed, no case change).
  NPF sends upper case (`OMAR D ROMERO`, `NORTHGATE PORTFOLIO FUNDING LLC`) (D12).
* **City/state/ZIP**: `Dayton, OH 45402`; 9-digit ZIPs print `45402-1234`.
* **Required vs not applicable.** Each field is either *required* (missing = the build fails and
  names the field) or has a stated condition under which `''` / `false` / `[]` is the correct
  value (for example `case.number` is `''` when the case has no `lawsuits` row). Nothing else
  may be blank. The schema's "empty means not applicable" is used only under those conditions.
* **Determinism.** `letter.date`, `service_cert.date` and `garnishment.computed_through` depend on
  "when". The builder never calls `now()`: it takes `as_of` from the database (for the
  lifecycle, the moment the gate let the generate step run (`workflow.now()`, passed as `StepInput.as_of`), so a retried activity gets the same
  date): `build_case_data(db, case_id, template_key, *, as_of)` (D9). Firm rules are the ones
  in force at `as_of`, and the PDF's creation date is stamped with `as_of`, so the same data
  gives the same bytes.
* **No AI.** AI-extracted facts (`case_events` `intake.decision` `payload.facts`) are never a
  source. Values found only in the client's free-text notes count as **not stored**.
* **Status** is one of: *available now* · *table exists, nothing writes it yet* ·
  ***not stored (gap)*** (proposed home in [Gaps](#gaps-and-where-they-should-live)) ·
  ***needs firm rule*** (a legal value with no rule yet; proposal in
  [Proposed firm rules](#proposed-firm-rules)) · *drafted (attorney text)* (never built from
  data; the attorney supplies it). Split statuses read "case A / case B".

## Summary

| status | fields |
|---|---|
| available now | 28 |
| available for some cases, not others (split) | 38 |
| needs firm rule | 22 |
| table exists, nothing writes it yet | 72 |
| not stored (gap) | 49 |
| drafted (attorney text) | 21 |

**Buildable today: L01 only** (1 of 56). Every other template needs at least one section that
has no data yet (disputes, settlements, payments, lawsuits, judgments...) or a firm rule
(letter signer P7, mini-Miranda P8). Court documents (C01-C28, MID01-02) need lawsuit data.

## L01 (validation notice) today

L01 reads 34 fields (from the template source; the manifest also lists `defendants`,
`party_represented`, `served_document`, which L01 never reads). `case.number` and `court.name`
are `''` while the case has no lawsuit (they are read only for judgment accounts).

| cases | L01 |
|---|---|
| seed SYN-00001..3 (original creditor) and SYN-00004..6 (debt buyer, synthetic original creditor) | built, PDF |
| NPF 004550699 (OH) from the sample file | refused: `account.creditor_original`, `account.creditor_at_itemization`, `account.last4`, `itemization.*` not stored - a full YGC file carries them (D6, O1). With those facts stored, it builds |
| NPF 003480779, 003945353 and every non-Ohio consumer | refused: outside the Ohio package (D7); 003945353 is also refused for a possibly cut-off name (D12) |
| a consumer represented by an attorney | refused: counsel's details are not stored (O8) |

## Field map by section

### `letter`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `letter.date` | L01–L21, AMX01, AMX02, BOA01, BOA02 | derived: `as_of` (when the gate let the generate step run) as a date in the time zone of rule `documents.jurisdiction_timezone` (by the consumer's mailing state) | date; required | available now |
| `letter.reference` | L01–L22, AMX01, AMX02, BOA01, BOA02 | `cases.case_number` | text; required | available now |
| `letter.attorney_reviewed` | L01–L03, L06–L10, L12–L21, AMX01, AMX02, BOA01, BOA02 | derived: an `approvals` row with status `approved` whose target `agent_tasks` row is in the case's current `agent_plans` row and has `result_refs.approval_rule = lifecycle.approval.pre_demand` (same query as the sign-off gate) | bool; required | available now |
| `letter.signer` | L02–L10, L12–L21, AMX01, AMX02, BOA01, BOA02 | PROPOSED rule P7 `documents.letter.signer` (firm name or the reviewing attorney) | text; required | **needs firm rule** |
| `letter.signer_title` | L02–L10, L12–L21, AMX01, AMX02, BOA01, BOA02 | PROPOSED rule P7 (blank when the firm signs) | text; '' when the firm signs | **needs firm rule** |
| `letter.mini_miranda_full` | L02, L03, L06–L10, L12–L21, AMX01, AMX02, BOA01, BOA02 | PROPOSED rule P8 `documents.letter.mini_miranda` (full vs short statement per letter) | bool; required | **needs firm rule** |

### `recipient`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `recipient.name` | L01–L21, AMX01, AMX02, BOA01, BOA02 | consumer: `consumers.legal_name` (same refusal as consumer.name); represented: counsel's name (gap G2 / O8) - refused until stored | name as stored; required | available now (consumer) / **not stored (gap)** (counsel) |
| `recipient.firm` | L01–L21, AMX01, AMX02, BOA01, BOA02 | '' for the consumer; counsel's firm (gap G2) | text; '' unless is_attorney | available now (consumer) / **not stored (gap)** (counsel) |
| `recipient.address_1` | L01–L21, AMX01, AMX02, BOA01, BOA02 | consumer: `consumers.contact_data.addresses[0].line1`; counsel: gap G2 | text; required | available now (consumer) / **not stored (gap)** (counsel) |
| `recipient.address_2` | L01–L21, AMX01, AMX02, BOA01, BOA02 | `addresses[0].line2` if present, else '' (intake stores street + unit in `line1`) | text; '' allowed | available now |
| `recipient.city_state_zip` | L01–L21, AMX01, AMX02, BOA01, BOA02 | `addresses[0].city/state/zip` | "Dayton, OH 45402" (ZIP+4 as 45402-1234); required | available now (consumer) / **not stored (gap)** (counsel) |
| `recipient.is_attorney` | L01–L21, AMX01, AMX02, BOA01, BOA02 | derived: an active `case_holds` row of type `represented_by_attorney` | bool | available now |
| `recipient.is_third_party` | AMX01, AMX02 | authorized third party on the account (Amex) - gap G3 | bool | **not stored (gap)** |

### `consumer`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `consumer.name` | L01–L22, AMX01, AMX02, BOA01, BOA02 | `consumers.legal_name`; refused when the intake 02 record says the name filled the whole field (`parsed_data.name_fills_field`, D12) | name as stored (no case change); required | available now |
| `consumer.address_1` | C23, C24, L22 | `consumers.contact_data.addresses[0].line1` | text; required | available now |
| `consumer.address_2` | L22 | `addresses[0].line2` or '' | text; '' allowed | available now |
| `consumer.city_state_zip` | C23, C24, L22 | `addresses[0].city/state/zip` | city-state-zip; required | available now |

### `account`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `account.number_masked` | L02–L10, L12–L21, BOA01, BOA02 | derived: client settings `account_number_display.mask` + the digits in `last4` (D10) | e.g. "xxxx1234"; required | available now (seed) / **not stored (gap)** (NPF sample, O1) |
| `account.last4` | C01, C04, C19, C27, L01, AMX01, AMX02, MID01 | derived: last `account_number_display.last_digits` (client settings: 4, Amex 5) of the number on the itemization date - original creditors `accounts.external_account_id`; debt buyers `accounts.extra_data.original_creditor.account_last_digits` (from the client's file, O1) | digits; required | available now (seed) / **not stored (gap)** (NPF sample, O1) |
| `account.previous_number` | L01 | client settings mask + `accounts.extra_data.previous_account_last_digits` | masked; '' unless `client.show_previous_account_number` | available now ('' for non-BoA) / **not stored (gap)** (BoA) |
| `account.previous_last4` | L01 | `accounts.extra_data.previous_account_last_digits` | digits; same condition | available now ('' for non-BoA) / **not stored (gap)** (BoA) |
| `account.type` | C01, C19 | client settings `account_type_labels[accounts.product_code]` (D11; wording O4); unknown code fails | text; required | available now (wording open, O4) |
| `account.ownership` | C01, C04, C19, L01 | derived: `clients.client_type` `original_creditor` -> `original`, `debt_buyer` -> `debt_buyer`, anything else fails | enum; required | available now |
| `account.is_judgment` | L01 | derived: true only for a judgment placement; no product code means that today, so false (gap G4 for judgment placements) | bool | available now |
| `account.creditor_current` | L01–L21, BOA01, BOA02 | `accounts.creditor_name` (the placement's creditor / plaintiff field) | name as stored; required | available now |
| `account.creditor_at_itemization` | L01 | derived: original creditor: `creditor_current`; debt buyer: last `accounts.extra_data.chain_of_title` transfer on or before `itemization.date`, else the original creditor | name; required | available now (original, seed debt buyers) / **not stored (gap)** (NPF sample, O1) |
| `account.creditor_original` | C01, C19, C27, L01–L03, L05–L10, L12–L21, BOA01, BOA02, MID01 | original creditor: `accounts.creditor_name`; debt buyer: `accounts.extra_data.original_creditor.name` (from the client's file, O1) | name; required | available now (original, seed debt buyers) / **not stored (gap)** (NPF sample, O1) |
| `account.original_creditor_address` | L03 | gap G1 (`accounts.extra_data.original_creditor.address`) | one line; required | **not stored (gap)** |
| `account.invoices` | L01 | invoice accounts (AMC client settings) - gap G5; [] for every other client | list; [] unless client settings = amc | available now ([] non-AMC) / **not stored (gap)** (AMC) |
| `account.invoices[].number` | L01 | gap G5 | text | **not stored (gap)** |
| `account.invoices[].service_date` | L01 | gap G5 | date | **not stored (gap)** |
| `account.invoices[].amount` | L01 | gap G5 | money | **not stored (gap)** |
| `account.invoices[].interest` | L01 | gap G5 | money | **not stored (gap)** |
| `account.invoices[].fees` | L01 | gap G5 | money | **not stored (gap)** |
| `account.invoices[].payments` | L01 | gap G5 | money | **not stored (gap)** |
| `account.invoices[].owed` | L01 | gap G5 (derived amount + interest + fees - payments, checked) | money | **not stored (gap)** |

### `itemization`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `itemization.date` | L01 | rule `lifecycle.validation.itemization` (reference date = charge-off, D1): `accounts.charge_off_date` | date; required | available now |
| `itemization.amount` | L01 | `accounts.extra_data.itemization.amount` (balance on the charge-off date, as the client reported it, D2) | money; required | available now (seed) / **not stored (gap)** (NPF sample, O1) |
| `itemization.interest` | L01 | `accounts.extra_data.itemization.interest` + `account_transactions` type `interest` dated after `itemization.as_of`; not reported = fail (D2) | money; required | available now (seed) / **not stored (gap)** (NPF sample, O1) |
| `itemization.fees` | L01 | same, `fees` + type `fee` | money; required | available now (seed) / **not stored (gap)** (NPF sample, O1) |
| `itemization.payments` | L01 | same, `payments` + types `payment`, `credit` | money; required | available now (seed) / **not stored (gap)** (NPF sample, O1) |

### `balance`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `balance.current` | C26, L01–L03, L06, L08, L13, AMX02 | `accounts.current_balance`; must equal amount + interest + fees - payments (else every itemization field fails) | money; required | available now |

### `validation`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `validation.end_date` | L01 | rule `lifecycle.validation.period_end`: letter date + 5 business days (no weekends / legal public holidays) + 30 days, no roll-forward (D3) | date; required | available now |

### `dispute`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `dispute.received_date` | L02, L04, L15, L18, AMX01 | latest `case_events` `dispute_received`: `payload.received_on` (gap G7: today only `occurred_at`, the moment it was reported) | date; required | available now (report time) / **not stored (gap)** (receipt date, G7) |
| `dispute.enclosures` | L02, L04 | titles of the documents attached to the response (`communications.attachment_document_ids` -> `documents.title`); validation media not ingested yet | list of text | table exists, nothing writes it yet |
| `dispute.enclosures[]` | L02, L04 | as above | text | table exists, nothing writes it yet |
| `dispute.response` | L02, L04 | attorney-approved answer to the specific issues | text; '' allowed | drafted (attorney text) |
| `dispute.previous_received_date` | L18, AMX01 | the earlier `dispute_received` event | date | available now (report time, G7) |
| `dispute.previous_response_date` | L18, AMX01 | the outbound `communications` row of the earlier L02/AMX01 response | date | table exists, nothing writes it yet |

### `cease`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `cease.received_date` | L05 | latest `case_events` `cease_and_desist_received` (`payload.received_on`, G7) | date; required | available now (report time, G7) |
| `cease.option` | L05 | attorney's choice (`terminate` / `may_invoke` / `will_invoke`) - record on the approval that authorises the letter (gap G8) | enum; required | **not stored (gap)** |
| `cease.remedy` ‡ | L05 | attorney's choice, same place (G8). Not in the manifest; L05 reads it | text; '' for terminate | **not stored (gap)** |

### `settlement`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `settlement.amount` | C26, C27, L06, L07, L10, L13, L20, AMX02, BOA01, BOA02 | `payment_plans` (`plan_type = settlement`) `agreed_amount` | money | table exists, nothing writes it yet |
| `settlement.percent` | L06 | derived: `agreed_amount / original_balance` (half-up, whole percent unless the plan says otherwise) | percent | table exists, nothing writes it yet |
| `settlement.offer_expires` | L06 | `payment_plans.terms_snapshot.offer_expires` (firm/client rule for the window: P10) | date | table exists, nothing writes it yet + **needs firm rule** (P10) |
| `settlement.accepted_date` | L07 | the approval / event that accepted the plan (`payment_plans.approval_id` -> `approvals.decided_at`) | date | table exists, nothing writes it yet |
| `settlement.payments` | C26, C27, L06, L07, AMX02, BOA01, BOA02 | `payment_plans.terms_snapshot.payments[]` | list | table exists, nothing writes it yet |
| `settlement.payments[].amount` | C26, C27, L06, L07, AMX02, BOA01 | terms_snapshot | money | table exists, nothing writes it yet |
| `settlement.payments[].due_date` | C26, C27, L06, L07, AMX02, BOA01 | terms_snapshot | date | table exists, nothing writes it yet |
| `settlement.first_payment_amount` | AMX02 | derived: first scheduled payment | money | table exists, nothing writes it yet |
| `settlement.balance_due` | AMX02 | derived: amount - first payment | money | table exists, nothing writes it yet |
| `settlement.final_due_date` | AMX02 | derived: last scheduled due date | date | table exists, nothing writes it yet |
| `settlement.return_by` | BOA01 | terms_snapshot (firm rule for the window: P10) | date | table exists, nothing writes it yet + **needs firm rule** (P10) |

### `plan`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `plan.agreed_date` | L08, L19 | `payment_plans` (`plan_type = installment`) approval `decided_at` | date | table exists, nothing writes it yet |
| `plan.amount` | C10, L08, L11, L19, MID02 | `terms_snapshot.installment_amount` | money | table exists, nothing writes it yet |
| `plan.frequency` | C10, L08, L11, L19 | `terms_snapshot.frequency` | text | table exists, nothing writes it yet |
| `plan.first_date` | C10, L08, L11, L19, MID02 | `payment_plans.start_date` | date | table exists, nothing writes it yet |
| `plan.count` | L08, L11 | `terms_snapshot.count` | integer as text | table exists, nothing writes it yet |
| `plan.day_of_month` | L11 | derived from `start_date` / terms ("1st") | ordinal | table exists, nothing writes it yet |
| `plan.recurring` | L19 | `terms_snapshot.recurring` | bool | table exists, nothing writes it yet |

### `payment`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `payment.amount` | L09, L12, L13 | the `payment_records` row the letter is about | money | table exists, nothing writes it yet |
| `payment.date` | L09, L10, L12, L13 | `payment_records.settled_at` (tz) or `scheduled_date` | date | table exists, nothing writes it yet |
| `payment.method` | L08, L11–L13 | `payment_records.method` -> label | text | table exists, nothing writes it yet |
| `payment.check_number` | L12, L13 | `payment_records.metadata.check_number` | text | table exists, nothing writes it yet |
| `payment.instrument_last4` | L11 | `payment_records.metadata.instrument_last4` (never the full number) | digits | table exists, nothing writes it yet |
| `payment.return_reason` | L13 | `payment_records.metadata.return_reason` (status `returned`) | text | table exists, nothing writes it yet |
| `payment.replacement_due` | L13 | PROPOSED rule P11 (days to replace a returned payment) | date | **needs firm rule** |
| `payment.refund_amount` | L16 | derived: payments - amount owed (`account_transactions`) | money | table exists, nothing writes it yet |
| `payment.refund_method` | L16 | `account_transactions` refund row `metadata.method` | text | table exists, nothing writes it yet |

### `hardship`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `hardship.reported_date` | L14 | latest `case_events` `hardship_reported` (G7) | date | available now (report time, G7) |
| `hardship.due_date` | L14 | PROPOSED rule P12 (days to send hardship documents) | date | **needs firm rule** |
| `hardship.documents` | L14 | PROPOSED rule P12 (the standard document list) | list of text | **needs firm rule** |
| `hardship.documents[]` | L14 | as above | text | **needs firm rule** |

### `complaint`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `complaint.received_date` | L17 | latest `case_events` `complaint_received` (G7) | date | available now (report time, G7) |
| `complaint.summary` | L17 | attorney / compliance text | text | drafted (attorney text) |
| `complaint.findings` | L17 | attorney / compliance text | text | drafted (attorney text) |
| `complaint.resolution` | L17 | attorney / compliance text | text | drafted (attorney text) |
| `complaint.contact_name` | L17 | firm setting (e.g. "our Compliance Department") - gap G9 (`config/firm.json`) | text | **not stored (gap)** |

### `amex`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `amex.response_type` | AMX01 | derived where possible (judgment exists -> `judgment`; earlier response sent -> `already_fulfilled`), else the attorney's choice (G8) | enum | **not stored (gap)** |
| `amex.ud_category` | AMX01, AMX02 | Amex-specified category per account - gap (`accounts.extra_data.amex_ud_category`, from the client's file) | text; '' allowed | **not stored (gap)** |

### `aje`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `aje.return_by` | L19 | PROPOSED rule P13 (days to return a signed agreed entry) | date | **needs firm rule** |
| `aje.grace_days` | C10, C26, C27 | PROPOSED rule P13 (default grace days) or the plan's `terms_snapshot.grace_days` | integer as text | **needs firm rule** |

### `stipulation`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `stipulation.document_name` | L20 | `documents.title` of the enclosed stipulation | text | table exists, nothing writes it yet |
| `stipulation.return_by` | L20 | PROPOSED rule P13 | date | **needs firm rule** |
| `stipulation.payment_due` | L20 | the plan's first due date (`payment_plans`) | date | table exists, nothing writes it yet |
| `stipulation.costs_to` | C26 | terms of the agreement (`payment_plans.terms_snapshot.costs_to`) | text; '' allowed | table exists, nothing writes it yet |

### `court`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `court.name` | C01–C28, L01–L03, L05–L10, L12–L22, AMX01, BOA01, BOA02, MID01, MID02 | `lawsuits.court_name`. **No lawsuit row** -> '' (not applicable; L01 only reads it for judgment accounts) | text; required once a lawsuit exists | available now ('' pre-suit) / table exists, nothing writes it yet |
| `court.county` | C01–C26, C28, MID01, MID02 | court directory keyed by `lawsuits.court_identifier` - gap G10 | text | table exists, nothing writes it yet + **not stored (gap)** (G10) |
| `court.division` | C01–C26, C28, MID01, MID02 | court directory (G10) | text | table exists, nothing writes it yet + **not stored (gap)** (G10) |
| `court.address` | C20 | court directory (G10) | one line | table exists, nothing writes it yet + **not stored (gap)** (G10) |

### `case`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `case.number` | C01–C28, L01–L03, L05–L10, L12–L21, AMX01, BOA01, BOA02, MID01, MID02 | `lawsuits.court_case_number`. **No lawsuit row** -> '' (not applicable) | text | available now ('' pre-suit) / table exists, nothing writes it yet |
| `case.judge` | C01–C26, C28, MID01, MID02 | `lawsuits.metadata.judge` (or latest `court_activities` assignment) | text | table exists, nothing writes it yet |
| `case.filed_date` | C02–C04 | `lawsuits.filed_at` (tz) | date | table exists, nothing writes it yet |
| `case.service_date` | C04 | `court_activities` `service_completed` `event_at` | date | table exists, nothing writes it yet |
| `case.service_method` | C01, C04 | `court_activities` `service_completed` `metadata.method` | text | table exists, nothing writes it yet |
| `case.has_judgment` | C17, L09, L10 | derived: a `judgments` row for the case's lawsuit | bool | available now (false while no judgments are written) |
| `case.defendant_contact` | C04 | derived: any inbound `communications` from the defendant after filing | bool | table exists, nothing writes it yet |
| `case.ordinary_mail_waiver` | C01, MID01 | PROPOSED rule P14 (request ordinary-mail service if certified fails) | bool | **needs firm rule** |

### `plaintiff`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `plaintiff.name` | C01–C28, L02, L03, L05–L10, L12–L22, BOA01, BOA02, MID01, MID02 | `lawsuits.plaintiff_snapshot`; before suit (reference block) `accounts.creditor_name` | name | available now (pre-suit) / table exists, nothing writes it yet |
| `plaintiff.address` | C01–C26, C28, MID01, MID02 | client's address - gap G11 (`clients.config.address`) | one line | **not stored (gap)** |

### `defendant`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `defendant.name` | L02, L03, L05–L10, L12–L21, BOA01, BOA02 | `lawsuits.defendant_snapshot`; before suit `consumers.legal_name` | name | available now (pre-suit) / table exists, nothing writes it yet |

### `defendants`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `defendants` | C01–C28, MID01, MID02 | the account's consumer (+ co-obligors: gap G12) | list; >= 1 | available now (one consumer) / **not stored (gap)** (co-obligors) |
| `defendants[].name` | C01–C28, MID01, MID02 | `consumers.legal_name` | name | available now |
| `defendants[].address_1` | C01–C26, C28, MID01, MID02 | `addresses[0].line1` (+ line2 joined with ", ") | text | available now |
| `defendants[].city_state_zip` | C01–C26, C28, MID01, MID02 | `addresses[0]` | city-state-zip | available now |
| `defendants[].attorney_name` | C03, C04, C07–C09, C11, C12, C16–C19, C21, C28 | counsel (G2); '' when not represented | text | available now ('') / **not stored (gap)** |
| `defendants[].attorney_address` | C03, C04, C07–C09, C11, C12, C16–C19, C21, C28 | counsel (G2); '' when not represented | one line | available now ('') / **not stored (gap)** |

### `attorney`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `attorney.name` | C01–C04, C06–C28, MID01, MID02 | `lawsuits.assigned_attorney_id` -> `users.display_name` | name | table exists, nothing writes it yet |
| `attorney.email` | C01–C04, C06–C09, C11–C21, C24, C28, MID01 | `users.email` | text | table exists, nothing writes it yet |
| `attorney.bar_no` | C01–C04, C06–C26, C28, MID01, MID02 | `config/firm.json` `attorneys[<email>].bar_no` (D13; not built yet) | text | **not stored (gap)** |
| `attorney.phone` | C01–C04, C06–C21, C24, C28, MID01 | `config/firm.json` `attorneys[<email>].phone` (D13; not built yet) | phone | **not stored (gap)** |

### `party_represented`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `party_represented` | C01–C04, C07–C09, C11–C21, C24, C28, MID01 | derived constant: the firm always represents the plaintiff -> "Plaintiff" | text | available now |

### `claim`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `claim.principal` | C01–C26, C28, MID01, MID02 | PROPOSED rule P15 (which balance is sued for); data `accounts.current_balance` at filing, frozen in `lawsuits.metadata.claim` | money | **needs firm rule** |
| `claim.interest_rate` | C01, C04, C06 | attorney decision on contract interest (P15); contract APR is only in NPF notes (G6) | percent or "0%" | **needs firm rule** |
| `claim.interest_from` ‡ | C01, C04, C06 | P15 (date interest runs from). Not in the manifest; C01/C04/C06 read it | date; '' when 0% | **needs firm rule** |
| `claim.judgment_interest_rate` | MID01 | PROPOSED rule P16 (R.C. 1343.03 rate by year, or "the statutory rate") | percent or text | **needs firm rule** |
| `claim.charge_off_date` | C01 | `accounts.charge_off_date` | date | available now |
| `claim.last_payment_date` | C01, C19 | latest `account_transactions` payment; NPF sends it only in notes (G6) | date | table exists, nothing writes it yet / **not stored (gap)** |
| `claim.venue_basis` | C01 | attorney text (why this court) | text; '' allowed | drafted (attorney text) |
| `claim.exhibits` | C01 | complaint exhibits = media documents chosen for the complaint (`documents`); media is not ingested yet | list | table exists, nothing writes it yet |
| `claim.exhibits[].label` | C01 | derived: A, B, C... in order | text | table exists, nothing writes it yet |
| `claim.exhibits[].description` | C01 | `documents.title` | text | table exists, nothing writes it yet |
| `claim.bill_of_sale_exhibit` | C01 | derived: label of the bill-of-sale exhibit | text | table exists, nothing writes it yet |
| `claim.chain_of_title` | C01, C04 | gap G1 (`accounts.extra_data.chain_of_title[]`) | list | **not stored (gap)** |
| `claim.chain_of_title[].name` | C01 | G1 | name | **not stored (gap)** |
| `claim.chain_of_title[].date` | C01 | G1 | date | **not stored (gap)** |
| `claim.seller` | C04 | G1 (last seller in the chain) | name | **not stored (gap)** |
| `claim.purchase_date` | C04 | G1 (NPF: `PURCHASED 03/15/2024` in notes) | date | **not stored (gap)** |
| `claim.post_filing_payments` | C06 | derived: `payment_records` settled after `lawsuits.filed_at` | money | table exists, nothing writes it yet |
| `claim.statement_source` | MID01 | Midland: attorney / client choice (G8) | enum | **not stored (gap)** |
| `claim.post_statement_payments` | MID01 | derived: payments after the statement date (`account_transactions`) | bool | table exists, nothing writes it yet |

### `judgment`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `judgment.amount` | C10, C13, C15, C21, C23, L19, MID02 | `judgments.amount` | money | table exists, nothing writes it yet |
| `judgment.date` | C12, C13, C15, C20–C22, L22 | `judgments.judgment_date` | date | table exists, nothing writes it yet |
| `judgment.interest_rate` | C10, C13, C22, C23, MID02 | `judgments.interest_rate` | percent | table exists, nothing writes it yet |
| `judgment.court_costs` | C13, C22, C23 | `judgments.metadata.court_costs` or `account_transactions` type `court_cost` | money | table exists, nothing writes it yet |
| `judgment.balance` | C15, C20, C22, C23, L22 | derived: amount + interest accrued + costs - payments (`judgments.remaining_balance` as a check) | money | table exists, nothing writes it yet |
| `judgment.unpaid_principal` | C22 | derived: amount - payments applied to principal (P17 allocation) | money | table exists, nothing writes it yet + **needs firm rule** (P17) |
| `judgment.interest_accrued` | C22, C23 | derived: PROPOSED rule P17 (simple interest method, through `as_of`) | money | table exists, nothing writes it yet + **needs firm rule** (P17) |
| `judgment.payments_received` | C22, C23 | `payment_records` settled after `judgment_date` | money | table exists, nothing writes it yet |
| `judgment.prejudgment_interest` | C22 | `judgments.metadata.prejudgment_interest` | bool | table exists, nothing writes it yet |
| `judgment.last_activity_date` | C15 | latest `court_activities.event_at` on the lawsuit | date | table exists, nothing writes it yet |
| `judgment.lien_county` | C13, C14 | `court_activities` `certificate_of_judgment` `metadata.county` | text | table exists, nothing writes it yet |
| `judgment.lien_number` | C14 | same, `external_reference` | text | table exists, nothing writes it yet |

### `military`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `military.search_date` | C05 | latest `compliance_checks` `scrub.scra` `completed_at` (tz) | date | available now |
| `military.status` | C05 | derived: `compliance_checks.result` -> label (`clear` -> "not on active duty"; anything else fails) | text | available now |
| `military.identifiers_used` | C05 | not written by the DMDC adapter - gap G14 (`compliance_checks.metadata.identifiers_used`) | text | **not stored (gap)** |

### `affiant`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `affiant.name` | C04 | client's records custodian - gap G15 (`clients.config.affiant`) | name | **not stored (gap)** |
| `affiant.employer` | C04 | G15 | name | **not stored (gap)** |
| `affiant.title` | C04 | G15 | text | **not stored (gap)** |
| `affiant.state` | C04, C05 | G15 | text | **not stored (gap)** |
| `affiant.county` | C04, C05 | G15 | text | **not stored (gap)** |

### `scra_affiant`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `scra_affiant.name` | C05 | firm staff member who signs - `users.display_name` of the assigned user | name | available now (name) / **not stored (gap)** (who is assigned) |
| `scra_affiant.title` | C05 | not stored - gap G13 (job title) | text | **not stored (gap)** |

### `answer`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `answer.defendant_name` | C07 | `court_activities` `answer_filed` `metadata.defendant_name` | name | table exists, nothing writes it yet |
| `answer.filed_date` | C07 | `court_activities` `answer_filed` `event_at` | date | table exists, nothing writes it yet |
| `answer.quote` | C07 | attorney quotes the answer | text | drafted (attorney text) |

### `msj`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `msj.evidence` | C08 | attorney's evidence list | list of text | drafted (attorney text) |
| `msj.evidence[]` | C08 |  | text | drafted (attorney text) |
| `msj.facts` | C08 | attorney's statement of undisputed facts | list of text | drafted (attorney text) |
| `msj.facts[]` | C08 |  | text | drafted (attorney text) |
| `msj.argument` | C08 | attorney's argument | list of text | drafted (attorney text) |
| `msj.argument[]` | C08 |  | text | drafted (attorney text) |

### `counterclaim`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `counterclaim.filed_date` | C09 | `court_activities` `counterclaim_filed` `event_at` | date | table exists, nothing writes it yet |
| `counterclaim.responses` | C09 | attorney's paragraph-by-paragraph responses | list of text | drafted (attorney text) |
| `counterclaim.responses[]` | C09 |  | text | drafted (attorney text) |
| `counterclaim.defenses` | C09 | attorney's affirmative defenses | list of text | drafted (attorney text) |
| `counterclaim.defenses[]` | C09 |  | text | drafted (attorney text) |

### `dismissal`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `dismissal.prejudice` | C11 | attorney's decision on the dismissal approval (G8) | "with" / "without" | **not stored (gap)** |
| `dismissal.defendant_only` | C11 | G8 | text; '' allowed | **not stored (gap)** |
| `dismissal.costs_to` | C11 | G8 / terms of a settlement (`payment_plans.terms_snapshot`) | text | **not stored (gap)** |

### `satisfaction`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `satisfaction.how` | C12 | derived: how the case closed (paid in full / settled) from `payment_records` + plan | text | table exists, nothing writes it yet |
| `satisfaction.release_garnishment` | C12 | derived: an active garnishment exists (G16) | bool | **not stored (gap)** |

### `cj`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `cj.copies` | C13 | staff choice for the request (G8) | integer as text | **not stored (gap)** |
| `cj.purpose` | C13 | staff choice (G8) | text | **not stored (gap)** |

### `release`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `release.type` | C14 | attorney's choice (G8) | text | **not stored (gap)** |
| `release.property` | C14 | attorney text | text; '' allowed | drafted (attorney text) |
| `release.dismissal_days` | C27 | settlement terms (`payment_plans.terms_snapshot.dismissal_days`) | integer as text | table exists, nothing writes it yet |
| `release.counterclaim` | C27 | derived: a counterclaim `court_activities` row exists | bool | table exists, nothing writes it yet |
| `release.mutual` | C27 | settlement terms (`terms_snapshot.mutual_release`) | bool | table exists, nothing writes it yet |
| `release.defense_counsel` | C27 | counsel (G2) | name; '' allowed | **not stored (gap)** |

### `prior_counsel`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `prior_counsel.name` | C16 | not stored - gap G17 (`lawsuits.metadata.prior_counsel`) | name | **not stored (gap)** |
| `prior_counsel.firm` | C16 | G17 | name | **not stored (gap)** |

### `assignee`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `assignee.name` | C17 | new owner after a mid-suit transfer - G1 (chain of title) | name | **not stored (gap)** |
| `assignee.assignment_date` | C17 | G1 | date | **not stored (gap)** |

### `service`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `service.reissue` | C02 | staff choice on the service request (`court_activities.metadata.reissue`) | bool | table exists, nothing writes it yet |
| `service.document` | C02 | `documents.title` of the document to serve | text; '' allowed | table exists, nothing writes it yet |
| `service.document_filed_date` | C02 | its filing `court_activities.event_at` | date | table exists, nothing writes it yet |
| `service.party_name` | C02, C03 | the defendant served (defendants[]) | name | table exists, nothing writes it yet |
| `service.method` | C02 | `court_activities` `service_requested` `metadata.method` | text | table exists, nothing writes it yet |
| `service.address_1` | C02, C03 | service address (defendants[] / skip-trace address) | text | table exists, nothing writes it yet |
| `service.city_state_zip` | C02, C03 | same | city-state-zip | table exists, nothing writes it yet |
| `service.reason` | C02 | derived from the failed attempt (`metadata.result` -> sentence) or attorney text | text | table exists, nothing writes it yet |
| `service.ordinary_mail_date` | C03 | `court_activities` ordinary-mail service `event_at` | date | table exists, nothing writes it yet |
| `service.certified_result` | C03 | `court_activities` certified-mail return `metadata.result` | text | table exists, nothing writes it yet |

### `service_cert`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `service_cert.date` | C03, C04, C07–C09, C11, C12, C16–C19, C21, C28 | derived: `as_of` date (the filing date of the document) | date; template prints a blank line if '' | available now |
| `service_cert.method` | C03, C04, C07–C09, C11, C12, C16–C19, C21, C28 | PROPOSED rule P18 (default method; e-service for represented parties) | text; template defaults to "ordinary U.S. mail" | **needs firm rule** |

### `served_document`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `served_document` | C18 | `documents.title` of the document the certificate covers (C18 only) | text | table exists, nothing writes it yet |

### `discovery`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `discovery.defendant_name` | C19 | defendants[0].name | name | available now |
| `discovery.payment_lookback_years` | C19 | PROPOSED rule P19 | integer as text | **needs firm rule** |
| `discovery.extra_admissions` | C19 | attorney additions | list of text | drafted (attorney text) |
| `discovery.extra_interrogatories` | C19 | attorney additions | list of text | drafted (attorney text) |
| `discovery.extra_production` | C19 | attorney additions | list of text | drafted (attorney text) |

### `jdx`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `jdx.debtor_name` | C20, C21 | judgment debtor = `consumers.legal_name` | name | available now |

### `garnishment`

| field | templates that use it | source | format | status |
|---|---|---|---|---|
| `garnishment.type` | C28 | garnishment filing (G16) | enum wage/bank | **not stored (gap)** |
| `garnishment.debtor_name` | C22–C25 | `consumers.legal_name` | name | available now |
| `garnishment.debtor_ssn_last4` | C22 | derived: last 4 of the decrypted `consumers.encrypted_ssn` (never logged) | digits | available now |
| `garnishment.demand_mail_date` | C22, L22 | the outbound `communications` row for L22 (`occurred_at`, tz) | date | table exists, nothing writes it yet |
| `garnishment.demand_method` | L22 | PROPOSED rule P20 (R.C. 2716.02 mailing method) | text | **needs firm rule** |
| `garnishment.garnishee_name` | C22–C25, C28 | employer / bank - G16 | name | **not stored (gap)** |
| `garnishment.garnishee_address` | C22–C24, C28 | G16 | one line | **not stored (gap)** |
| `garnishment.computed_through` | C22, C23 | derived: `as_of` date | date | available now |
| `garnishment.property_description` | C23 | PROPOSED rule P20 (standard bank-garnishment wording) | text | **needs firm rule** |
| `garnishment.garnishee_service_method` | C24 | PROPOSED rule P20 | text | **needs firm rule** |
| `garnishment.debtor_service_method` | C24 | PROPOSED rule P20 | text | **needs firm rule** |
| `garnishment.special_instructions` | C24 | staff / attorney text | text; '' allowed | drafted (attorney text) |
| `garnishment.modified_amount` | C25, L21 | agreed modification (G16 / plan terms) | money + period | **not stored (gap)** |
| `garnishment.return_by` | L21 | PROPOSED rule P13 (days to return a signed agreed entry) | date | **needs firm rule** |
| `garnishment.order_date` | C28 | G16 (garnishment order `court_activities.event_at`) | date | **not stored (gap)** |
| `garnishment.termination_reason` | C28 | derived from why it ends (paid / settled / vacated) or attorney text | text | **not stored (gap)** |
| `garnishment.release_held_funds` | C28 | attorney's choice (G8) | bool | **not stored (gap)** |

‡ = read by the template but missing from `manifest.json`.

## Gaps and where they should live

Existing tables and jsonb columns first. None of these needs a new table or column except where
marked; nothing is created without your OK.

| gap | what is missing | proposed home (existing schema) | written by |
|---|---|---|---|
| G1 | Original creditor (name, address, account number's last digits on the itemization date), client account number, chain of title (seller, purchase / bill-of-sale date, later assignees), BoA previous account number | **in use by the builder:** `accounts.external_account_id`; `accounts.extra_data.original_creditor {name, address, account_last_digits}`, `accounts.extra_data.chain_of_title [{name, date}]`, `accounts.extra_data.previous_account_last_digits` | intake, from the client's YGC fields once the real layout is known (O1); the seed writes synthetic values |
| G2 | Consumer's attorney: name, firm, address | structured payload on the `attorney_representation` case event (`payload.counsel {name, firm, address_1, address_2, city, state, zip}`, `event_schema_version` 2); the latest such event wins | `report_event` (needs the CLI/API to accept the fields) |
| G3 | Authorized third party (Amex option 2) | `consumers.contact_data.authorized_third_parties[]` | intake / staff |
| G4 | Account placed as a judgment | a product code `judgment` + a `lawsuits`/`judgments` row created at intake | intake |
| G5 | Invoice lines (AMC) | `account_transactions` rows, `transaction_type = invoice`, `metadata {number, service_date}` | intake |
| G6 | Charge-off balance and post-charge-off activity (interest, fees, payments) as facts, not a copy of the placed amount; contract APR; last payment | **in use by the builder:** `accounts.extra_data.itemization {amount, interest, fees, payments, as_of, source}` (the client's reported figures; `opening_balance` is not used because NPF intake copies the placed amount into it); later activity as `account_transactions` (`interest`, `fee`, `payment`, `credit`) | intake (O1); the seed writes synthetic values |
| G7 | The date a dispute / cease / hardship / complaint was *received* (today only the moment it was reported) | `case_events.payload.received_on` (date) on those events | `report_event` |
| G8 | Attorney choices that select wording (cease option + remedy, dismissal terms, Amex response type, Midland statement source, release type, CJ copies/purpose, release held funds) | `approvals.review_notes` is free text, so: the decision payload of the approval that authorises the document, stored on the step's `agent_tasks.result_refs.choices` | approval flow (Phase 5 API) |
| G9 | Firm-wide letter settings (complaint contact name) | `config/firm.json` (template package, attorney-approved) | firm admin |
| G10 | Court directory (county, division, address per court) | `config/courts.json` in the template package, keyed by `lawsuits.court_identifier` | firm admin |
| G11 | Client (plaintiff) address | `clients.config.address` | firm admin |
| G12 | Co-obligors / second defendant | not decided until a real placement file shows them (D15, O6) | intake |
| G13 | Attorney bar number and phone; staff job titles | `config/firm.json` `attorneys {email: {bar_no, phone}}` (decided, D13) | firm admin |
| G14 | DMDC identifiers used | `compliance_checks.metadata.identifiers_used` | DMDC adapter |
| G15 | Client's records custodian (affiant) | `clients.config.affiant {name, title, employer, state, county}` | firm admin |
| G16 | Garnishments (type, garnishee name/address, order date, modified amount) | deferred (D16, O7) | stage 09-10 (not built) |
| G17 | Prior counsel on a transferred suit | `lawsuits.metadata.prior_counsel {name, firm}` | intake / staff |

## Firm rules

In `rules/baseline_rules.yaml`, all `needs_attorney_confirmation: true`:

| rule | decides | decision |
|---|---|---|
| `documents.jurisdiction_timezone` | time zone for dates, by the consumer's mailing state (OH = America/New_York; other states fail) | D5 |
| `lifecycle.validation.itemization` | itemization date = charge-off; amounts from the client's reported figures + later transactions; fail when not reported; must reconcile with the current balance | D1, D2 |
| `lifecycle.validation.period_end` | letter date + 5 business days + 30 days, no cushion, no roll-forward; legal public holidays per year (2026, 2027 listed; a missing year fails) | D3, D4 |

Example: letter dated Wednesday November 25, 2026 -> 5 business days skipping Thanksgiving and
the weekend = Thursday December 3 -> + 30 days = **Saturday January 2, 2027**.

Still proposed (not in the rules file; open item O10):

| rule | what it decides | used by |
|---|---|---|
| P7 `documents.letter.signer` | firm name vs reviewing attorney on the signature line, and the title | all letters except L01, L22 |
| P8 `documents.letter.mini_miranda` | full vs short debt-collector statement, per letter | L02-L22, client letters |
| P10 `settlement.offer_window` | days an offer stays open / return-by | L06, BOA01, AMX02 |
| P11 `payments.returned_replacement_days` | days to replace a returned payment | L13 |
| P12 `lifecycle.hardship.documents` | days to send hardship documents + the standard list | L14 |
| P13 `litigation.return_signed_days` | return-by dates and default grace days for agreed entries / stipulations | C10, C26, C27, L19-L21 |
| P14 `litigation.service.ordinary_mail_waiver` | request ordinary-mail service if certified fails | C01, MID01 |
| P15 `litigation.claim` | which balance is sued for, contract interest claimed and from when | C01-C28 |
| P16 `litigation.judgment_interest_rate` | R.C. 1343.03 rate per year, or "the statutory rate" | MID01 |
| P17 `judgments.interest` | how post-judgment interest accrues and how payments are applied | C22, C23 |
| P18 `litigation.certificate_of_service` | default service method (and e-service for represented parties) | 13 court documents |
| P19 `litigation.discovery.payment_lookback_years` | lookback in requests | C19 |
| P20 `garnishment.defaults` | R.C. 2716.02 demand method, service methods, bank property wording | C22-C24, L22 |

(P9, account-number digits, became client settings: D10.)

## Manifest vs templates

The builder takes a template's field list from the template itself (`app/documents/fields.py`,
D8), not from `manifest.json`, because the two differ:

* `served_document` is listed for 55 templates; only C18 reads it.
* `defendants` and `party_represented` are listed for every letter; no letter reads them.
* `claim.principal` (the caption's amount line), `consumer.name`, `recipient.firm`,
  `defendants[].attorney_address`, `plaintiff.address`, `cease.remedy`, `claim.interest_from`
  are read but not listed.

Fixing the manifest is a template-package change (every template gets a new version): open
item O3.

| field | manifest lists it, template never reads it | template reads it, manifest omits it |
|---|---|---|
| `cease.remedy` | — | L05 |
| `claim.interest_from` | — | C01, C04, C06 |
| `claim.principal` | — | C02, C03, C05, C09–C18, C20–C26, C28, MID02 |
| `consumer.name` | — | L02–L10, L12–L21, BOA02 |
| `defendants` | L01–L22, AMX01, AMX02, BOA01, BOA02 | — |
| `defendants[].attorney_address` | — | C03, C07–C09, C12, C16–C19, C21, C28 |
| `party_represented` | C05, C06, C10, C22, C23, C25–C27, L01–L22, AMX01, AMX02, BOA01, BOA02, MID02 | — |
| `plaintiff.address` | — | MID01, MID02 |
| `recipient.firm` | — | L02–L21, AMX01, AMX02, BOA01, BOA02 |
| `served_document` | C01–C17, C19–C28, L01–L22, AMX01, AMX02, BOA01, BOA02, MID01, MID02 | — |


## Decisions

The questions from the first version of this map were answered on 2026-11-25; the answers and
everything still open are in [case_data_decisions.md](case_data_decisions.md).
