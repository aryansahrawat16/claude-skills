"""Flux analysis for month-end close.

Compares spend by category for one month against last month and against the
same month last year, flags the big moves and lists the transactions behind them.

    python flux.py --ledger ledger.csv --month 2026-11 --set pct_threshold=0.10 --set abs_threshold=100

Writes flags.json for Claude to explain. Claude doesn't recompute anything,
it only uses the numbers and transactions in flags.json.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field, fields
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import List, Optional

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    InputError, copy_inputs, fmt, fmt_money, load_ledger, merchant_key, new_report_dir,
    ref, to_cents, write_csv, write_json, write_manifest,
)
from reconcile import parse_overrides  # noqa: E402

COMPARISONS = ("prior_month", "prior_year")


@dataclass
class Settings:
    month: str = ""                 # YYYY-MM being closed
    pct_threshold: float = 0.10     # flag if the change is over 10%...
    abs_threshold: str = "100.00"   # ...and over $100
    rule: str = "both"              # "both" or "either"
    driver_coverage: float = 0.8    # list merchants until they explain 80% of the change
    max_drivers: int = 5
    comparisons: List[str] = field(default_factory=lambda: list(COMPARISONS))

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> "Settings":
        data = dict(data or {})
        unknown = sorted(set(data) - {f.name for f in fields(cls)})
        if unknown:
            raise InputError(f"unknown settings: {unknown}")
        if "abs_threshold" in data:
            data["abs_threshold"] = fmt(to_cents(data["abs_threshold"]))
        s = cls(**data)
        # strict on purpose: pandas will happily read "March" as some March
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(s.month)):
            raise InputError(f"month must look like 2026-11, got {s.month!r}")
        if s.rule not in ("both", "either"):
            raise InputError("rule must be 'both' or 'either'")
        bad = [c for c in s.comparisons if c not in COMPARISONS]
        if bad:
            raise InputError(f"unknown comparisons {bad}, use {list(COMPARISONS)}")
        return s


def pct_text(change: int, base: int) -> str:
    if base == 0:
        return "new" if change else "0.0%"
    p = (Decimal(change) * 100 / Decimal(abs(base))).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{p:+}%"


def is_flagged(change: int, base: int, s: Settings) -> bool:
    over_abs = abs(change) > to_cents(s.abs_threshold)
    # no base means any spend is infinitely more than last time
    over_pct = base == 0 and change != 0 or (base != 0 and Decimal(abs(change)) > Decimal(str(s.pct_threshold)) * abs(base))
    return (over_abs and over_pct) if s.rule == "both" else (over_abs or over_pct)


def _txn(row, period_label) -> dict:
    return {"period": period_label, "ref": ref(row), "date": row["date"].isoformat(),
            "title": row["description"], "amount": fmt(int(row["spend_cents"])), "notes": row["notes"]}


def _drivers(cur: pd.DataFrame, base: pd.DataFrame, change: int, s: Settings, labels):
    cur = cur.assign(merchant=[merchant_key(t) for t in cur["description"]])
    base = base.assign(merchant=[merchant_key(t) for t in base["description"]])
    by_m = pd.DataFrame({
        "current": cur.groupby("merchant")["spend_cents"].sum(),
        "comparison": base.groupby("merchant")["spend_cents"].sum(),
    }).fillna(0).astype(int)
    by_m["change"] = by_m["current"] - by_m["comparison"]
    by_m["abs"] = by_m["change"].abs()
    by_m = by_m.reset_index().rename(columns={"index": "merchant"})
    same_dir = by_m[(by_m["change"] > 0) if change > 0 else (by_m["change"] < 0)]
    same_dir = same_dir.sort_values(["abs", "merchant"], ascending=[False, True], kind="mergesort")

    drivers, covered = [], 0
    for r in same_dir.itertuples(index=False):
        if len(drivers) >= s.max_drivers or abs(covered) >= Decimal(str(s.driver_coverage)) * abs(change):
            break
        covered += int(r.change)
        rows = pd.concat([cur[cur["merchant"] == r.merchant].assign(_p=labels[0]),
                          base[base["merchant"] == r.merchant].assign(_p=labels[1])])
        rows = rows.sort_values(["date", "source_file", "source_row"], kind="mergesort")
        # show the name people actually typed, not the normalized key
        name = rows["description"].mode().sort_values().iloc[0]
        drivers.append({
            "merchant": name, "current": fmt(int(r.current)), "comparison": fmt(int(r.comparison)),
            "change": fmt(int(r.change)),
            "transactions": [_txn(t, t["_p"]) for _, t in rows.iterrows()],
        })
    return drivers, change - covered


def flux(ledger: pd.DataFrame, s: Settings) -> dict:
    ledger = ledger.copy()
    ledger["period"] = [d.strftime("%Y-%m") for d in ledger["date"]] if len(ledger) else []
    month = pd.Period(s.month, freq="M")
    periods = {"current": str(month), "prior_month": str(month - 1), "prior_year": str(month - 12)}
    cur = ledger[ledger["period"] == periods["current"]]
    if cur.empty:
        raise InputError(f"no ledger rows in {periods['current']}")

    table, flags, notes = [], [], []
    for comp in s.comparisons:
        base = ledger[ledger["period"] == periods[comp]]
        if base.empty:
            notes.append(f"{comp}: no ledger rows in {periods[comp]}, comparison skipped "
                         "(otherwise every category would look new)")
            continue
        cats = sorted(set(cur["category"]) | set(base["category"]))
        for cat in cats:
            c_rows, b_rows = cur[cur["category"] == cat], base[base["category"] == cat]
            c_amt, b_amt = int(c_rows["spend_cents"].sum()), int(b_rows["spend_cents"].sum())
            change = c_amt - b_amt
            flagged = is_flagged(change, b_amt, s)
            row = {"comparison": comp, "category": cat, "current_period": periods["current"],
                   "comparison_period": periods[comp], "current": fmt(c_amt), "comparison_amount": fmt(b_amt),
                   "change": fmt(change), "change_pct": pct_text(change, b_amt), "flagged": "yes" if flagged else "no"}
            table.append(row)
            if not flagged:
                continue
            drivers, other = _drivers(c_rows, b_rows, change, s, (periods["current"], periods[comp]))
            flags.append({
                "flag_id": f"F{len(flags) + 1}", "category": cat, "comparison": comp,
                "current_period": periods["current"], "comparison_period": periods[comp],
                "current": fmt(c_amt), "comparison_amount": fmt(b_amt), "change": fmt(change),
                "change_pct": pct_text(change, b_amt), "direction": "up" if change > 0 else "down",
                "drivers": drivers, "other_merchants_change": fmt(other),
                "transaction_count": {"current": len(c_rows), "comparison": len(b_rows)},
            })
    return {
        "summary": {"month": periods["current"], "periods": periods, "rule": s.rule,
                    "pct_threshold": s.pct_threshold, "abs_threshold": s.abs_threshold,
                    "flag_count": len(flags), "notes": notes},
        "table": table, "flags": flags,
    }


def run_files(ledger_paths: List[str], settings: Optional[dict] = None) -> dict:
    s = Settings.from_dict(settings)
    frames = [load_ledger(p) for p in ledger_paths]
    result = flux(pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0], s)
    result["settings"] = asdict(s)
    return result


TABLE_COLS = ["comparison", "category", "current_period", "comparison_period", "current",
              "comparison_amount", "change", "change_pct", "flagged"]
LABEL = {"prior_month": "vs last month", "prior_year": "vs same month last year"}


def render_markdown(result: dict) -> str:
    s = result["summary"]
    m = lambda v: fmt_money(to_cents(v))  # noqa: E731
    rule = "and" if s["rule"] == "both" else "or"
    out = [f"# Flux analysis {s['month']}", "",
           f"Flag rule: change over {s['pct_threshold'] * 100:g}% {rule} over {m(s['abs_threshold'])}.", ""]
    out += [f"- {n}" for n in s["notes"]] + ([""] if s["notes"] else [])
    for comp in COMPARISONS:
        rows = [r for r in result["table"] if r["comparison"] == comp]
        if not rows:
            continue
        out += [f"## {s['month']} {LABEL[comp]} ({rows[0]['comparison_period']})", "",
                "| Category | This month | Compared to | Change | % | Flag |", "|---|---:|---:|---:|---:|---|"]
        for r in rows:
            out.append(f"| {r['category']} | {m(r['current'])} | {m(r['comparison_amount'])} | "
                       f"{m(r['change'])} | {r['change_pct']} | {'FLAG' if r['flagged'] == 'yes' else ''} |")
        out.append("")
    for f in result["flags"]:
        out += [f"## {f['flag_id']}: {f['category']} {LABEL[f['comparison']]}", "",
                f"{m(f['comparison_amount'])} in {f['comparison_period']} -> {m(f['current'])} in "
                f"{f['current_period']} ({m(f['change'])}, {f['change_pct']})", "", "Drivers:"]
        for d in f["drivers"]:
            out.append(f"- {d['merchant']}: {m(d['comparison'])} -> {m(d['current'])} ({m(d['change'])})")
            for t in d["transactions"]:
                out.append(f"  - {t['ref']} {t['date']} {t['title']} {m(t['amount'])}")
        out += [f"- All other merchants: {m(f['other_merchants_change'])}", ""]
    return "\n".join(out)


def render_template(result: dict) -> str:
    out = ["# Flux explanations", "",
           "One short paragraph per flag. Use only the numbers and rows listed in flags.json,",
           "cite rows like ledger.csv:14, then run check_explanations.py.", ""]
    for f in result["flags"]:
        out += [f"## {f['flag_id']}: {f['category']} {LABEL[f['comparison']]}", "", "TODO", ""]
    return "\n".join(out)


def write_outputs(result: dict, out_dir: Path) -> List[Path]:
    out_dir = Path(out_dir)
    return [
        write_csv(out_dir / "flux_table.csv", result["table"], TABLE_COLS),
        write_json(out_dir / "flags.json", {"summary": result["summary"], "flags": result["flags"]}),
        _write(out_dir / "report.md", render_markdown(result)),
        _write(out_dir / "explanations_template.md", render_template(result)),
    ]


def _write(path: Path, text: str) -> Path:
    path.write_text(text + "\n")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ledger", required=True, action="append", help="ledger CSV, can repeat")
    ap.add_argument("--month", help="month to analyze, e.g. 2026-11")
    ap.add_argument("--config", help="JSON file with settings")
    ap.add_argument("--set", action="append", metavar="KEY=VALUE", help="override one setting")
    ap.add_argument("--out", default="reports", help="where to create the report folder")
    args = ap.parse_args(argv)
    try:
        settings = json.loads(Path(args.config).read_text()) if args.config else {}
        settings.update(parse_overrides(args.set))
        if args.month:
            settings["month"] = args.month
        result = run_files(args.ledger, settings)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    report_dir = new_report_dir(args.out, "flux")
    inputs = copy_inputs(report_dir, {f"ledger_{i + 1}": Path(p) for i, p in enumerate(args.ledger)})
    outputs = write_outputs(result, report_dir)
    write_manifest(report_dir, "flux", result["settings"], inputs, outputs, sys.argv if argv is None else argv)
    (report_dir / "explanations.md").write_text((report_dir / "explanations_template.md").read_text())
    print(render_markdown(result))
    print(f"\nreport folder: {report_dir}")
    print(f"{result['summary']['flag_count']} flags. Fill in {report_dir / 'explanations.md'} "
          f"then run check_explanations.py {report_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
