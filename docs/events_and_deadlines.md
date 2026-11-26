# Events and deadlines (pieces 2, 3 and 7)

A step that waits for an event **or** a deadline, events that do not open holds, and court-day
deadline math in one calendar module. Written 2026-11-26 and **built the same day** with the
owner's answers (all recommendations; [case_data_decisions.md](case_data_decisions.md) D31-D39,
O16): `app/lifecycle/calendar.py`, `rules/calendars.yaml`, `app/services/deadlines.py`,
`app/services/events.py`, the `await` step in the engine. Not built: an Ohio court calendar
(O16; court-day counting refuses to run), background deadlines (piece 8), verification (piece 5),
any real litigation rule or stage. The tests use a test-only playbook
(`tests/support/await_playbook.py`).

## What exists today (and what it means)

* `wait` (`_wait` in `app/workflows/case_lifecycle.py`) calls `open_deadline`: `due_at =
  from_event.occurred_at + days` (an exact instant, **UTC**, `jurisdiction_timezone = 'UTC'`),
  one durable timer, then `complete_deadline`. Only a routing hold (`on_open`) cuts it short.
  **When a hold interrupts it, the deadline row is left `open` forever** (a gap; fixed below).
  `open_deadline` is idempotent per (case, source event, deadline type), so a second visit
  re-uses the first row even after it was used up.
* `report_event` (workflow Update) only opens a hold (`spec.events[...].hold` is required). It
  writes `hold.opened` with the event type in the payload; there is **no case event named after
  the event itself**, so nothing can look for "an answer was filed" later.
* Reporters: any active `operator`, `reviewer`, `attorney`, `firm_admin` (`REPORTER_ROLES`).
  Agents and vendor feeds cannot report events yet (the mail-sorting agent is not built).
* `case_events` has both `occurred_at` and `recorded_at`; `case_deadlines` has `due_at`,
  `jurisdiction_timezone`, `status` (open / completed / cancelled / superseded),
  `source_event_id`, `approved_rule_ref`, `calculation_inputs` (jsonb). **No new tables or
  columns are needed.**
* Reg F business days are counted inside `app/documents/case_data.py` (`add_business_days`)
  with the holiday list inside `lifecycle.validation.period_end`.
* Continue-as-new only happens **between** steps, so a waiting step is never split across runs.

## a) YAML: `await` and events; catalog

### Events

```yaml
events:
  dispute_received:                      # as today: opens a hold
    title: Dispute or validation request received
    hold: dispute
    reported_by: [operator, reviewer, attorney, firm_admin]
    needs_verification: false
  answer_filed:                          # no hold: only resolves an await
    title: Answer filed by the defendant
    reported_by: [operator, reviewer, attorney]
    needs_verification: true             # e.g. a court-docket feed must be checked first
    dated: true                          # the report must say when it happened (occurred_on)
  counterclaim_filed:
    title: Counterclaim filed
    hold: counterclaim                   # opens a hold AND resolves an await
    reported_by: [reviewer, attorney]
    needs_verification: true
    dated: true
```

* `hold` becomes optional. `reported_by` lists the roles that may report it; **validation
  rejects an empty list**. For definitions already stored (pinned by running plans), a missing
  `reported_by` defaults to today's reporter roles, so old versions still parse (Q6).
* `needs_verification`: piece 5 builds verification. Now: a report by an active **person** with
  an allowed role counts as verified (`verified_by` = that person). A report from an **agent or
  vendor feed** of an event that needs verification is refused (Q5).
* `dated` (new, proposed): the report carries `occurred_on`, the date it really happened (an
  answer's filing date), not just when someone told us. This is what decides a race with a
  deadline (see b, Q3).
* Every report writes a case event **named after the event** (`event_type = 'answer_filed'`,
  `occurred_at` = the date it happened at the start of that day in the case time zone, or the
  report time if not dated; payload: reporter, source person/agent/vendor, verified,
  needs_verification, note, occurred_on). Holds are opened as today, in addition.

### The `await` step

```yaml
- id: await_answer
  kind: await
  title: Wait for the answer, or the answer period to run out
  deadline_rule: litigation.answer_period          # how long, from which event, how counted
  events: [answer_filed, counterclaim_filed]
  outcomes:
    answer_filed: next
    counterclaim_filed: stage:counterclaim
    elapsed: stage:default_judgment_review
```

Catalog (`app/lifecycle/catalog.py`): `await` joins `STEP_KINDS`; its possible outcomes are the
step's own `events` plus `elapsed` (plus `failed`). Validation (`definition.py`) rejects:

* an `events` entry that is not in the definition's `events:`; an empty `events` list;
* a `deadline_rule` not in force, or not a `deadline_check` rule;
* an event (or `elapsed`) outcome not mapped, or an outcome that is neither;
* an event no role may report (`reported_by: []`) or with an unknown role;
* (as today) unreachable steps, bad targets.

`wait` stays in YAML (existing definitions and the pre-suit wait use it) and runs the **same
code** as an `await` with no events (e).

## b) How the workflow waits on "event or timer"

```
await step starts (begin_step, gate as today)
 1. activity open_await(case, task, rule, events)                 [one DB transaction]
      - counting start = the rule's from_event (latest such case event)
      - due = due_date(start, rule, jurisdiction, calendar)       -> case_deadlines row (open),
        idempotent per task id (a new visit = a new row)
      - already = earliest VERIFIED case event of one of `events` with occurred_at >= start
      -> {deadline_id, due_at, explanation, already: {event_id, event_type} | null}
 2. if already: resolve at once (no timer)
 3. else: wait_condition(matched OR interrupt, timeout = due_at - workflow.now())
      matched = an event of `events` reported (Update) since this step began
 4. resolve:
      event      -> close_deadline(cancelled, by event)  -> outcome <event_type>
      timer      -> close_deadline(completed)            -> outcome elapsed
      interrupt  -> close_deadline(cancelled, interrupted) -> INTERRUPTED (as today)
```

* **Events reported before the step started** are found by step 1 in the database (they were
  recorded by their own Update). An event reported **while** step 1 runs is caught too: every
  `report_event` Update also appends `(event_id, event_type)` to an in-memory list with a
  sequence number; the await looks at entries after the sequence number taken when the step
  began, plus step 1's answer. Same event in both: de-duplicated by id. No window where an
  early answer is missed.
* **Ordering** is Temporal's: Updates and the timer are events in one history, handled one at a
  time, so "first" is well defined and the same on replay. If an Update and the timer land in
  the same workflow task, the code checks the event first (it was accepted before the timer
  was handled).
* **The real date wins, not the report time** (dated events): if the timer fires first but an
  `answer_filed` is reported later with `occurred_on` on or before the due date, the case has
  already gone down `elapsed`; the late report is recorded and **escalates** ("answer filed
  before the deadline but reported after it") instead of being silently ignored (Q3). Piece 8's
  default-judgment path also starts with an attorney check of the docket (C04 is
  attorney_signs).
* **While a decision or an interrupt is being handled** (the case is on an approval step, or
  returning INTERRUPTED): the event is still recorded in `case_events` by its Update. It
  resolves nothing then; a later await finds it in step 1 if it happened after that await's
  counting start.
* **Routing holds** interrupt as today; the deadline is **cancelled** (not left open).
* **Worker restart mid-wait:** the timer is durable and the in-memory list is rebuilt by
  replay. **Continue-as-new** never happens mid-step; a later await re-reads the database.
* Workflow code reads no clock and does no I/O: `workflow.now()` for the remaining time,
  activities for everything else.

What is written:

| when | case_deadlines | case_events |
|---|---|---|
| step starts | new row: `status open`, `due_at`, `jurisdiction_timezone`, `source_event_id` (from_event), `approved_rule_ref` (rule@v), `calculation_inputs` = rule version, calendar version, start, counting parameters, explanation lines, task id | `deadline.opened` (deadline id, due date, rule, calendar) |
| event reported (any time) | - | `<event key>` (reporter, source, verified, occurred_on, note), + `hold.opened` if the event has a hold |
| event resolves the await | `status cancelled`, `completed_at` | `deadline.cancelled` (by event id / type) |
| deadline elapses | `status completed`, `completed_at` | `deadline.elapsed` |
| routing hold interrupts | `status cancelled` | `deadline.cancelled` (interrupted, hold) |
| dated event reported late | - | `<event key>` + escalation ("reported after its deadline") |

## c) Counting rules and calendar files

### `due_date(start, rule, jurisdiction, calendar_version) -> DueDate`

Pure function in a new `app/lifecycle/calendar.py` (no I/O, no clock). Returns the due **date**,
the moment it takes effect (`due_at`, in the jurisdiction's time zone), and an explanation, e.g.

```
start: 2026-11-25 10:13 America/New_York (validation_notice.mailed) -> day 0 = 2026-11-25
count 45 calendar days, start day excluded -> 2027-01-09
roll forward: none
takes effect: start of 2027-01-09 America/New_York (2027-01-09T05:00:00Z)
rule lifecycle.suit.earliest_after_notice@v2, calendar calendar.us_federal_holidays@v1
```

### Rule format (all counting choices are rule data)

```yaml
- rule_key: lifecycle.suit.earliest_after_notice
  enforcement_type: deadline_check
  parameters:
    from_event: validation_notice.mailed
    deadline_type: suit_earliest_date
    count:                              # one or more counts, applied in order
      - {days: 45, unit: calendar_days} # calendar_days | business_days | court_days
    start_day: excluded                 # excluded | included
    roll_forward: none                  # none | next_business_day | next_court_day
    mail_service_extra_days: 0          # added when the from_event says service was by mail
    takes_effect: start_of_day          # start_of_day (earliest-date rules) | end_of_day (deadlines)
    calendar: calendar.us_federal_holidays   # which holiday calendar (business / court days)
    timezone_rule: documents.jurisdiction_timezone
    source: Collections lifecycle map (2023), stage 06
    needs_attorney_confirmation: true
```

* `business_days` / `court_days` skip Saturdays, Sundays and the calendar's holidays;
  `calendar_days` count every day (the calendar is then used only for `roll_forward`).
* `end_of_day` = the deadline runs out when the due date ends in the jurisdiction (the timer
  fires at the next local midnight); `start_of_day` = the date becomes allowed when it begins.
* Reg F reuses it: `lifecycle.validation.period_end` becomes `count: [{days: 5, unit:
  business_days}, {days: 30, unit: calendar_days}]`, `start_day: excluded`, `roll_forward:
  none`, `calendar: calendar.us_federal_holidays` - same dates as today (the builder's tests
  pin January 2, 2027 for a November 25, 2026 letter). Its holiday list moves into the calendar.
* **No litigation counting rule is shipped in this task.** The tests use test-only rules
  (e.g. "answer within 28 days"). The real answer period (Civ.R. 12(A): 28 days after service),
  Ohio's counting rule (Civ.R. 6(A): exclude the day of the event, a last day on a weekend or
  legal holiday rolls to the next day, periods under 7 days skip intermediate weekends and
  holidays) and mail days (Civ.R. 6(D), which applies to papers served under Civ.R. 5, not to
  summons) are piece 8, each with its source and `needs_attorney_confirmation: true`. I name
  these sources from general knowledge; they need confirming against the current rules.

### Calendar files

New `rules/calendars.yaml`, loaded by `make load-rules` into `policy_rules` (versioned exactly
like rules: a change = a new version, the old one retired; no new table):

```yaml
calendars:
  - key: calendar.us_federal_holidays
    description: Legal public holidays (5 U.S.C. 6103(a)) with the dates they are observed.
    weekend: [saturday, sunday]
    source: 5 U.S.C. 6103(a); OPM observed dates
    needs_attorney_confirmation: true
    years:
      "2026": [{date: 2026-01-01, name: New Year's Day}, ..., {date: 2026-12-25, name: Christmas Day}]
      "2027": [...]
  - key: calendar.oh_courts
    description: Days Ohio courts are closed (court days).
    source: UNKNOWN - needs your source (Q2)
    ...
```

The calendar version used is the policy rule ref (`calendar.us_federal_holidays@v1`). A
count that needs a year the calendar does not list **fails** (as the builder does today). A
calendar is never edited in place, so an old deadline can always be re-computed from its
`calculation_inputs` with the calendar version it names.

### The existing 45-day pre-suit wait

Today: `due_at = mailed_at + 45 x 24h` (an instant, UTC). With the rule above:

* **The due date is the same** (Ohio date of mailing + 45). Exception: across a daylight-saving
  change, 45 x 24h can move the local time by an hour; a letter mailed between 23:00 and
  midnight could land on the next date today. The new math is a pure date count, so it has no
  such edge.
* **The moment it fires differs:** today at the time of day the letter was mailed (UTC); with
  `takes_effect: start_of_day` at 00:00 Ohio time on the due date - up to ~24 hours earlier.
  If you want the instant to stay identical, the rule can use `takes_effect: same_time_as_start`
  (a third option kept only for this compatibility). Q1.
* The integration test that asserts `(due_at - mailed).days == 45` changes to assert the due
  date (`local date(due_at) == local date(mailed) + 45`).
* The pre-suit wait needs the case's time zone (`documents.jurisdiction_timezone`, Ohio only
  today); a non-Ohio case never gets that far (its notice is refused, D7).

## d) Overlapping deadlines

**Proposal for this task: one await at a time per case**, because the lifecycle is one
sequential runner and an await is a step. `case_deadlines` already allows several open rows per
case; this task only opens them from `await` / `wait` steps.

What the limit means for piece 8: a stage can wait for one thing at a time. Clocks that must run
**alongside** the main path (reply to a counterclaim while the case also waits for a hearing;
SCRA freshness; payment notices) need either:

1. a check before the step that depends on them (SCRA freshness already works this way), or
2. **background deadlines** (proposed for piece 8): a deadline opened by an event or a step
   that runs as its own timer in the same workflow; when it elapses it raises an event
   (e.g. `counterclaim_reply_due`) that can open a hold or resolve an await. The main path stays
   one await at a time, and every clock is still a `case_deadlines` row with its explanation.

Not built now unless you agree.

## e) Existing `wait` steps

Only `wait_suit_eligibility` (pre-suit, 45 days). Proposal: **keep it a `wait`**, and make
`wait` run the same code as an `await` with no events (same deadline math, same records,
deadline cancelled on interrupt). Moving it to `await` would only make sense if an event should
end the pre-suit wait early or route it (e.g. a payment received); none does today.

## Questions

1. **Q1 Pre-suit timing.** Count by date and take effect at the **start of the due day** in
   Ohio (recommended: dates everywhere; same due date, fires up to ~24h earlier), or keep the
   exact instant (`same_time_as_start`)?
2. **Q2 Ohio court holidays.** I don't know the authoritative list (R.C. 1.14 legal holidays?
   plus each court's own closures). Please give the source, or the list for 2026-2027; until
   then `court_days` counting refuses to run. The federal list (5 U.S.C. 6103(a)) I can
   supply, marked for confirmation.
3. **Q3 Late reports of dated events.** An answer filed before the deadline but reported after
   it elapsed: escalate (recommended), or re-route the case automatically?
4. **Q4 One await at a time** now, background deadlines in piece 8 (recommended)?
5. **Q5 Unverified agent / vendor reports.** Refuse them outright (as you wrote; nothing is
   recorded), or record them as unverified (`<event>` with `verified: false`) so piece 5 can
   verify them later, without resolving anything (recommended)?
6. **Q6 Older definitions.** Default `reported_by` to today's reporter roles when a stored
   definition has none (recommended), so pinned plans keep working?
7. **Q7 The open-deadline gap.** Cancel a deadline when a hold interrupts `wait` (recommended;
   today it stays `open`)?
8. **Q8 `dated` events.** Require `occurred_on` for events that resolve awaits (recommended),
   and store it as the case event's `occurred_at` (the report time stays in `recorded_at`)?
9. **Q9 Calendars in `policy_rules`** (versioned like rules, no new table) - OK?
