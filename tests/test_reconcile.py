from pathlib import Path

import pytest

import reconcile
from common import InputError, sha256_file
from conftest import SKILL
from helpers import write_bank, write_ledger

EX = SKILL / "examples"


def example():
    return reconcile.run_files(EX / "bank_2026-11.csv", EX / "ledger.csv", {"book_opening_balance": "3000.00"})


def test_example_numbers():
    res = example()
    b = res["summary"]["balances"]
    assert b["bank_ending"] == "341.55"
    assert b["book_ending"] == "214.80"
    # esso never hit the bank (+61.20), spotify never entered (-11.99), loblaws typo (+0.09)
    assert b["unexplained_difference"] == "49.30"
    assert b["unexplained_not_traced_to_any_row"] == "0.00"
    assert res["summary"]["reconciled"] is False


def test_every_exception_points_at_a_source_row():
    for e in example()["exceptions"]:
        assert e["ref"] == f"{e['source_file']}:{e['source_row']}"
        assert e["source_file"] in ("bank_2026-11.csv", "ledger.csv")


def test_entries_are_only_proposed_and_balance():
    res = example()
    assert res["journal_entries"]
    for je in res["journal_entries"]:
        assert je["status"].startswith("PROPOSED")
        debits = sum(float(l["debit"] or 0) for l in je["lines"])
        credits = sum(float(l["credit"] or 0) for l in je["lines"])
        assert debits == credits > 0


def test_inputs_are_never_modified():
    before = (sha256_file(EX / "bank_2026-11.csv"), sha256_file(EX / "ledger.csv"))
    example()
    assert before == (sha256_file(EX / "bank_2026-11.csv"), sha256_file(EX / "ledger.csv"))


def test_runs_are_deterministic():
    assert example() == example()


def test_same_amount_same_day_uses_description(tmp_path):
    bank = write_bank(tmp_path / "b.csv", [
        ("2026-01-07", "UBER *TRIP HELP.UBER.COM", "-25.00"),
        ("2026-01-07", "STARBUCKS CARD RELOAD", "-25.00"),
    ])
    ledger = write_ledger(tmp_path / "l.csv", [
        ("Starbucks card reload", "25.00", "Food & Dining", "2026-01-07"),
        ("Uber to airport", "25.00", "Transportation", "2026-01-07"),
    ])
    pairs = {(m["bank_ref"], m["ledger_ref"]) for m in reconcile.run_files(bank, ledger)["matches"]}
    assert pairs == {("b.csv:2", "l.csv:3"), ("b.csv:3", "l.csv:2")}


def test_coffee_is_not_a_bank_fee(tmp_path):
    bank = write_bank(tmp_path / "b.csv", [("2026-01-07", "COFFEE CULTURE", "-4.50"), ("2026-01-31", "ACCOUNT FEE", "-4.95")])
    ledger = write_ledger(tmp_path / "l.csv", [])
    details = {e["description"]: e["detail"] for e in reconcile.run_files(bank, ledger)["exceptions"]}
    assert details == {"COFFEE CULTURE": "unrecorded", "ACCOUNT FEE": "bank fee"}


def test_transposition_detected():
    assert reconcile.is_transposition(-5640, -6540)
    assert not reconcile.is_transposition(-5640, -5650)


def test_partial_refund_links_to_purchase(tmp_path):
    bank = write_bank(tmp_path / "b.csv", [("2026-01-05", "AMZN MKTP CA", "-120.00"), ("2026-01-12", "AMZN MKTP CA REFUND", "30.00")])
    ledger = write_ledger(tmp_path / "l.csv", [("Amazon - desk lamp", "120.00", "Shopping", "2026-01-05")])
    res = reconcile.run_files(bank, ledger)
    (exc,) = res["exceptions"]
    assert exc["detail"] == "refund" and exc["related"] == "l.csv:2"
    assert "partial refund" in exc["reason"]
    assert res["journal_entries"][0]["lines"][1]["account"] == "Expense - Shopping"


def test_typo_in_settings_fails_loudly():
    with pytest.raises(InputError, match="unknown settings"):
        reconcile.Settings.from_dict({"date_windw_days": 5})


def test_balance_break_warns(tmp_path):
    bank = write_bank(tmp_path / "b.csv", [("2026-01-05", "A", "-10.00", "90.00"), ("2026-01-06", "B", "-10.00", "70.00")],
                      header=("Date", "Description", "Amount", "Balance"))
    ledger = write_ledger(tmp_path / "l.csv", [("A", "10.00", "Other", "2026-01-05"), ("B", "10.00", "Other", "2026-01-06")])
    res = reconcile.run_files(bank, ledger, {"book_opening_balance": "100.00"})
    assert any("running balance breaks at b.csv:3" in w for w in res["summary"]["warnings"])
    assert res["summary"]["balances"]["unexplained_not_traced_to_any_row"] == "-10.00"
