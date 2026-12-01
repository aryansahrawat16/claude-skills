"""Check Claude's flux explanations against flags.json.

    python check_explanations.py <flux report folder>

Fails if an explanation is missing, still says TODO, uses a dollar amount or
percentage that isn't in that flag's data (i.e. Claude did its own math), or
cites a row that isn't one of that flag's driver transactions.
"""
from __future__ import annotations

import json
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import to_cents  # noqa: E402

MONEY = re.compile(r"-?\$\s?-?[\d,]*\d(?:\.\d+)?|(?<![\w.$])-?\d[\d,]*\.\d{2}(?![\d%])")
PCT = re.compile(r"(\d+(?:\.\d+)?)\s?%")
REF = re.compile(r"[\w.\-]+\.csv:\d+")


def split_sections(text: str) -> Dict[str, str]:
    sections, current = {}, None
    for line in text.splitlines():
        m = re.match(r"^##\s+(F\d+)\b", line)
        if m:
            current = m.group(1)
            sections[current] = ""
        elif line.startswith("## "):
            current = None
        elif current:
            sections[current] += line + "\n"
    return sections


def allowed_for(flag: dict, summary: dict):
    money = {flag["current"], flag["comparison_amount"], flag["change"], flag["other_merchants_change"],
             summary["abs_threshold"]}
    refs = set()
    for d in flag["drivers"]:
        money |= {d["current"], d["comparison"], d["change"]}
        for t in d["transactions"]:
            money.add(t["amount"])
            refs.add(t["ref"])
    # sign is wording ("down $40"), so compare absolute values
    cents = {abs(to_cents(v)) for v in money if v != ""}
    pcts = {Decimal(str(summary["pct_threshold"])) * 100}
    if flag["change_pct"] not in ("new", ""):
        pcts.add(abs(Decimal(flag["change_pct"].rstrip("%"))))
    return cents, pcts, refs


def check(report_dir) -> List[str]:
    report_dir = Path(report_dir)
    data = json.loads((report_dir / "flags.json").read_text())
    path = report_dir / "explanations.md"
    if not path.exists():
        return [f"{path} is missing"]
    sections = split_sections(path.read_text())
    problems = []
    for flag in data["flags"]:
        fid = flag["flag_id"]
        body = sections.get(fid, "").strip()
        if not body or "TODO" in body:
            problems.append(f"{fid}: no explanation written yet")
            continue
        cents, pcts, refs = allowed_for(flag, data["summary"])
        for raw in MONEY.findall(body):
            try:
                v = abs(to_cents(raw.replace(" ", "")))
            except ValueError:
                continue
            if v not in cents:
                problems.append(f"{fid}: amount {raw.strip()} isn't in flags.json for this flag (don't compute numbers)")
        for raw in PCT.findall(body):
            if Decimal(raw) not in pcts:
                problems.append(f"{fid}: {raw}% isn't in flags.json for this flag")
        cited = set(REF.findall(body))
        for r in sorted(cited - refs):
            problems.append(f"{fid}: cites {r}, which isn't one of this flag's driver transactions")
        if not cited:
            problems.append(f"{fid}: cite at least one source row, e.g. {sorted(refs)[0] if refs else 'ledger.csv:12'}")
    extra = sorted(set(sections) - {f["flag_id"] for f in data["flags"]})
    for fid in extra:
        problems.append(f"{fid}: explanation for a flag that doesn't exist")
    return problems


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__)
        return 2
    problems = check(argv[0])
    if problems:
        print("explanations check FAILED:")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("explanations check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
