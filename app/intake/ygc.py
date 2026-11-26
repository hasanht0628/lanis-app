"""Fixed-width YGC placement files -> placements grouped by case id.

The layout (slices) comes from the client's `intake_config`, so each placing client can have its
own format. Pure parsing + normalisation, no judgement: problems are recorded as findings by
app/intake/checks.py. SSNs are kept in memory only: the stored per-line JSON (`RawLine.parsed`)
never contains a plaintext SSN (the intake service adds an encrypted copy).
`placement_from_records` rebuilds a Placement from those stored lines.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

SUFFIXES = {"JR", "SR", "II", "III", "IV", "V"}


@dataclass(frozen=True)
class Layout:
    slices: Mapping[str, Mapping[str, tuple[int, int | None]]]
    case_id_width: int
    product_codes: Mapping[str, str]
    mapping_version: str
    filename_date_pattern: str | None = None

    @classmethod
    def from_intake_config(cls, config: Mapping[str, Any]) -> Layout:
        if config.get("format") != "ygc_fixed_width":
            raise ValueError(f"Unsupported intake format {config.get('format')!r}")
        slices = {
            group: {name: (int(bounds[0]), bounds[1]) for name, bounds in fields.items()}
            for group, fields in config["slices"].items()
        }
        return cls(
            slices=slices,
            case_id_width=int(config["case_id_width"]),
            product_codes=dict(config.get("product_codes", {})),
            mapping_version=str(config.get("mapping_version", "unversioned")),
            filename_date_pattern=config.get("filename_date_pattern"),
        )

    def width(self, group: str, name: str) -> int | None:
        start, end = self.slices[group][name]
        return None if end is None else end - start

    def cut(self, line: str, group: str, name: str) -> str:
        start, end = self.slices[group][name]
        return line[start:end] if end is not None else line[start:]


@dataclass(frozen=True)
class AccountLine:
    line: int
    product_code: str
    account_date: date | None
    account_date_raw: str
    debt_amount: Decimal | None
    debt_amount_raw: str
    plaintiff: str
    officer_code: str


@dataclass(frozen=True)
class ConsumerLine:
    line: int
    last_name: str
    first_name: str
    middle: str
    suffix: str
    address: str
    city: str
    state: str
    zip: str
    phone: str
    ssn: str | None = field(repr=False)  # in memory only - never serialised
    dob: date | None = None
    name_fills_field: bool = False  # the name uses every character of its field: maybe cut off

    @property
    def legal_name(self) -> str:
        return " ".join(p for p in (self.first_name, self.middle, self.last_name, self.suffix) if p)


@dataclass(frozen=True)
class NoteLine:
    line: int
    date: date | None
    text: str


@dataclass
class Placement:
    case_id: str
    raw_case_ids: set[str] = field(default_factory=set)
    accounts: list[AccountLine] = field(default_factory=list)
    consumers: list[ConsumerLine] = field(default_factory=list)
    notes: list[NoteLine] = field(default_factory=list)

    @property
    def account(self) -> AccountLine | None:
        return self.accounts[0] if self.accounts else None

    @property
    def consumer(self) -> ConsumerLine | None:
        return self.consumers[0] if self.consumers else None


@dataclass(frozen=True)
class RawLine:
    number: int
    record_type: str
    raw_case_id: str
    case_id: str
    parsed: dict[str, Any]


@dataclass
class ParsedFile:
    placements: dict[str, Placement]
    lines: list[RawLine]
    unparsed_lines: list[int]
    placement_date: date | None


# ---------------------------------------------------------------- normalisation


def normalize_case_id(raw: str, width: int) -> str:
    stripped = raw.strip()
    return stripped.zfill(width) if stripped.isdigit() else stripped


def parse_date(raw: str) -> date | None:
    value = raw.strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(raw: str) -> Decimal | None:
    value = raw.strip().replace(",", "").lstrip("$")
    if not value:
        return None
    try:
        return Decimal(value).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def parse_name(raw: str) -> tuple[str, str, str, str]:
    """`LAST/FIRST MI` (suffix may follow either part) -> (last, first, middle, suffix)."""
    last_part, _, first_part = raw.strip().partition("/")
    last_tokens, first_tokens = last_part.split(), first_part.split()
    suffix = ""
    for tokens in (last_tokens, first_tokens):
        if tokens and tokens[-1].rstrip(".") in SUFFIXES:
            suffix = tokens.pop().rstrip(".")
    last = " ".join(last_tokens)
    first = first_tokens[0] if first_tokens else ""
    middle = " ".join(first_tokens[1:])
    return last, first, middle, suffix


def split_city_state(raw: str) -> tuple[str, str]:
    tokens = raw.split()
    if len(tokens) >= 2 and re.fullmatch(r"[A-Z]{2}", tokens[-1]):
        return " ".join(tokens[:-1]), tokens[-1]
    return raw.strip(), ""


# ---------------------------------------------------------------- parsing


def parse_ygc(text: str, layout: Layout, *, filename: str | None = None) -> ParsedFile:
    placements: dict[str, Placement] = {}
    lines: list[RawLine] = []
    unparsed: list[int] = []

    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        record_type = layout.cut(line, "common", "record_type")
        if record_type not in ("01", "02", "09"):
            unparsed.append(number)
            continue
        raw_case_id = layout.cut(line, "common", "case_id")
        case_id = normalize_case_id(raw_case_id, layout.case_id_width)
        placement = placements.setdefault(case_id, Placement(case_id=case_id))
        placement.raw_case_ids.add(raw_case_id)

        if record_type == "01":
            account = AccountLine(
                line=number,
                product_code=layout.cut(line, "common", "product_code").strip(),
                account_date_raw=layout.cut(line, "01", "account_date").strip(),
                account_date=parse_date(layout.cut(line, "01", "account_date")),
                debt_amount_raw=layout.cut(line, "01", "debt_amount").strip(),
                debt_amount=parse_amount(layout.cut(line, "01", "debt_amount")),
                plaintiff=layout.cut(line, "01", "plaintiff").strip(),
                officer_code=layout.cut(line, "common", "officer_code").strip(),
            )
            placement.accounts.append(account)
            parsed: dict[str, Any] = {
                "product_code": account.product_code,
                "account_date": account.account_date_raw,
                "debt_amount": account.debt_amount_raw,
                "plaintiff": account.plaintiff,
                "officer_code": account.officer_code,
            }
        elif record_type == "02":
            raw_name = layout.cut(line, "02", "name")
            last, first, middle, suffix = parse_name(raw_name)
            name_width = layout.width("02", "name")
            city, state = split_city_state(layout.cut(line, "02", "city_state"))
            ssn = layout.cut(line, "02", "ssn").strip() or None
            dob = parse_date(layout.cut(line, "02", "dob"))
            consumer = ConsumerLine(
                line=number,
                last_name=last,
                first_name=first,
                middle=middle,
                suffix=suffix,
                address=layout.cut(line, "02", "address").strip(),
                city=city,
                state=state,
                zip=re.sub(r"\D", "", layout.cut(line, "02", "zip")),
                phone=layout.cut(line, "02", "phone").strip(),
                ssn=ssn,
                dob=dob,
                name_fills_field=name_width is not None and len(raw_name.rstrip()) >= name_width,
            )
            placement.consumers.append(consumer)
            parsed = {
                "name": {"last": last, "first": first, "middle": middle, "suffix": suffix},
                "address": consumer.address,
                "city": city,
                "state": state,
                "zip": consumer.zip,
                "phone": consumer.phone,
                "ssn_present": ssn is not None,  # plaintext SSN never goes into JSON
                "dob": dob.isoformat() if dob else None,
                "name_fills_field": consumer.name_fills_field,
            }
        else:
            note = NoteLine(
                line=number,
                date=parse_date(layout.cut(line, "09", "note_date")),
                text=layout.cut(line, "09", "note_text").strip(),
            )
            placement.notes.append(note)
            parsed = {"note_date": note.date.isoformat() if note.date else None, "text": note.text}

        lines.append(RawLine(number, record_type, raw_case_id, case_id, parsed))

    placement_date = None
    if filename and layout.filename_date_pattern:
        match = re.search(layout.filename_date_pattern, filename)
        if match:
            placement_date = parse_date(match.group(1))
    return ParsedFile(placements, lines, unparsed, placement_date)


def placement_from_records(
    case_id: str,
    records: Iterable[tuple[int, str, str, Mapping[str, Any]]],
    ssn_for: Callable[[Mapping[str, Any]], str | None],
) -> Placement:
    """Rebuild a Placement from stored (line, record_type, raw_case_id, parsed) rows.

    `ssn_for(parsed)` returns the decrypted SSN for a consumer line (or None).
    """
    placement = Placement(case_id=case_id)
    for line, record_type, raw_case_id, parsed in sorted(records, key=lambda r: r[0]):
        placement.raw_case_ids.add(raw_case_id)
        if record_type == "01":
            placement.accounts.append(
                AccountLine(
                    line=line,
                    product_code=parsed["product_code"],
                    account_date=parse_date(parsed["account_date"]),
                    account_date_raw=parsed["account_date"],
                    debt_amount=parse_amount(parsed["debt_amount"]),
                    debt_amount_raw=parsed["debt_amount"],
                    plaintiff=parsed["plaintiff"],
                    officer_code=parsed["officer_code"],
                )
            )
        elif record_type == "02":
            name = parsed["name"]
            placement.consumers.append(
                ConsumerLine(
                    line=line,
                    last_name=name["last"],
                    first_name=name["first"],
                    middle=name["middle"],
                    suffix=name["suffix"],
                    address=parsed["address"],
                    city=parsed["city"],
                    state=parsed["state"],
                    zip=parsed["zip"],
                    phone=parsed["phone"],
                    ssn=ssn_for(parsed),
                    dob=date.fromisoformat(parsed["dob"]) if parsed.get("dob") else None,
                    name_fills_field=bool(parsed.get("name_fills_field", False)),
                )
            )
        else:
            placement.notes.append(
                NoteLine(
                    line=line,
                    date=date.fromisoformat(parsed["note_date"]) if parsed["note_date"] else None,
                    text=parsed["text"],
                )
            )
    return placement
