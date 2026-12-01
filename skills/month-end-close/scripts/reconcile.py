"""Bank reconciliation for month-end close.

Matches a bank statement CSV against the expense ledger CSV, classifies whatever
doesn't match, works out the unexplained difference and proposes (never posts)
adjusting journal entries.

    python reconcile.py --bank bank.csv --ledger ledger.csv --config config.json

All matching and math happens here. Claude only reads the output.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field, fields
from datetime import date, timedelta
from pathlib import Path
from typing import List, Optional

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    InputError, copy_inputs, fmt, fmt_money, load_bank, load_ledger, month_bounds,
    new_report_dir, ref, similarity, to_cents, write_csv, write_json, write_manifest,
)

DEFAULT_ACCOUNTS = {
    "cash": "1000 Cash - Operating",
    "bank_fees": "6100 Bank Fees",
    "interest_income": "4100 Interest Income",
    "disputed": "1250 Disputed Charges Receivable",
    "expense_prefix": "Expense - ",
}


@dataclass
class Settings:
    # matching
    date_window_days: int = 3          # bank and ledger dates can be this far apart
    day_cost: float = 0.1              # how much one day of gap counts against a match
    near_match_tolerance: str = "1.00" # leftovers this close in amount get paired as a mismatch
    near_match_min_similarity: float = 0.5
    # classifying leftovers
    timing_window_days: int = 3        # ledger items this close to period end are outstanding
    duplicate_window_days: int = 2
    duplicate_min_similarity: float = 0.8
    fee_keywords: List[str] = field(default_factory=lambda: [
        "fee", "fees", "service charge", "nsf", "overdraft", "monthly plan", "account maintenance"])
    interest_keywords: List[str] = field(default_factory=lambda: ["interest"])
    refund_keywords: List[str] = field(default_factory=lambda: [
        "refund", "return", "reversal", "credit adj"])
    # period and balances (strings so cents stay exact)
    period_start: Optional[str] = None  # default: first of the month of the last bank row
    period_end: Optional[str] = None
    book_opening_balance: str = "0.00"
    bank_opening_balance: Optional[str] = None  # default: from Balance column, else same as book
    bank_ending_balance: Optional[str] = None   # default: last Balance, else opening + activity
    accounts: dict = field(default_factory=lambda: dict(DEFAULT_ACCOUNTS))

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> "Settings":
        data = dict(data or {})
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            # a typo in a setting should fail loudly, not silently use the default
            raise InputError(f"unknown settings: {unknown}")
        for k in ("book_opening_balance", "bank_opening_balance", "bank_ending_balance", "near_match_tolerance"):
            if data.get(k) is not None:
                data[k] = fmt(to_cents(data[k]))
        if "accounts" in data:
            data["accounts"] = {**DEFAULT_ACCOUNTS, **data["accounts"]}
        return cls(**data)


def _has_keyword(text: str, words: List[str]) -> bool:
    # word boundaries so "fee" doesn't fire on "COFFEE"
    return any(re.search(r"\b" + re.escape(w.lower()) + r"\b", text.lower()) for w in words)


def is_transposition(a: int, b: int) -> bool:
    """65.40 keyed as 56.40: same digits, and the difference divides by 9.
    Old accountant's trick for spotting typos."""
    da, db = str(abs(a)), str(abs(b))
    return a != b and len(da) == len(db) and sorted(da) == sorted(db) and (a - b) % 9 == 0


def _greedy(cand: pd.DataFrame, sort_cols: List[str], ascending: List[bool]):
    used_b, used_l, picked = set(), set(), []
    for r in cand.sort_values(sort_cols, ascending=ascending, kind="mergesort").itertuples(index=False):
        if r.bi in used_b or r.li in used_l:
            continue
        used_b.add(r.bi)
        used_l.add(r.li)
        picked.append(r)
    return picked


class _JEBook:
    def __init__(self, accounts: dict, period_end: date):
        self.accounts = accounts
        self.period_end = period_end
        self.entries = []

    def expense(self, category: str) -> str:
        return self.accounts["expense_prefix"] + (category or "Other")

    def add(self, debit: str, credit: str, cents: int, memo: str, source: str) -> str:
        je_id = f"JE-{len(self.entries) + 1:03d}"
        self.entries.append({
            "je_id": je_id, "date": self.period_end.isoformat(), "source": source, "memo": memo,
            "lines": [
                {"account": debit, "debit": fmt(abs(cents)), "credit": ""},
                {"account": credit, "debit": "", "credit": fmt(abs(cents))},
            ],
            "status": "PROPOSED - needs human approval, not posted",
        })
        return je_id


def reconcile(bank: pd.DataFrame, ledger: pd.DataFrame, s: Settings) -> dict:
    warnings: List[str] = []
    bank = bank.copy().reset_index(drop=True)
    ledger = ledger.copy().reset_index(drop=True)

    # ---- period ----
    last_bank = max(bank["date"])
    p_end = date.fromisoformat(s.period_end) if s.period_end else month_bounds(last_bank)[1]
    p_start = date.fromisoformat(s.period_start) if s.period_start else month_bounds(p_end)[0]
    outside = bank[(bank["date"] < p_start) | (bank["date"] > p_end)]
    if len(outside):
        warnings.append(f"{len(outside)} bank rows are outside {p_start}..{p_end} but are on the "
                        f"statement, so they still count: rows {', '.join(ref(r) for _, r in outside.iterrows())}")

    # ledger rows just outside the period can still match (that's how items crossing
    # month-end pair up), but only in-period rows count toward the book balance
    win = timedelta(days=s.date_window_days)
    ledger["in_period"] = (ledger["date"] >= p_start) & (ledger["date"] <= p_end) if len(ledger) else []
    near = (ledger["date"] >= p_start - win) & (ledger["date"] <= p_end + win) if len(ledger) else []
    ignored_ledger = int((~near).sum()) if len(ledger) else 0
    ledger = ledger[near].reset_index(drop=True) if len(ledger) else ledger

    bank["bi"] = range(len(bank))
    ledger["li"] = range(len(ledger))
    bank["ts"] = pd.to_datetime(bank["date"])
    ledger["ts"] = pd.to_datetime(ledger["date"]) if len(ledger) else pd.Series([], dtype="datetime64[ns]")

    # ---- pass 1: exact amount, date window, best description ----
    cand = bank[["bi", "ts", "description", "cents"]].merge(
        ledger[["li", "ts", "description", "cents"]], on="cents", suffixes=("_b", "_l"))
    if len(cand):
        cand["gap"] = (cand["ts_b"] - cand["ts_l"]).dt.days.abs()
        cand = cand[cand["gap"] <= s.date_window_days].copy()
    if len(cand):
        cand["sim"] = [similarity(a, b) for a, b in zip(cand["description_b"], cand["description_l"])]
        cand["cost"] = (1 - cand["sim"]) + s.day_cost * cand["gap"]
        n_b = cand.groupby("bi").size()
        n_l = cand.groupby("li").size()
    picked = _greedy(cand, ["cost", "bi", "li"], [True, True, True]) if len(cand) else []

    matches, matched_b, matched_l = [], set(), set()
    for r in picked:
        b, l = bank.loc[r.bi], ledger.loc[r.li]
        matched_b.add(r.bi)
        matched_l.add(r.li)
        if n_b[r.bi] == 1 and n_l[r.li] == 1:
            confidence = "high"
        elif r.sim >= 0.5:
            confidence = "medium"
        else:
            confidence = "low"
        note = ""
        if l["date"] < p_start:
            note = "ledger entry is from the prior period; it was outstanding last month and cleared now"
        matches.append({
            "bank_ref": ref(b), "ledger_ref": ref(l), "bank_date": b["date"].isoformat(),
            "ledger_date": l["date"].isoformat(), "amount": fmt(b["cents"]),
            "bank_description": b["description"], "ledger_title": l["description"],
            "category": l["category"], "day_gap": int(r.gap), "similarity": f"{r.sim:.2f}",
            "confidence": confidence, "note": note, "_bi": r.bi, "_li": r.li,
        })

    # ---- pass 2: leftovers that are almost the same amount ($0.01 typos etc.) ----
    tol = to_cents(s.near_match_tolerance)
    lb = bank[~bank["bi"].isin(matched_b)]
    ll = ledger[~ledger["li"].isin(matched_l)]
    near_pairs = []
    if len(lb) and len(ll):
        x = lb[["bi", "ts", "description", "cents"]].assign(_k=1).merge(
            ll[["li", "ts", "description", "cents"]].assign(_k=1), on="_k", suffixes=("_b", "_l"))
        x["diff"] = (x["cents_b"] - x["cents_l"]).abs()
        x["gap"] = (x["ts_b"] - x["ts_l"]).dt.days.abs()
        x["transposed"] = [is_transposition(a, b) for a, b in zip(x["cents_b"], x["cents_l"])]
        x = x[(x["diff"] > 0) & ((x["diff"] <= tol) | x["transposed"]) & (x["gap"] <= s.date_window_days)
              & ((x["cents_b"] > 0) == (x["cents_l"] > 0))].copy()
        if len(x):
            x["sim"] = [similarity(a, b) for a, b in zip(x["description_b"], x["description_l"])]
            x = x[x["sim"] >= s.near_match_min_similarity].copy()
            x["neg_sim"] = -x["sim"]
            near_pairs = _greedy(x, ["diff", "gap", "neg_sim", "bi", "li"], [True] * 5) if len(x) else []

    # ---- classify everything that's left ----
    jes = _JEBook(s.accounts, p_end)
    acct = s.accounts
    exceptions = []

    def effect(row, side):
        # how this row moves (bank balance - book balance)
        if side == "bank":
            return int(row["cents"])
        return -int(row["cents"]) if row["in_period"] else 0

    def add_exc(side, row, kind, detail, explained, reason, related="", je_id=""):
        exceptions.append({
            "side": side, "ref": ref(row), "source_file": row["source_file"],
            "source_row": int(row["source_row"]), "date": row["date"].isoformat(),
            "description": row["description"], "amount": fmt(row["cents"]), "kind": kind,
            "detail": detail, "explained": explained, "effect_cents": effect(row, side),
            "reason": reason, "related": related, "proposed_je": je_id,
        })

    for r in near_pairs:
        b, l = bank.loc[r.bi], ledger.loc[r.li]
        matched_b.add(r.bi)
        matched_l.add(r.li)
        bank_spend, book_spend = -int(b["cents"]), -int(l["cents"])
        delta = bank_spend - book_spend
        memo = (f"bank shows {fmt_money(bank_spend)}, ledger has {fmt_money(book_spend)}; "
                "only approve if the bank amount is the right one")
        je = (jes.add(jes.expense(l["category"]), acct["cash"], delta, memo, f"{ref(b)} / {ref(l)}") if delta > 0
              else jes.add(acct["cash"], jes.expense(l["category"]), delta, memo, f"{ref(b)} / {ref(l)}"))
        reason = f"same transaction but amounts differ by {fmt_money(abs(delta))}"
        if is_transposition(int(b["cents"]), int(l["cents"])):
            reason += " (looks like two digits were swapped)"
        add_exc("bank", b, "amount_mismatch", "amount differs", False, reason, ref(l), je)
        add_exc("ledger", l, "amount_mismatch", "amount differs", False, reason, ref(b), je)

    # cutoff: matched, but the ledger dated it after period end
    for m in matches:
        l = ledger.loc[m["_li"]]
        if l["date"] > p_end:
            b = bank.loc[m["_bi"]]
            spend = -int(b["cents"])
            memo = f"cleared the bank {b['date']} but the ledger dated it {l['date']}; record it in this period"
            je = (jes.add(jes.expense(l["category"]), acct["cash"], spend, memo, ref(l)) if spend > 0
                  else jes.add(acct["cash"], jes.expense(l["category"]), spend, memo, ref(l)))
            add_exc("ledger", l, "cutoff", "dated in the wrong period", True, memo, ref(b), je)
            # the bank row is matched, but its effect has to be counted somewhere
            exceptions[-1]["effect_cents"] = int(b["cents"])

    def find_original(side_df, row, matched):
        """For a leftover row, look for an earlier/matched copy on the same side."""
        same = side_df[(side_df["cents"] == row["cents"]) & (side_df["source_row"] != row["source_row"])]
        if "in_period" in same:
            same = same[same["in_period"]]
        best = None
        for _, o in same.iterrows():
            if abs((o["date"] - row["date"]).days) > s.duplicate_window_days:
                continue
            if similarity(o["description"], row["description"]) < s.duplicate_min_similarity:
                continue
            key = "bi" if "bi" in o else "li"
            if o[key] in matched or o["source_row"] < row["source_row"]:
                if best is None or o["source_row"] < best["source_row"]:
                    best = o
        return best

    for _, b in bank[~bank["bi"].isin(matched_b)].iterrows():
        desc, cents = b["description"], int(b["cents"])
        orig = find_original(bank, b, matched_b)
        if orig is not None:
            memo = "looks like the same charge twice; dispute with the merchant, or book it as an expense if it was a real second purchase"
            je = jes.add(acct["disputed"], acct["cash"], cents, memo, ref(b)) if cents < 0 else ""
            add_exc("bank", b, "duplicate", "likely duplicate charge", True,
                    f"same amount, date and merchant as {ref(orig)}", ref(orig), je)
        elif cents < 0 and _has_keyword(desc, s.fee_keywords):
            je = jes.add(acct["bank_fees"], acct["cash"], cents, f"bank fee: {desc}", ref(b))
            add_exc("bank", b, "bank_only", "bank fee", True, "bank fee not recorded in the ledger", "", je)
        elif cents > 0 and _has_keyword(desc, s.interest_keywords):
            je = jes.add(acct["cash"], acct["interest_income"], cents, f"interest: {desc}", ref(b))
            add_exc("bank", b, "bank_only", "interest", True, "interest not recorded in the ledger", "", je)
        elif cents > 0 and _has_keyword(desc, s.refund_keywords):
            # find the purchase it refunds so the credit goes to the right expense account
            pool = ledger[(ledger["cents"] < 0) & (ledger["date"] <= b["date"])].copy()
            orig_ref, category, reason = "", "Other", "refund not recorded in the ledger"
            if len(pool):
                pool["sim"] = [similarity(desc, d) for d in pool["description"]]
                pool = pool[pool["sim"] >= 0.4].sort_values(["sim", "date"], ascending=[False, False], kind="mergesort")
                if len(pool):
                    o = pool.iloc[0]
                    orig_ref, category = ref(o), o["category"]
                    kind_ = "partial refund" if -int(o["cents"]) > cents else "refund"
                    reason = f"{kind_} of {ref(o)} ({o['description']}, {fmt_money(-int(o['cents']))}) not recorded in the ledger"
            je = jes.add(acct["cash"], jes.expense(category), cents, f"refund: {desc}", ref(b))
            add_exc("bank", b, "bank_only", "refund", True, reason, orig_ref, je)
        else:
            add_exc("bank", b, "bank_only", "unrecorded", False,
                    "in the bank but not the ledger and not a fee/interest/refund; needs investigation")

    for _, l in ledger[~ledger["li"].isin(matched_l)].iterrows():
        if not l["in_period"]:
            continue  # outside the period and didn't match anything, not this month's problem
        orig = find_original(ledger, l, matched_l)
        if orig is not None:
            spend = -int(l["cents"])
            memo = f"reverse duplicate entry {ref(l)} (same as {ref(orig)})"
            je = (jes.add(acct["cash"], jes.expense(l["category"]), spend, memo, ref(l)) if spend > 0
                  else jes.add(jes.expense(l["category"]), acct["cash"], spend, memo, ref(l)))
            add_exc("ledger", l, "duplicate", "likely duplicate entry", True,
                    f"same amount, date and title as {ref(orig)}", ref(orig), je)
        elif l["date"] >= p_end - timedelta(days=s.timing_window_days):
            add_exc("ledger", l, "ledger_only", "timing", True,
                    f"recorded {l['date']}, within {s.timing_window_days} days of period end; should clear next month")
        else:
            add_exc("ledger", l, "ledger_only", "not in bank", False,
                    f"recorded {l['date']} but nothing in the bank within {s.date_window_days} days; "
                    "check if it was paid from another account or entered by mistake")

    exceptions.sort(key=lambda e: (0 if e["side"] == "bank" else 1, e["source_row"], e["kind"]))
    # renumber JEs in report order so the ids are easy to follow
    order = []
    for e in exceptions:
        if e["proposed_je"] and e["proposed_je"] not in order:
            order.append(e["proposed_je"])
    remap = {old: f"JE-{i + 1:03d}" for i, old in enumerate(order)}
    for e in exceptions:
        e["proposed_je"] = remap.get(e["proposed_je"], "")
    entries = sorted(
        [dict(j, je_id=remap[j["je_id"]]) for j in jes.entries if j["je_id"] in remap],
        key=lambda j: j["je_id"])

    # ---- balances ----
    book_open = to_cents(s.book_opening_balance)
    chron = bank if bank["date"].iloc[0] <= bank["date"].iloc[-1] else bank.iloc[::-1]
    derived_open = last_balance = None
    if chron["balance_cents"].notna().all():
        first = chron.iloc[0]
        derived_open = int(first["balance_cents"]) - int(first["cents"])
        running = derived_open
        for _, r in chron.iterrows():
            running += int(r["cents"])
            if running != int(r["balance_cents"]):
                warnings.append(f"running balance breaks at {ref(r)}: expected {fmt_money(running)}, "
                                f"statement says {fmt_money(int(r['balance_cents']))} (missing statement line?)")
                running = int(r["balance_cents"])
        last_balance = int(chron.iloc[-1]["balance_cents"])

    if s.bank_opening_balance is not None:
        bank_open = to_cents(s.bank_opening_balance)
    elif derived_open is not None:
        bank_open = derived_open
    else:
        bank_open = book_open
    bank_activity = int(bank["cents"].sum())
    if s.bank_ending_balance is not None:
        bank_end = to_cents(s.bank_ending_balance)
    elif last_balance is not None:
        bank_end = last_balance
    else:
        bank_end = bank_open + bank_activity
    book_activity = int(ledger.loc[ledger["in_period"], "cents"].sum()) if len(ledger) else 0
    book_end = book_open + book_activity

    difference = bank_end - book_end
    explained = sum(e["effect_cents"] for e in exceptions if e["explained"])
    unexplained = difference - explained
    traced = sum(e["effect_cents"] for e in exceptions if not e["explained"])
    timing = sum(e["effect_cents"] for e in exceptions if e["explained"] and e["detail"] == "timing")
    book_side = explained - timing
    cleared_prior = sum(int(bank.loc[m["_bi"], "cents"]) for m in matches if m["note"])

    summary = {
        "period": {"start": p_start.isoformat(), "end": p_end.isoformat()},
        "counts": {
            "bank_rows": len(bank), "ledger_rows_used": len(ledger),
            "ledger_rows_ignored_outside_period": ignored_ledger,
            "matched": len(matches), "low_confidence_matches": sum(m["confidence"] == "low" for m in matches),
            "exceptions": len(exceptions),
            "unexplained_items": sum(not e["explained"] for e in exceptions),
            "proposed_journal_entries": len(entries),
        },
        "balances": {
            "bank_opening": fmt(bank_open), "bank_activity": fmt(bank_activity), "bank_ending": fmt(bank_end),
            "book_opening": fmt(book_open), "book_activity": fmt(book_activity), "book_ending": fmt(book_end),
            "difference_bank_minus_book": fmt(difference),
            "outstanding_timing_items": fmt(-timing),
            "adjusted_bank": fmt(bank_end - timing),
            "book_adjustments": fmt(book_side),
            "adjusted_book": fmt(book_end + book_side),
            "explained_by_known_items": fmt(explained),
            "unexplained_difference": fmt(unexplained),
            "unexplained_traced_to_rows": fmt(traced),
            "unexplained_not_traced_to_any_row": fmt(unexplained - traced),
            "prior_period_items_cleared_this_month": fmt(cleared_prior),
        },
        # zero difference isn't enough if open items happen to cancel out
        "reconciled": unexplained == 0 and not any(not e["explained"] for e in exceptions),
        "warnings": warnings,
    }
    for m in matches:
        m.pop("_bi")
        m.pop("_li")
    matches.sort(key=lambda m: (m["bank_ref"].split(":")[0], int(m["bank_ref"].split(":")[1])))
    return {"summary": summary, "matches": matches, "exceptions": exceptions, "journal_entries": entries}


def run_files(bank_path, ledger_path, settings: Optional[dict] = None) -> dict:
    s = Settings.from_dict(settings)
    result = reconcile(load_bank(bank_path), load_ledger(ledger_path), s)
    result["settings"] = asdict(s)
    return result


MATCH_COLS = ["bank_ref", "ledger_ref", "bank_date", "ledger_date", "amount", "bank_description",
              "ledger_title", "category", "day_gap", "similarity", "confidence", "note"]
EXC_COLS = ["side", "ref", "date", "description", "amount", "kind", "detail", "explained",
            "reason", "related", "proposed_je"]
JE_COLS = ["je_id", "date", "account", "debit", "credit", "memo", "source", "status"]


def render_markdown(result: dict) -> str:
    s, b = result["summary"], result["summary"]["balances"]
    m = fmt_money
    c = lambda k: m(to_cents(b[k]))  # noqa: E731
    out = [f"# Bank reconciliation {s['period']['start']} to {s['period']['end']}", ""]
    if s["reconciled"]:
        status = "RECONCILED"
    elif to_cents(b["unexplained_difference"]) == 0:
        status = "NOT RECONCILED: difference is zero but some items still need investigation"
    else:
        status = f"NOT RECONCILED: unexplained difference {c('unexplained_difference')}"
    out += [f"**Status: {status}**", ""]
    out += ["| | |", "|---|---:|",
            f"| Balance per bank | {c('bank_ending')} |",
            f"| Less outstanding items (timing) | {c('outstanding_timing_items')} |",
            f"| **Adjusted bank balance** | **{c('adjusted_bank')}** |",
            f"| Balance per books | {c('book_ending')} |",
            f"| Adjustments from proposed entries | {c('book_adjustments')} |",
            f"| **Adjusted book balance** | **{c('adjusted_book')}** |",
            f"| **Unexplained difference** | **{c('unexplained_difference')}** |",
            f"| ...traced to specific rows | {c('unexplained_traced_to_rows')} |",
            f"| ...not traced to any row | {c('unexplained_not_traced_to_any_row')} |", ""]
    if s["warnings"]:
        out += ["## Warnings", ""] + [f"- {w}" for w in s["warnings"]] + [""]
    cnt = s["counts"]
    out += [f"Matched {cnt['matched']} pairs ({cnt['low_confidence_matches']} low confidence). "
            f"{cnt['exceptions']} exceptions, {cnt['unexplained_items']} still need investigation.", ""]
    groups = [
        ("In the bank, not the ledger", lambda e: e["side"] == "bank" and e["kind"] == "bank_only"),
        ("In the ledger, not the bank", lambda e: e["side"] == "ledger" and e["kind"] == "ledger_only"),
        ("Likely duplicates", lambda e: e["kind"] == "duplicate"),
        ("Amount mismatches", lambda e: e["kind"] == "amount_mismatch"),
        ("Cutoff (wrong period)", lambda e: e["kind"] == "cutoff"),
    ]
    for title, pred in groups:
        rows = [e for e in result["exceptions"] if pred(e)]
        if not rows:
            continue
        out += [f"## {title}", "", "| Source | Date | Description | Amount | Type | Explained | Reason | JE |",
                "|---|---|---|---:|---|---|---|---|"]
        for e in rows:
            out.append(f"| {e['ref']} | {e['date']} | {e['description']} | {m(to_cents(e['amount']))} | "
                       f"{e['detail']} | {'yes' if e['explained'] else 'NO'} | {e['reason']} | {e['proposed_je']} |")
        out.append("")
    low = [x for x in result["matches"] if x["confidence"] == "low"]
    if low:
        out += ["## Low-confidence matches (worth a look)", ""]
        out += [f"- {x['bank_ref']} <-> {x['ledger_ref']}: {x['bank_description']} / {x['ledger_title']} {m(to_cents(x['amount']))}" for x in low]
        out.append("")
    if result["journal_entries"]:
        out += ["## Proposed adjusting entries (NOT posted, need approval)", "",
                "| JE | Account | Debit | Credit | Memo |", "|---|---|---:|---:|---|"]
        for j in result["journal_entries"]:
            for i, line in enumerate(j["lines"]):
                out.append(f"| {j['je_id'] if i == 0 else ''} | {line['account']} | {line['debit']} | "
                           f"{line['credit']} | {j['memo'] if i == 0 else ''} |")
        out.append("")
    return "\n".join(out)


def write_outputs(result: dict, out_dir: Path) -> List[Path]:
    out_dir = Path(out_dir)
    je_rows = []
    for j in result["journal_entries"]:
        for line in j["lines"]:
            je_rows.append({**line, "je_id": j["je_id"], "date": j["date"], "memo": j["memo"],
                            "source": j["source"], "status": j["status"]})
    exc_rows = [dict(e, explained="yes" if e["explained"] else "no") for e in result["exceptions"]]
    return [
        write_json(out_dir / "summary.json", result["summary"]),
        write_csv(out_dir / "matches.csv", result["matches"], MATCH_COLS),
        write_csv(out_dir / "exceptions.csv", exc_rows, EXC_COLS),
        write_csv(out_dir / "proposed_journal_entries.csv", je_rows, JE_COLS),
        write_json(out_dir / "result.json", {k: result[k] for k in ("summary", "matches", "exceptions", "journal_entries")}),
        _write_text(out_dir / "report.md", render_markdown(result)),
    ]


def _write_text(path: Path, text: str) -> Path:
    path.write_text(text + "\n")
    return path


def parse_overrides(pairs: List[str]) -> dict:
    out = {}
    for p in pairs or []:
        k, _, v = p.partition("=")
        try:
            out[k] = json.loads(v)
        except json.JSONDecodeError:
            out[k] = v
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bank", required=True, help="bank statement CSV")
    ap.add_argument("--ledger", required=True, help="ledger CSV (expense app export)")
    ap.add_argument("--config", help="JSON file with settings")
    ap.add_argument("--set", action="append", metavar="KEY=VALUE", help="override one setting")
    ap.add_argument("--out", default="reports", help="where to create the report folder")
    args = ap.parse_args(argv)

    try:
        settings = json.loads(Path(args.config).read_text()) if args.config else {}
        settings.update(parse_overrides(args.set))
        result = run_files(args.bank, args.ledger, settings)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    report_dir = new_report_dir(args.out, "reconcile")
    inputs = copy_inputs(report_dir, {"bank": Path(args.bank), "ledger": Path(args.ledger)})
    outputs = write_outputs(result, report_dir)
    write_manifest(report_dir, "reconcile", result["settings"], inputs, outputs, sys.argv if argv is None else argv)

    b = result["summary"]["balances"]
    print(render_markdown(result))
    print(f"\nreport folder: {report_dir}")
    print(f"unexplained difference: {b['unexplained_difference']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
