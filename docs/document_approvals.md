# Document approvals (piece 6)

**Built 2026-11-26** as planned below, with the owner's answers: rules `documents.approval.*`,
the `document_approval` step (`approve_notice` in the playbook), the sha256 pin and status
changes in `record_decision`, the release guard in `mail_letter` / `file_document`
(`app/services/document_approvals.py`), `make doc-approvals` / `make doc-show`. Not built: C05's
named sign-off (needs who-reviewed-the-DMDC-report data, O14), the settlement-authority rule
(O15), the L11 template change (O13), packets.

## The plan (step 1)

How each generated document gets from **draft** to **approved** to **final** (mailed or filed),
who may approve it, and how an approval is pinned to the exact PDF. Written 2026-11-25; the
owner's answers (2026-11-26) are recorded in [case_data_decisions.md](case_data_decisions.md)
D17-D29 and applied below.

## What the code already enforces (and what it means for this plan)

* **Approvals trigger** (`validate_approval_v12`): a decision needs an active user with the
  `attorney`, `reviewer` or `firm_admin` role. `attorney_review`, `legal_filing`, `judgment`
  and `enforcement` approvals need the `attorney` role. A `target_type = 'document'` approval
  must carry `target_document_id` + `target_hash`, and is accepted only if the hash equals the
  document's current `sha256` (same case). Decided approvals are locked.
  **So an `operator` can never approve anything** (the "staff_send: reviewer or operator"
  class is reviewer-only unless the trigger changes - schema change, Q2).
* **Document trigger** (`prevent_approved_document_mutation_v12`): once a document has an
  approved document approval, its `sha256`, `storage_key` and `version` cannot change and it
  cannot be deleted. **An `approved_once` document (L01) has no document approval, so the
  trigger does not protect it** - the mail guard must re-check the stored bytes (below).
* **`documents.status`** allows `draft`, `review`, `approved`, `final`, `archived`.
  There is **no `superseded`**. Proposal: a superseded version becomes `archived` and a
  `document.superseded` case event names its replacement (Q1; adding `superseded` to the CHECK
  would be a schema change).
* **Versions**: version 1 is its own family root; a rebuild is `version + 1` in the same
  family (`document_family_id` = the root). Nothing is ever edited in place.
* **Agents cannot approve**: decisions are recorded only for a `users` row with a review role
  (`record_decision` + trigger); agents have no user. Unchanged.

## a) Approval class per template

Classes:

| class | per document? | approver roles (firm rule) | DB `approval_type` | signer |
|---|---|---|---|---|
| `approved_once` | no - the template's attorney approval + the case approval that covers it (L01: the pre-demand review) | - | - | firm |
| `staff_send` | yes | `reviewer`, `attorney` (not `operator`: trigger) | `document_review` | firm |
| `attorney_review` | yes | `attorney` | `attorney_review` | firm (or per letter rule P7) |
| `attorney_signs` | yes | `attorney`; the approving attorney is the signer | `legal_filing` (court), `judgment` (C04, C06, C10, MID02), `enforcement` (C13, C22, C23, C24, C28), `attorney_review` (letters) | approving attorney |

**Court filings always need a per-document attorney approval** (decision D14), so no `C`/`MID`
template is `approved_once` or `staff_send`, whatever its text says. ⚑ = the review text does
not fit a class cleanly (reason in the last column).

| template | review text (manifest) | proposed class | approver roles | per-document or once | ⚑ why it does not fit cleanly |
|---|---|---|---|---|---|
| C01 Complaint | Attorney checks every suit-readiness point and signs. | attorney_signs | attorney | per document | |
| C02 Instructions for Service | Workplace or bailiff service only with supervisor approval (old firm rule). | attorney_review | attorney ("supervisor" -> attorney, D29) | per document | ⚑ mostly a follow-up request (personal / residence service, ordinary mail after unclaimed certified mail - Civ.R. 4.1, 4.6); at filing the complaint already instructs the clerk |
| C03 Motion to Deem Service Perfected | Attorney review and signature. | attorney_signs | attorney | per document | |
| C04 Motion for Default Judgment | Fresh SCRA check required. Attorney signs. Include the certificate of service if there has been any contact with the defendant. | attorney_signs (`judgment`) | attorney | per document | ⚑ "fresh SCRA" is a pre-condition check, not an approval (a gate before generation) |
| C05 Affidavit as to Military Service | The signer must have personally run or reviewed the DMDC search. Search must be fresh under firm and client rules. | attorney_review **+ named affiant sign-off** (D21) | attorney; plus the user recorded as having reviewed that DMDC result | per document | ⚑ needs a record of who reviewed each DMDC report (not stored yet) |
| C06 Default Judgment Entry | Attorney review; amounts must match the motion and affidavit. | **attorney_signs** (`judgment`) - owner D18 | attorney | per document | ⚑ "amounts must match" should be a code check across the three documents |
| C07 Motion for Judgment on the Pleadings | Attorney decides whether to file. Quote what the defendant actually wrote. | attorney_signs | attorney | per document | |
| C08 Motion for Summary Judgment | The attorney writes the facts and argument; this template supplies the structure and required parts. | attorney_signs | attorney | per document | ⚑ drafted text: the attorney writes before the build; approval follows |
| C09 Reply to Counterclaim | Attorney writes the response to each paragraph. | attorney_signs | attorney | per document | ⚑ drafted text, as C08 |
| C10 Agreed Judgment Entry | Attorney prepares and signs; the defendant signs before filing. | attorney_signs (`judgment`) | attorney | per document | ⚑ also needs the defendant's signature before filing (a wait step, not an approval) |
| C11 Notice of Voluntary Dismissal | Attorney chooses with or without prejudice. A second voluntary dismissal of the same claim operates as an adjudication on the merits. | attorney_signs | attorney | per document | ⚑ "second dismissal" should be a code warning on the request |
| C12 Satisfaction of Judgment | Attorney signs. | attorney_signs | attorney | per document | |
| C13 Request for Certificate of Judgment | Attorney signs. Confirm the judgment is not satisfied, vacated or stayed and the debtor is not in bankruptcy. | attorney_signs (`enforcement`) | attorney | per document | ⚑ the confirmations are pre-condition checks |
| C14 Release of Judgment Lien | Attorney signs. Check the lien number and county against the filed certificate. | attorney_signs | attorney | per document | |
| C15 Motion to Revive Dormant Judgment | Attorney decides whether revival is worth it (balance, hardship, cost). Bank of America: renew over $1,500 unless hardship or reputational risk. Resurgent: preauthorization needed unless cost-free, a payment in the last 90 days, or assets found. | attorney_signs | attorney | per document | ⚑ client pre-authorization (Resurgent) is a client approval, not ours; BoA threshold is a client rule |
| C16 Notice of Substitution of Counsel | Attorney signs. Some courts require the withdrawing counsel's signature or leave of court. | attorney_signs | attorney | per document | ⚑ withdrawing counsel's signature is outside the firm |
| C17 Motion to Substitute Party Plaintiff | Attorney signs; attach the assignment or bill of sale. | attorney_signs | attorney | per document | |
| C18 Certificate of Service | The signer must actually serve on the date stated. | attorney_signs | attorney | per document | ⚑ the date must be the real service date (approve on the day of service) |
| C19 Plaintiff's First Discovery Requests | Attorney tailors the requests to the dispute. | attorney_signs | attorney | per document | ⚑ served, not filed: the final step is "serve", not "file" |
| C20 Motion for Judgment Debtor Examination | Attorney decides. Firm policy forbids threatening or seeking arrest, capias or contempt; do not ask for a capias if the debtor does not appear without attorney approval and client written authorization. | attorney_signs | attorney | per document | ⚑ capias needs attorney + **client written** authorization: a separate, later approval |
| C21 Post-Judgment Interrogatories | Attorney approves before service. | attorney_review | attorney | per document | served, not filed |
| C22 Affidavit for Garnishment of Personal Earnings | Attorney signs before a notary. (court packets...) | attorney_signs (`enforcement`) | attorney | per document | ⚑ notarisation happens outside the system; courts' own packets |
| C23 Affidavit for Garnishment of Property (Bank) | Attorney signs before a notary. (court forms...) | attorney_signs (`enforcement`) | attorney | per document | ⚑ as C22 |
| C24 Instructions for Service of Garnishment | Staff may prepare; attorney signs with the garnishment. | attorney_signs (`enforcement`) | attorney | per document | ⚑ approved together with C22/C23 (one decision for a packet?) - Q5 |
| C25 Agreed Entry to Modify Garnishment | Attorney prepares and signs; the debtor signs before filing. Bank of America and other clients may require approval. | attorney_signs | attorney | per document | ⚑ debtor signature + possible client approval |
| C26 Stipulation of Settlement and Dismissal | Attorney prepares and signs. Check the court accepts this form of stipulation. | attorney_signs | attorney | per document | ⚑ defendant signs too |
| C27 Settlement Agreement and Release | Attorney drafts and approves. Client approval required for any release of claims against the client. | attorney_review | attorney | per document | ⚑ client approval for releases; not filed |
| C28 Notice to Terminate Garnishment | Attorney signs. File promptly; bankruptcy and military holds are urgent. | attorney_signs (`enforcement`) | attorney | per document | ⚑ "urgent" = a priority on the approval request |
| L01 Validation Notice | Attorney approves the template once. Keep the wording and order of CFPB Model Form B-1... | **approved_once** (covered by the pre-demand approval) | - | once | |
| L02 Debt Verification Response | Attorney reviews the enclosures against the dispute before mailing. | attorney_review | attorney | per document | |
| L03 Original Creditor Information | Staff may send once the template is approved. | staff_send | reviewer, attorney | per document | ⚑ the text allows **no per-document approval** (approved_once + staff triggers the send) - Q3 |
| L04 Dispute Response - Cease Communication Account | Attorney review required. No balance, demand or settlement offer may appear... | attorney_review | attorney | per document | |
| L05 Cease Communication - Notice to Consumer | Attorney review required. Only name a remedy the creditor ordinarily uses and actually intends to invoke. | attorney_review | attorney | per document | |
| L06 Settlement Offer | Attorney approves the template; the amount must be inside the client's settlement authority. | staff_send **+ settlement-authority rule** (D25) | reviewer, attorney | per document | ⚑ template-level approval, but a per-document fact (authority) must be checked: by a person now, by code later |
| L07 Settlement Confirmation | Attorney approves the template; the terms must match the call notes or portal record. | staff_send **+ settlement-authority rule** (D25) | reviewer, attorney | per document | ⚑ as L06 (terms vs notes) |
| L08 Payment Plan Confirmation | Staff may send once the template is approved. | staff_send | reviewer, attorney | per document | ⚑ Q3 |
| L09 Paid in Full Letter | Staff may send once the template is approved. | staff_send | reviewer, attorney | per document | ⚑ Q3 |
| L10 Settled in Full Letter | Staff may send once the template is approved. | staff_send | reviewer, attorney | per document | ⚑ Q3 |
| L11 Recurring Payment Authorization | Have it checked against your payment processor's rules. | staff_send **+ consumer signature** (D19) | reviewer, attorney | per document | ⚑ ACH: must carry a schedule of every future payment and be signed by the consumer before the first debit - the template has neither yet (template change, O13) |
| L12 Notice of Intent to Deposit Post-Dated Payment | Staff may send once the template is approved. The system should enforce the timing. | staff_send | reviewer, attorney | per document | ⚑ Q3; timing is a code check |
| L13 Returned Payment Notice | Only charge a returned-payment fee if the contract and Ohio law allow it; this template does not include one. | staff_send | reviewer, attorney | per document | ⚑ a note about content, no review stated |
| L14 Hardship Information Request | Staff may send once the template is approved. | staff_send | reviewer, attorney | per document | ⚑ Q3 |
| L15 Identity Theft or Fraud Claim - Information Request | Attorney approves the template. Bank of America and Barclays have their own fraud procedures; follow them. | **attorney_review** (D26) | attorney | per document | fraud claim; client fraud procedures |
| L16 Overpayment Refund | Staff may send once the template is approved. | staff_send | reviewer, attorney | per document | ⚑ Q3 (money leaves the firm: per-document review recommended) |
| L17 Complaint Response | Attorney or compliance manager review required. | attorney_review | attorney ("compliance manager" -> attorney, D29) | per document | |
| L18 Repeat Dispute - Already Answered | Attorney confirms the new dispute raises no new issue before this is sent; otherwise send L02. | attorney_review | attorney | per document | |
| L19 Agreed Judgment Entry - Cover Letter | Attorney prepares and signs. Always tell the defendant they may consult a lawyer. | attorney_signs | attorney | per document | |
| L20 Settlement Stipulation - Cover Letter | Attorney prepares and signs. | attorney_signs | attorney | per document | |
| L21 Agreed Entry to Modify Garnishment - Cover Letter | Attorney prepares and signs. | attorney_signs | attorney | per document | |
| L22 Ohio Pre-Garnishment Demand | Attorney approves. The wording is the statutory form in R.C. 2716.02... Confirm against the current statute and the federal minimum wage before use. | attorney_review | attorney | per document | ⚑ "Attorney approves" could mean the template once; per document recommended (starts garnishment) |
| AMX01 Amex Debt Validation Response | Attorney reviews the package. Amex only allows documents to go to the address on file. | attorney_review | attorney | per document | ⚑ "address on file only" is a code check on the recipient |
| AMX02 Amex Settlement Confirmation with Schedule A | Attorney approves the template; the schedule must match the settlement record. | staff_send **+ settlement-authority rule** (D25) | reviewer, attorney | per document | ⚑ as L06 |
| BOA01 BoA Payment Arrangement Agreement | Attorney prepares and signs. The settlement terms paragraph is Bank of America's required wording. | attorney_signs | attorney | per document | |
| BOA02 BoA Settlement Accepted (Pending Lawsuit) | Attorney approves the template. | **attorney_review** (D26) | attorney | per document | pending lawsuit; BoA's 30-day dismissal rule |
| MID01 Midland Complaint | Attorney checks every suit-readiness point and signs. | attorney_signs | attorney | per document | |
| MID02 Midland Agreed Judgment Entry | Attorney prepares and signs; the defendant signs before filing. | attorney_signs (`judgment`) | attorney | per document | ⚑ defendant signature |

Totals (after the owner's answers): approved_once 1 (L01) · staff_send 12 · attorney_review 13 ·
attorney_signs 30.
⚑ 39 templates have text that does not fit a class cleanly.

### As firm rules (step 2; all `needs_attorney_confirmation: true`)

```yaml
- rule_key: documents.approval.classes
  description: Approval class of each document template. A template not listed cannot be mailed or filed.
  capability: generate_document
  enforcement_type: require_approval
  parameters:
    by_template: {L01: approved_once, L02: attorney_review, L03: staff_send, ..., C01: attorney_signs, ...}
    needs_attorney_confirmation: true

- rule_key: documents.approval.approved_once
  description: Template approved once by an attorney; each document is covered by a case approval.
  capability: send_document
  enforcement_type: require_approval
  parameters:
    covered_by: {L01: lifecycle.approval.pre_demand}   # the approval that covers each template
    needs_attorney_confirmation: true

- rule_key: documents.approval.staff_send        # approval_type document_review, roles [reviewer, attorney]
- rule_key: documents.approval.attorney_review   # approval_type attorney_review, roles [attorney]
- rule_key: documents.approval.attorney_signs    # approval_type legal_filing (court) / judgment / enforcement / attorney_review (letters), roles [attorney], signer: approver
```

The **test-only switch** for L01 is not code: the lifecycle test loads the rules and then syncs
one changed rule version (`documents.approval.classes` with `L01: attorney_review`), exactly as
an edited rules file would. Production rules are untouched.

## b) Playbook YAML and catalog

**Recommended: a separate `document_approval` step** between the document step and the step
that mails or files it. It is visible in the playbook, reuses the durable approval wait
(`_approval`), and the class (who approves, or whether anyone must) comes from the rules, not
from the YAML.

```yaml
- id: generate_notice
  kind: document
  template: L01
  outcomes: {generated: next}

- id: approve_notice
  kind: document_approval
  title: Approve the validation notice (exact PDF)
  document_step: generate_notice
  outcomes:
    approved: next              # a person approved this exact PDF (sha256 pinned)
    not_required: next          # approved_once: covered by its case approval
    changes_requested: escalate # someone fixes the data, then resumes at generate_notice (D24)
    rejected: escalate          # bad data, not a reason to close (D23)

- id: mail_notice
  kind: integration
  provider: print_vendor
  operation: mail_letter
  params: {document_step: generate_notice}
  outcomes: {mailed: stage:pre_suit_collection, letter_date_passed: step:generate_notice}
```

Catalog (`app/lifecycle/catalog.py`): new kind `document_approval`, outcomes
`("approved", "not_required", "changes_requested", "rejected")` (+ `failed`). Validation:
`document_step` must name a `document` step in the same stage, and **any step whose
`document_step` mails or files a document must come after a `document_approval` step for it**
(load refuses the definition otherwise). Filing gets a stub integration
`("court_efile", "file_document")` with outcomes `("filed",)`, guarded the same way, adapter not
built.

The alternative (an approval built into the `document` step, outcomes
`generated_approved / changes_requested / rejected`) is shorter YAML but hides the human wait
inside a step called "generate"; not recommended.

**The guard in code** (`mail_letter`, and the filing stub), whatever the playbook says - the
same function, called right before the vendor call:

1. the document is the latest version of its family and its status is `approved`;
2. its stored bytes hash to `documents.sha256` (decrypt + sha256), so a changed file is caught
   even for `approved_once` documents the trigger does not protect;
3. per-document classes: an `approvals` row with `status = 'approved'`,
   `target_document_id = document.id` and `target_hash = documents.sha256`;
4. `approved_once`: the template's class is still `approved_once` in the rules in force, and the
   `document.generated` event links an approved covering approval in this plan;
5. otherwise: refuse (`PermanentBusinessError`, no vendor call) naming the reason (no values).

**Changes requested -> rebuild**: the generate step runs again (new visit, new task). It sees the
latest document from that step in this plan is not approved, builds a new version
(`version + 1`, same family), marks the old one `archived` with a `document.superseded` event,
and the approval step asks again for the new sha256. ⚑ The builder is deterministic: a rebuild
only differs if someone changed the case data (or drafted text) first. Q7.

**Document status flow**

```
draft --(approval requested)--> review --approved--> approved --(mailed/filed)--> final
  |                               |--changes_requested--> archived (superseded by v+1: draft)
  |                               '--rejected-----------> archived
  '-- approved_once: stored as approved directly (as today)
```

## c) How the approver sees the PDF and what is recorded

CLI for now (Phase 5 brings the authenticated API / viewer):

* `make doc-approvals` - pending document approvals: approval id, case number, template +
  version, document id, sha256 (first 12), class, requested at, approver roles.
* `make doc-show document=<id> [by=<email>]` - decrypts the stored PDF, re-checks its sha256
  against `documents.sha256`, writes it to `.data/review/<case>-<template>-v<n>.pdf` and prints
  the path and the hash. With `by=`, records a `document.viewed` event (who, document, sha256).
  ⚑ Synthetic data only: the file on disk is decrypted.
* `make decide approval=<id> decision=approve|reject|request_changes reviewer=<email> notes=".."`
  (existing). For a document approval, `record_decision` first re-checks that the document's
  current sha256 and stored bytes still equal the approval's `target_hash`; the trigger checks
  the hash and the role again.

What is recorded:

| where | what |
|---|---|
| `approvals` | `approval_type` (from the class rule), `target_type = 'document'`, `target_id = target_document_id` = document id, `target_hash` = the PDF's sha256 at request time, `reviewer_user_id`, `status` (approved / rejected / changes_requested / withdrawn), `review_notes`, `requested_at`, `decided_at`, `request_summary` (template, version, case number, sha256) |
| `agent_tasks.result_refs` (the approval step) | `approval_id`, `document_id`, `sha256`, `approval_rule` (the class rule), outcome |
| `documents` | status changes (draft -> review -> approved -> final, or archived) |
| `case_events` | `approval.requested` (document id, version, sha256), `approval.<decision>`, `document.viewed`, `document.superseded` (old id -> new id), `letter.mailed` |

## Answers (owner, 2026-11-26)

Recorded as D17-D29 in [case_data_decisions.md](case_data_decisions.md): superseded =
`archived` + `document.superseded`; approvers reviewer / attorney only; "staff may send" letters
approved per document; C05 needs a named sign-off by the person who reviewed that DMDC result;
one approval per document (packets later); rejected and changes-requested both escalate (fix
the data, then `resume` at `generate_notice`); L06 / L07 / AMX02 also need a blocking
settlement-authority rule; BOA02 and L15 per document; supervisor and compliance manager map to
attorney. Changes: C06 attorney signs; L11 (ACH) needs a schedule of all future payments and the
consumer's signature.

The original questions, for the record:


1. **Q1 Superseded status.** Use `archived` + a `document.superseded` event (no schema change,
   recommended), or add `superseded` to the `documents.status` CHECK (schema change)?
2. **Q2 Operators.** The trigger lets only attorney / reviewer / firm_admin decide. Keep
   `staff_send` = reviewer (+ attorney) (recommended), or let operators approve (trigger change)?
3. **Q3 "Staff may send once the template is approved"** (L03, L08, L09, L10, L12, L14, L16):
   per-document `staff_send` (proposed, safer) or `approved_once` (what the text literally says)?
4. **Q4 C05 SCRA affidavit**: the signer must be the person who ran the DMDC search. Add a
   second, named sign-off by that user (a reviewer approval) before the attorney's?
5. **Q5 Packets** (C22/C23 + C24, C10 + L19, C26 + L20, C25 + L21): one approval for the packet
   or one per document (proposed: one per document now, packets later)?
6. **Q6 Reject** on the L01 approval step: `escalate` (a person decides; proposed) or
   `stage:closing_review`?
7. **Q7 Changes requested** with unchanged data rebuilds an identical PDF (new date only). Rebuild
   straight away (as you described), or escalate so someone fixes the data / drafted text and
   then `resume` to `generate_notice`?
8. **Q8 Approval classes for L06, L07, AMX02** (template approved, but amounts / terms must match
   per document): `staff_send` (proposed) or `attorney_review`?
9. **Q9 BOA02 and L15**: `approved_once` as the text says, or per-document review (pending
   lawsuit / client fraud procedures)?
10. **Q10 Roles that do not exist**: "supervisor" (C02), "compliance manager" (L17), the SCRA
    affiant (C05). Map to existing roles as above, or add roles (a `users.roles` CHECK change)?
