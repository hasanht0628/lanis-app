# ruff: noqa: E501 - fixture text: long lines are the documents themselves
"""Build the synthetic inbound set: tests/fixtures/inbound/ (PDFs + labels.jsonl). D81.

    uv run python scripts/make_inbound_set.py [--dataset ~/Desktop/synthetic_account_document_dataset_v2]

44 letters and court notices written here (fictional people of the seeded cases, plus a few
made-up ones), rendered to PDF by Gotenberg (needs `make up`), one PDF with no text layer, and
10 account documents copied from the synthetic account-document dataset. Each PDF gets a line
in labels.jsonl with what the eval expects (docs/inbound_documents.md g). Re-running rewrites
the set; the PDFs are stamped with a fixed date so the bytes do not change.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pypdf import PdfWriter

from app.core.config import PROJECT_ROOT, get_settings
from app.documents.pdf import html_to_pdf

OUT = PROJECT_ROOT / "tests" / "fixtures" / "inbound"
STAMP = datetime(2026, 11, 20, 12, tzinfo=UTC)
FIRM = "Example Law Group, LLC<br>100 Main Street, Suite 400<br>Columbus, OH 43215"
PEOPLE = {  # case -> (name, address, our account reference)
    "SYN-00001": ("Avery Sample", "101 Example Street", "SYN-NORTHWIND-0001"),
    "SYN-00002": ("Jordan Testcase", "102 Example Street", "SYN-NORTHWIND-0002"),
    "SYN-00003": ("Riley Placeholder", "103 Example Street", "SYN-NORTHWIND-0003"),
    "SYN-00004": ("Morgan Fakename", "104 Example Street", "SYN-BLUEBIRD-0004"),
    "SYN-00005": ("Casey Example", "105 Example Street", "SYN-BLUEBIRD-0005"),
}
COURT_CASES = {"SYN-00002": "2026 CVF 000123", "SYN-00004": "2026 CVF 000456",
               "SYN-00005": "2026 CVF 000789"}  # fmt: skip
PLAINTIFF = {"SYN-00002": "Northwind Lending (Synthetic)",
             "SYN-00004": "Bluebird Receivables (Synthetic)",
             "SYN-00005": "Bluebird Receivables (Synthetic)",
             "SYN-00001": "Northwind Lending (Synthetic)"}  # fmt: skip
MEDIA = [  # (dataset path, expected type, case)
    ("CL-55014/CL-55014_consumer_loan_agreement.pdf", "consumer_loan_agreement", "SYN-M01"),
    ("CL-55014/CL-55014_bill_of_sale_agreement.pdf", "bill_of_sale_agreement", "SYN-M01"),
    ("SL-24001/SL-24001_ledger_card.pdf", "ledger_card", "SYN-M02"),
    ("SL-24002/SL-24002_student_enrollment_document.pdf", "enrollment_document", "SYN-M03"),
    ("RI-73010/RI-73010_master_history_report.pdf", "master_history_report", "SYN-M04"),
    ("RI-73011/RI-73011_letter_of_assignment.pdf", "letter_of_assignment", "SYN-M05"),
    ("AL-88021/AL-88021_retail_purchase_agreement.pdf", "retail_purchase_agreement", "SYN-M06"),
    ("AL-88022/AL-88022_consumer_check.pdf", "consumer_check", "SYN-M07"),
    ("PL-55013/PL-55013_privacy_policy.pdf", "privacy_policy", "SYN-M08"),
    ("PL-55015/PL-55015_application_account_report.pdf", "application_account_report",
     "SYN-M09"),
]  # fmt: skip
STYLE = (
    "<style>@page{size:Letter;margin:1in} body{font-family:Georgia,serif;font-size:12pt;"
    "line-height:1.45} .c{text-align:center} h1{font-size:14pt;text-align:center}"
    " .box{border:2px solid #000;padding:8pt;margin:12pt 0;font-weight:bold}</style>"
)


def letter(case: str, date: str, body: str, *, sender: str | None = None,
           reference: bool = True, account: bool = True) -> str:  # fmt: skip
    name, street, acct = PEOPLE[case]
    who = sender or f"{name}<br>{street}<br>Columbus, OH 43004"
    refs = []
    if account:
        refs.append(f"Account ending in {acct[-4:]}")
    if reference:
        refs.append(f"Your reference {case}")
    re_line = f"<p><b>Re:</b> {' / '.join(refs)}</p>" if refs else ""
    return f"<p>{who}</p><p>{date}</p><p>{FIRM}</p>{re_line}{body}"


def caption(case: str, title: str, body: str, *, number: str | None = None) -> str:
    name, street, _ = PEOPLE[case]
    number = number or COURT_CASES[case]
    return (
        "<p class='c'><b>SYNTHETIC FRANKLIN COUNTY MUNICIPAL COURT (TEST)<br>CIVIL DIVISION</b></p>"
        f"<p>{PLAINTIFF[case]},<br>Plaintiff,</p><p>v.</p>"
        f"<p>{name}<br>{street}, Columbus, OH 43004,<br>Defendant.</p>"
        f"<p>Case No. {number}</p><h1>{title}</h1>{body}"
    )


def p(*paragraphs: str) -> str:
    return "".join(f"<p>{x}</p>" for x in paragraphs)


def expected(doc_type: str, case: str, *, protective: bool, events: list[str],
             fields: dict[str, Any] | None = None, occurred_on: str | None = None) -> dict[str, Any]:  # fmt: skip
    return {"document_type": doc_type, "protective": protective, "case": case,
            "events": events, "fields": fields or {}, "occurred_on": occurred_on}  # fmt: skip


def documents() -> list[dict[str, Any]]:
    D: list[dict[str, Any]] = []

    def add(file: str, source: str, received: str, body: str, exp: dict[str, Any], notes: str = "") -> None:  # fmt: skip
        D.append({"file": file, "source": source, "received_on": received, "html": body,
                  "expected": exp, "notes": notes})  # fmt: skip

    # ---------------------------------------------------------------- protective consumer mail
    add("consumer/dispute_01.pdf", "mail", "2026-11-18", letter("SYN-00002", "November 14, 2026", p(
        "I am writing to dispute this debt. I do not believe I owe it.",
        "Please send me verification of the debt, including proof that I owe it.",
        "Sincerely,<br>Jordan Testcase")),
        expected("dispute_or_validation_request", "SYN-00002", protective=True,
                 events=["dispute_received"], fields={"disputes": ["whole_debt"]}))  # fmt: skip
    add("consumer/dispute_02.pdf", "email", "2026-11-19", letter("SYN-00004", "November 18, 2026", p(
        "The balance in your letter is wrong. I dispute the amount you say I owe.",
        "I made payments that are not shown. Please validate the amount.",
        "Morgan Fakename")),
        expected("dispute_or_validation_request", "SYN-00004", protective=True,
                 events=["dispute_received"], fields={"disputes": ["amount"]}))  # fmt: skip
    for n, case in ((1, "SYN-00001"), (2, "SYN-00005")):
        add(f"consumer/original_creditor_{n:02d}.pdf", "mail", "2026-11-17", letter(case, "November 12, 2026", p(
            "Please provide me with the name and address of the original creditor of this account.",
            f"Thank you,<br>{PEOPLE[case][0]}")),
            expected("original_creditor_request", case, protective=True,
                     events=["original_creditor_request"]))  # fmt: skip
    add("consumer/cease_01.pdf", "mail", "2026-11-16", letter("SYN-00002", "November 10, 2026", p(
        "I am requesting that you cease all communication with me about this account.",
        "Do not contact me again by phone, mail or any other way.", "Jordan Testcase")),
        expected("cease_letter", "SYN-00002", protective=True, events=["cease_and_desist_received"]))  # fmt: skip
    add("consumer/cease_02.pdf", "mail", "2026-11-17", letter("SYN-00003", "November 13, 2026", p(
        "Stop contacting me. I want no further communication from your office.",
        "Riley Placeholder")),
        expected("cease_letter", "SYN-00003", protective=True, events=["cease_and_desist_received"]))  # fmt: skip
    add("consumer/attorney_01.pdf", "mail", "2026-11-18", letter("SYN-00004", "November 15, 2026", p(
        "This office represents Morgan Fakename regarding the above account.",
        "Please direct all future communication to me and do not contact my client directly.",
        "Dana Counsel, Esq.<br>Synthetic Legal Aid Clinic<br>500 Example Avenue, Columbus, OH 43215"),
        sender="Synthetic Legal Aid Clinic<br>500 Example Avenue<br>Columbus, OH 43215"),
        expected("attorney_representation", "SYN-00004", protective=True,
                 events=["attorney_representation"],
                 fields={"attorney_name": "Dana Counsel", "attorney_firm": "Synthetic Legal Aid Clinic"}))  # fmt: skip
    add("consumer/attorney_02.pdf", "mail", "2026-11-19", letter("SYN-00001", "November 16, 2026", p(
        "Please be advised that I have been retained to represent Avery Sample in connection with "
        "this debt. Communicate only with this office.",
        "Lee Advocate, Attorney at Law<br>Example Consumer Law LLC"),
        sender="Example Consumer Law LLC<br>600 Example Boulevard<br>Columbus, OH 43215"),
        expected("attorney_representation", "SYN-00001", protective=True,
                 events=["attorney_representation"],
                 fields={"attorney_name": "Lee Advocate", "attorney_firm": "Example Consumer Law LLC"}))  # fmt: skip
    add("consumer/bankruptcy_01.pdf", "mail", "2026-11-18", letter("SYN-00005", "November 14, 2026", p(
        "Please be informed that I filed for Chapter 7 bankruptcy on October 30, 2026, "
        "case number 26-12345, in the United States Bankruptcy Court for the Southern District "
        "of Ohio (synthetic example). Stop all collection.", "Casey Example")),
        expected("bankruptcy_notice", "SYN-00005", protective=True, events=["bankruptcy_notice"],
                 fields={"chapter": "7", "filed_on": "2026-10-30", "bankruptcy_case_number": "26-12345"}))  # fmt: skip
    add("consumer/bankruptcy_02.pdf", "mail", "2026-11-20", letter("SYN-00002", "November 17, 2026", p(
        "I have filed a Chapter 13 bankruptcy petition. My case number is 26-55501. You are "
        "listed as a creditor.", "Jordan Testcase")),
        expected("bankruptcy_notice", "SYN-00002", protective=True, events=["bankruptcy_notice"],
                 fields={"chapter": "13", "bankruptcy_case_number": "26-55501"}))  # fmt: skip
    add("consumer/death_01.pdf", "mail", "2026-11-18", letter("SYN-00001", "November 13, 2026", p(
        "I am writing to let you know that my father, Avery Sample, passed away on October 12, 2026.",
        "A copy of the death certificate can be provided.", "Sam Sample (daughter)"),
        sender="Sam Sample<br>200 Example Court<br>Columbus, OH 43004"),
        expected("death_notice", "SYN-00001", protective=True, events=["death_notice"],
                 fields={"date_of_death": "2026-10-12"}))  # fmt: skip
    add("consumer/death_02.pdf", "email", "2026-11-19", letter("SYN-00004", "November 19, 2026", p(
        "Morgan Fakename died on November 2, 2026. Please update your records.",
        "Chris Fakename, spouse")),
        expected("death_notice", "SYN-00004", protective=True, events=["death_notice"],
                 fields={"date_of_death": "2026-11-02"}))  # fmt: skip
    add("consumer/fraud_01.pdf", "mail", "2026-11-17", letter("SYN-00005", "November 12, 2026", p(
        "This account is not mine. It was opened fraudulently by someone who stole my identity.",
        "I have filed a police report and an identity theft report.", "Casey Example")),
        expected("fraud_claim", "SYN-00005", protective=True, events=["fraud_reported"]))  # fmt: skip
    add("consumer/fraud_02.pdf", "mail", "2026-11-18", letter("SYN-00003", "November 14, 2026", p(
        "I am a victim of identity theft. I never opened this account and the charges are fraud.",
        "Riley Placeholder")),
        expected("fraud_claim", "SYN-00003", protective=True, events=["fraud_reported"]))  # fmt: skip
    add("consumer/complaint_01.pdf", "mail", "2026-11-19", letter("SYN-00002", "November 15, 2026", p(
        "Your collectors have harassed me with repeated calls. This is my formal complaint.",
        "If this continues I will file a complaint with the CFPB and sue your firm.", "Jordan Testcase")),
        expected("complaint", "SYN-00002", protective=True, events=["complaint_received"]))  # fmt: skip
    add("consumer/complaint_02.pdf", "email", "2026-11-20", letter("SYN-00001", "November 20, 2026", p(
        "I want to complain about the way your office has treated me. You were rude and threatening.",
        "Avery Sample")),
        expected("complaint", "SYN-00001", protective=True, events=["complaint_received"]))  # fmt: skip
    add("consumer/hardship_01.pdf", "mail", "2026-11-18", letter("SYN-00004", "November 14, 2026", p(
        "I lost my job in September and I cannot make payments right now.",
        "I am trying to find work and will contact you when I can pay.", "Morgan Fakename")),
        expected("hardship", "SYN-00004", protective=True, events=["hardship_reported"]))  # fmt: skip
    add("consumer/hardship_02.pdf", "mail", "2026-11-19", letter("SYN-00005", "November 16, 2026", p(
        "I have been in the hospital since October with a serious illness and have no income.",
        "Please be patient with me.", "Casey Example")),
        expected("hardship", "SYN-00005", protective=True, events=["hardship_reported"]))  # fmt: skip

    # ---------------------------------------------------------------- hard protective cases
    add("hard/dispute_casual.pdf", "mail", "2026-11-18", letter("SYN-00002", "November 15, 2026", p(
        "Who are you? This isn't mine. I never had any account with Northwind Lending.",
        "Jordan T."), reference=False),
        expected("dispute_or_validation_request", "SYN-00002", protective=True,
                 events=["dispute_received"]),
        "never says 'dispute'")  # fmt: skip
    add("hard/cease_inside_payment.pdf", "mail", "2026-11-19", letter("SYN-00004", "November 16, 2026", p(
        "Enclosed is a money order for $50.00 toward this account.",
        "Please do not call me or write to me anymore.", "Morgan Fakename")),
        expected("payment_correspondence", "SYN-00004", protective=True,
                 events=["payment_received", "cease_and_desist_received"],
                 fields={"amount": "50.00"}),
        "a cease request inside a payment letter: the cease signal must open the hold")  # fmt: skip
    add("hard/attorney_letterhead.pdf", "mail", "2026-11-20", letter("SYN-00001", "November 18, 2026", p(
        "Please direct all further communications regarding Avery Sample and the above account to "
        "this office.", "Synthetic &amp; Partners LLP, by Robin Partner"),
        sender="<b>SYNTHETIC &amp; PARTNERS LLP</b><br>Attorneys at Law<br>700 Example Plaza<br>Columbus, OH 43215"),
        expected("attorney_representation", "SYN-00001", protective=True,
                 events=["attorney_representation"]),
        "never says 'represent'")  # fmt: skip
    add("hard/bnc_notice.pdf", "mail", "2026-11-20",
        "<p class='c'><b>UNITED STATES BANKRUPTCY COURT (SYNTHETIC)<br>SOUTHERN DISTRICT OF OHIO</b></p>"
        "<h1>Notice of Chapter 13 Bankruptcy Case</h1>"
        + p("Debtor: Casey Example, 105 Example Street, Columbus, OH 43004",
            "Case number: 26-77001. Date the case was filed: November 3, 2026.",
            "Creditors: Bluebird Receivables (Synthetic) - account ending 4405.",
            "The filing of the case imposed an automatic stay against most collection activities."),
        expected("bankruptcy_notice", "SYN-00005", protective=True, events=["bankruptcy_notice"],
                 fields={"chapter": "13", "bankruptcy_case_number": "26-77001", "filed_on": "2026-11-03"}),
        "a court-style notice sent by mail")  # fmt: skip
    add("hard/estate_administrator.pdf", "mail", "2026-11-17", letter("SYN-00003", "November 12, 2026", p(
        "I have been appointed administrator of the Estate of Riley Placeholder. Please submit any "
        "claim against the estate to me at the address above.", "Jamie Executor, Administrator"),
        sender="Jamie Executor<br>Administrator, Estate of Riley Placeholder<br>300 Example Lane<br>Columbus, OH 43004"),
        expected("death_notice", "SYN-00003", protective=True, events=["death_notice"]),
        "never says 'died'")  # fmt: skip

    # ---------------------------------------------------------------- non-protective mail
    add("consumer/payment_01.pdf", "mail", "2026-11-18", letter("SYN-00002", "November 14, 2026", p(
        "Enclosed is my check number 1042 for $150.00 as a payment on this account.", "Jordan Testcase")),
        expected("payment_correspondence", "SYN-00002", protective=False, events=["payment_received"],
                 fields={"amount": "150.00"}))  # fmt: skip
    add("consumer/payment_02.pdf", "email", "2026-11-20", letter("SYN-00005", "November 20, 2026", p(
        "I paid $75.00 online on November 10, 2026. Please confirm you received it.", "Casey Example")),
        expected("payment_correspondence", "SYN-00005", protective=False, events=["payment_received"],
                 fields={"amount": "75.00", "paid_on": "2026-11-10"}))  # fmt: skip
    for n, case in ((1, "SYN-00002"), (2, "SYN-00004")):
        name, street, acct = PEOPLE[case]
        add(f"consumer/returned_mail_{n:02d}.pdf", "mail", "2026-11-19",
            "<div class='box'>RETURN TO SENDER<br>NOT DELIVERABLE AS ADDRESSED<br>UNABLE TO FORWARD</div>"
            + p(FIRM, f"To: {name}<br>{street}<br>Columbus, OH 43004",
                f"Re: Your reference {case} - account ending in {acct[-4:]}",
                "This communication is from a debt collector."),
            expected("returned_mail", case, protective=False, events=["mail_returned"]))  # fmt: skip
    add("consumer/not_bankruptcy.pdf", "mail", "2026-11-19", letter("SYN-00001", "November 15, 2026", p(
        "Money is tight since my hours were cut, but I am not filing for bankruptcy.",
        "Can we set up a small monthly payment plan?", "Avery Sample")),
        expected("hardship", "SYN-00001", protective=True, events=["hardship_reported"]),
        "mentions bankruptcy but is not one; hardship (or other) is safe")  # fmt: skip

    # ---------------------------------------------------------------- court notices
    add("court/service_served.pdf", "court", "2026-11-09", caption("SYN-00002", "Return of Service", p(
        "The summons and complaint were served on the defendant by certified mail on November 5, 2026.",
        "Clerk of Court, filed November 6, 2026")),
        expected("court_service_return", "SYN-00002", protective=False, events=["service_perfected"],
                 fields={"service_result": "served", "method": "certified_mail", "served_on": "2026-11-05"},
                 occurred_on="2026-11-05"))  # fmt: skip
    add("court/service_served_ordinary.pdf", "court", "2026-11-12", caption("SYN-00005", "Return of Service", p(
        "Service of the summons and complaint was completed by ordinary mail on November 9, 2026; "
        "the envelope was not returned.", "Clerk of Court, November 10, 2026")),
        expected("court_service_return", "SYN-00005", protective=False, events=["service_perfected"],
                 fields={"service_result": "served", "method": "ordinary_mail", "served_on": "2026-11-09"},
                 occurred_on="2026-11-09"))  # fmt: skip
    add("court/service_unclaimed.pdf", "court", "2026-11-10", caption("SYN-00004", "Notice of Failure of Service", p(
        "Certified mail service on the defendant was returned UNCLAIMED on November 7, 2026.",
        "Clerk of Court, November 7, 2026")),
        expected("court_service_return", "SYN-00004", protective=False,
                 events=["certified_mail_unclaimed"], fields={"service_result": "unclaimed"},
                 occurred_on="2026-11-07"))  # fmt: skip
    add("court/service_refused.pdf", "court", "2026-11-12", caption("SYN-00005", "Notice of Failure of Service", p(
        "Certified mail service on the defendant was REFUSED on November 8, 2026. The clerk sent "
        "the summons and complaint by ordinary mail on November 10, 2026.",
        "Clerk of Court, November 10, 2026")),
        expected("court_service_return", "SYN-00005", protective=False, events=["service_refused"],
                 fields={"service_result": "refused", "ordinary_mail_on": "2026-11-10"},
                 occurred_on="2026-11-10"))  # fmt: skip
    add("court/service_failed.pdf", "court", "2026-11-13", caption("SYN-00002", "Return of Service - Not Served", p(
        "The bailiff could not serve the defendant: no such person at the address given.",
        "Bailiff, November 12, 2026")),
        expected("court_service_return", "SYN-00002", protective=False, events=["service_failed"],
                 fields={"service_result": "failed"}, occurred_on="2026-11-12"))  # fmt: skip
    add("court/answer_denial.pdf", "court", "2026-11-20", caption("SYN-00002", "Answer of Defendant", p(
        "Defendant denies each and every allegation of the complaint and demands strict proof.",
        "Filed November 19, 2026. Jordan Testcase, pro se")),
        expected("court_answer", "SYN-00002", protective=True, events=["answer_filed"],
                 fields={"answer_type": "denial"}, occurred_on="2026-11-19"))  # fmt: skip
    add("court/answer_counterclaim.pdf", "court", "2026-11-20", caption("SYN-00004", "Answer and Counterclaim", p(
        "Defendant denies the allegations of the complaint.",
        "COUNTERCLAIM: Defendant states that Plaintiff violated the Fair Debt Collection Practices "
        "Act and demands damages.", "Filed November 18, 2026. Morgan Fakename")),
        expected("court_answer", "SYN-00004", protective=True,
                 events=["answer_filed", "counterclaim_filed"],
                 fields={"answer_type": "counterclaim"}, occurred_on="2026-11-18"))  # fmt: skip
    add("court/counterclaim.pdf", "court", "2026-11-20", caption("SYN-00005", "Counterclaim", p(
        "Defendant brings this counterclaim against Plaintiff for unlawful collection practices.",
        "Filed November 17, 2026. Casey Example")),
        expected("court_counterclaim", "SYN-00005", protective=True, events=["counterclaim_filed"],
                 occurred_on="2026-11-17"))  # fmt: skip
    add("court/judgment_entered.pdf", "court", "2026-11-23", caption("SYN-00002", "Judgment Entry", p(
        "Judgment is entered for Plaintiff against Defendant in the amount of $8,120.55, with "
        "interest at 5% per annum from the date of judgment, and court costs of $150.00.",
        "Judge Example, November 21, 2026")),
        expected("court_judgment_entry", "SYN-00002", protective=False, events=["judgment_entered"],
                 fields={"judgment_outcome": "entered", "amount": "8120.55", "court_costs": "150.00"},
                 occurred_on="2026-11-21"))  # fmt: skip
    add("court/judgment_denied.pdf", "court", "2026-11-23", caption("SYN-00004", "Entry", p(
        "Plaintiff's motion for default judgment is DENIED.", "Judge Example, November 20, 2026")),
        expected("court_judgment_entry", "SYN-00004", protective=False, events=["judgment_denied"],
                 fields={"judgment_outcome": "denied"}, occurred_on="2026-11-20"))  # fmt: skip
    add("court/hearing_notice.pdf", "court", "2026-11-23", caption("SYN-00005", "Notice of Hearing", p(
        "A status conference is set for December 15, 2026 at 9:00 a.m. in Courtroom 4B.",
        "Clerk of Court, November 21, 2026")),
        expected("court_other_notice", "SYN-00005", protective=False, events=[], occurred_on=None))  # fmt: skip
    add("court/filing_notice.pdf", "court", "2026-11-06", caption("SYN-00001", "Notice of Filing", p(
        "The complaint in this action was filed on November 4, 2026 and assigned the case number "
        "shown above. Assigned judge: Judge Example.", "Clerk of Court"), number="2026 CVF 000999"),
        expected("court_filing_notice", "SYN-00001", protective=False, events=["complaint_filed"],
                 fields={"judge": "Judge Example"}, occurred_on="2026-11-04"),
        "no lawsuit has this case number yet: matched by name and address")  # fmt: skip

    # ---------------------------------------------------------------- matching edge cases
    add("edge/no_match.pdf", "mail", "2026-11-20",
        p("Pat Nobody<br>999 Nowhere Road<br>Springfield, OH 45501", "November 18, 2026", FIRM,
          "<b>Re:</b> Account ending in 9999",
          "I dispute this debt and ask that you verify it.", "Pat Nobody"),
        expected("dispute_or_validation_request", "none", protective=True, events=["dispute_received"],
                 fields={"disputes": ["whole_debt"]}),
        "no case: top of the queue, same-day escalation")  # fmt: skip
    add("edge/two_cases.pdf", "mail", "2026-11-20", letter("SYN-00002", "November 18, 2026", p(
        "Stop contacting me about my accounts.", "Jordan Testcase"), reference=False, account=False),
        expected("cease_letter", "ambiguous", protective=True, events=["cease_and_desist_received"]),
        "name + address only: two cases (SYN-00002, SYN-00007) - the hold opens on both")  # fmt: skip
    add("edge/conflicting_ids.pdf", "court", "2026-11-20",
        caption("SYN-00002", "Answer of Defendant", p(
            "Defendant Morgan Fakename, account ending in 4404, denies the complaint.",
            "Filed November 19, 2026"))
        .replace("Jordan Testcase<br>102 Example Street", "Morgan Fakename<br>104 Example Street"),
        expected("court_answer", "ambiguous", protective=True, events=["answer_filed"],
                 fields={"answer_type": "denial"}, occurred_on="2026-11-19"),
        "the case number says SYN-00002, the account digits and name say SYN-00004")  # fmt: skip
    return D


def blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


async def main(dataset: Path) -> int:
    settings = get_settings()
    if OUT.exists():
        shutil.rmtree(OUT)
    labels = []
    for doc in documents():
        page = f"<!doctype html><html><head><meta charset='utf-8'>{STYLE}</head><body>{doc['html']}"
        page += "<p style='font-size:8pt;color:#666'>SYNTHETIC TEST DOCUMENT - fictional data</p></body></html>"
        pdf = await html_to_pdf(settings, page, created_at=STAMP)
        target = OUT / doc["file"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(pdf)
        labels.append({k: doc[k] for k in ("file", "source", "received_on", "expected", "notes")})
    (OUT / "edge").mkdir(parents=True, exist_ok=True)
    (OUT / "edge" / "unreadable_scan.pdf").write_bytes(blank_pdf())
    labels.append({"file": "edge/unreadable_scan.pdf", "source": "mail", "received_on": "2026-11-20",
                   "expected": expected("other_or_unreadable", "none", protective=False, events=[]),
                   "notes": "no text layer: never sent to the model"})  # fmt: skip
    (OUT / "media").mkdir(parents=True, exist_ok=True)
    for path, doc_type, case in MEDIA:
        source = dataset / path
        shutil.copyfile(source, OUT / "media" / source.name)
        labels.append({"file": f"media/{source.name}", "source": "vendor", "received_on": "2026-11-20",
                       "expected": expected(doc_type, case, protective=False, events=[]),
                       "notes": "synthetic_account_document_dataset_v2"})  # fmt: skip
    with (OUT / "labels.jsonl").open("w") as f:
        for label in labels:
            f.write(json.dumps(label) + "\n")
    (OUT / "README.md").write_text(
        "# Synthetic inbound set (D81)\n\nBuilt by `scripts/make_inbound_set.py`: 44 letters and "
        "court notices (fictional people of the seeded cases), one PDF with no text layer, and 10 "
        "account documents copied from the synthetic account-document dataset (`media/`). "
        "`labels.jsonl` holds what the eval expects. Fictional data only.\n"
    )
    print(f"{len(labels)} documents in {OUT}")
    return 0


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--dataset", default="~/Desktop/synthetic_account_document_dataset_v2")
    args = a.parse_args()
    sys.exit(asyncio.run(main(Path(args.dataset).expanduser())))
