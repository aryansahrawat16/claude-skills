"""Shared bits for the month-end-close scripts.

Loading the two CSV formats, money as integer cents, text similarity,
and the audit report folder (hashes, settings, manifest).
"""
from __future__ import annotations

import csv
import hashlib
import json
import platform
import re
import shutil
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

TOOL_VERSION = "0.1.0"


class InputError(ValueError):
    """Bad input file. Always says which file and row so it can be fixed."""


# ---------- money ----------

def to_cents(raw) -> Optional[int]:
    """'1,234.50' / '$12' / '(12.00)' / '-3.1' -> int cents. Blank -> None.

    Goes through Decimal so 0.1 + 0.2 style float error never shows up.
    """
    s = str(raw).strip()
    if s.startswith("'"):  # the expense app escapes leading '-' for excel
        s = s[1:]
    s = s.replace("$", "").replace(",", "").replace("CAD", "").strip()
    if s == "" or s.lower() == "nan":
        return None
    negative = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        value = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"not a number: {raw!r}")
    cents = int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return -cents if negative else cents


def fmt(cents: Optional[int]) -> str:
    """int cents -> '1234.56'. Used for every number written to an output."""
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def fmt_money(cents: Optional[int]) -> str:
    """int cents -> '$1,234.56' / '-$12.00' for reports people read."""
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"


# ---------- dates ----------

DATE_FORMATS = ["%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y", "%b %d, %Y", "%Y%m%d"]


def pick_date_format(values: List[str]) -> Optional[str]:
    # one format for the whole file so 03/04 vs 04/03 can't flip halfway down
    values = [v.strip() for v in values if v.strip()]
    for f in DATE_FORMATS:
        try:
            for v in values:
                datetime.strptime(v, f)
            return f
        except ValueError:
            continue
    return None


def month_bounds(day: date):
    start = day.replace(day=1)
    nxt = (start.replace(year=start.year + 1, month=1) if start.month == 12
           else start.replace(month=start.month + 1))
    return start, (pd.Timestamp(nxt) - pd.Timedelta(days=1)).date()


# ---------- text similarity ----------

# words that show up on bank lines but say nothing about the merchant
NOISE = {
    "pos", "purchase", "debit", "credit", "visa", "mc", "card", "interac", "sq", "tst",
    "payment", "pmt", "the", "inc", "ltd", "llc", "ca", "on", "www", "com", "store",
    "ref", "txn", "and",
}


def tokens(text: str) -> List[str]:
    words = re.sub(r"[^a-z]+", " ", str(text).lower()).split()
    return [w for w in words if w not in NOISE and len(w) > 1]


def similarity(a: str, b: str) -> float:
    """0..1 score for two descriptions. Max of word overlap and character similarity,
    so 'UBER *TRIP HELP.UBER.COM' vs 'Uber ride home' still scores well."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    sa, sb = set(ta), set(tb)
    overlap = len(sa & sb) / len(sa | sb)
    chars = SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()
    return round(max(overlap, chars), 4)


MONTHS = {
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug",
    "sep", "sept", "oct", "nov", "dec",
}


def merchant_key(text: str) -> str:
    """Rough merchant name used to group transactions in flux drivers.
    Titles in the expense app look like "Rent - November" or "Amazon - desk lamp",
    so keep the part before " - " and drop month names."""
    head = str(text).split(" - ")[0]
    t = [w for w in tokens(head) if w not in MONTHS]
    return " ".join(t[:2]) if t else "(no description)"


# ---------- loading ----------

def _read_rows(path: Path):
    """Returns (header, rows). Each row gets source_row = its line in the file
    (header is line 1), which is also the row number you'd see in Excel."""
    if not path.exists():
        raise InputError(f"{path}: file not found")
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        try:
            header = [h.strip().lower() for h in next(reader)]
        except StopIteration:
            raise InputError(f"{path.name}: file is empty")
        rows = []
        for record in reader:
            if not any(c.strip() for c in record):
                continue
            rows.append({"source_row": reader.line_num, **dict(zip(header, record))})
    return header, rows


def _parse_dates(rows, col, path):
    fmt_ = pick_date_format([r[col] for r in rows])
    if fmt_ is None:
        bad = next((r for r in rows if pick_date_format([r[col]]) is None), rows[0])
        raise InputError(f"{path.name} row {bad['source_row']}: can't read date {bad[col]!r}")
    for r in rows:
        r["date"] = datetime.strptime(r[col].strip(), fmt_).date()


BANK_DATE = ["date", "transaction date", "posted date", "posting date", "trans date"]
BANK_DESC = ["description", "details", "memo", "payee", "merchant", "name", "transaction"]
BANK_AMOUNT = ["amount", "transaction amount"]
BANK_DEBIT = ["debit", "withdrawal", "withdrawals", "money out"]
BANK_CREDIT = ["credit", "deposit", "deposits", "money in"]
BANK_BALANCE = ["balance", "running balance"]


def _find(header, names):
    return next((n for n in names if n in header), None)


def load_bank(path) -> pd.DataFrame:
    """Bank statement CSV. Needs a date, a description and either a signed Amount
    (negative = money out) or Debit/Credit columns. Balance is optional."""
    path = Path(path)
    header, rows = _read_rows(path)
    if not rows:
        raise InputError(f"{path.name}: no transactions")
    date_c, desc_c = _find(header, BANK_DATE), _find(header, BANK_DESC)
    amt_c, deb_c, cred_c = _find(header, BANK_AMOUNT), _find(header, BANK_DEBIT), _find(header, BANK_CREDIT)
    bal_c = _find(header, BANK_BALANCE)
    if not date_c or not desc_c or not (amt_c or deb_c or cred_c):
        raise InputError(f"{path.name}: need Date, Description and Amount (or Debit/Credit) columns, got {header}")
    _parse_dates(rows, date_c, path)

    out = []
    for r in rows:
        try:
            if amt_c:
                cents = to_cents(r[amt_c])
            else:
                debit = to_cents(r.get(deb_c, "")) if deb_c else None
                credit = to_cents(r.get(cred_c, "")) if cred_c else None
                cents = (credit or 0) - abs(debit or 0)
            balance = to_cents(r[bal_c]) if bal_c else None
        except ValueError as e:
            raise InputError(f"{path.name} row {r['source_row']}: {e}")
        if cents is None:
            raise InputError(f"{path.name} row {r['source_row']}: missing amount")
        out.append({
            "source_file": path.name, "source_row": r["source_row"], "date": r["date"],
            "description": r[desc_c].strip(), "cents": cents, "balance_cents": balance,
        })
    return pd.DataFrame(out)


LEDGER_COLUMNS = ["id", "title", "amount", "category", "date", "notes"]


def _unescape(text: str) -> str:
    # undo the expense app's csv_safe(): "'=SUM" -> "=SUM"
    return text[1:] if text[:2] in ("'=", "'+", "'-", "'@") else text


def load_ledger(path) -> pd.DataFrame:
    """Ledger CSV in the expense app export format: ID,Title,Amount,Category,Date,Notes.

    Amount is money spent (positive). A negative Amount is treated as a refund.
    `cents` is the cash effect (spend of 12.50 -> -1250) so it lines up with the bank.
    """
    path = Path(path)
    header, rows = _read_rows(path)
    missing = [c for c in ["title", "amount", "category", "date"] if c not in header]
    if missing:
        raise InputError(f"{path.name}: missing columns {missing}. Expected {','.join(c.title() if c != 'id' else 'ID' for c in LEDGER_COLUMNS)}")
    if not rows:
        return pd.DataFrame(columns=["source_file", "source_row", "id", "date", "description",
                                     "category", "notes", "spend_cents", "cents"])
    _parse_dates(rows, "date", path)
    out = []
    for r in rows:
        try:
            spend = to_cents(r["amount"])
        except ValueError as e:
            raise InputError(f"{path.name} row {r['source_row']}: {e}")
        if spend is None:
            raise InputError(f"{path.name} row {r['source_row']}: missing amount")
        out.append({
            "source_file": path.name, "source_row": r["source_row"], "id": r.get("id", "").strip(),
            "date": r["date"], "description": _unescape(r["title"].strip()),
            "category": r["category"].strip() or "Other", "notes": _unescape(r.get("notes", "").strip()),
            "spend_cents": spend, "cents": -spend,
        })
    return pd.DataFrame(out)


def ref(row) -> str:
    """'bank.csv:7' style pointer back to the source line."""
    return f"{row['source_file']}:{int(row['source_row'])}"


# ---------- audit trail ----------

def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def new_report_dir(root, kind: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = Path(root)
    d = root / f"{kind}-{stamp}"
    n = 2
    while d.exists():
        d = root / f"{kind}-{stamp}-{n}"
        n += 1
    d.mkdir(parents=True)
    return d


def copy_inputs(report_dir: Path, inputs: Dict[str, Path]) -> Dict[str, dict]:
    """Copy each input into the report folder and record its hash, so the folder
    is enough on its own to re-run and check the result."""
    info = {}
    for name, src in inputs.items():
        src = Path(src)
        # keep the original file name: row refs like "bank.csv:7" use it, and a
        # replay from the copy has to produce byte-identical output
        dest = report_dir / "inputs" / name / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        info[name] = {
            "original_path": str(src.resolve()),
            "copied_to": str(dest.relative_to(report_dir)),
            "sha256": sha256_file(src),
        }
    return info


def write_manifest(report_dir: Path, tool: str, settings: dict, inputs: Dict[str, dict],
                   outputs: List[Path], command: List[str]) -> Path:
    manifest = {
        "tool": f"month-end-close/{tool}",
        "tool_version": TOOL_VERSION,
        "run_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "pandas": pd.__version__,
        "command": command,
        "settings": settings,
        "inputs": inputs,
        # outputs never contain the timestamp, so these hashes are stable across re-runs
        "outputs": {p.name: sha256_file(p) for p in sorted(outputs)},
        "replay": f"python scripts/replay.py {report_dir}",
    }
    path = report_dir / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2, default=str) + "\n")
    return path


def write_json(path: Path, data) -> Path:
    path.write_text(json.dumps(data, indent=2, default=str, sort_keys=False) + "\n")
    return path


def write_csv(path: Path, rows: List[dict], columns: List[str]) -> Path:
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in columns})
    return path
