import pytest

import flux
from common import InputError
from conftest import SKILL
from helpers import write_ledger


def ledger(tmp_path, rows):
    return write_ledger(tmp_path / "l.csv", rows)


def test_over_means_strictly_over(tmp_path):
    p = ledger(tmp_path, [("A", "1100.00", "Food", "2026-03-05"), ("A", "1000.00", "Food", "2026-02-05")])
    assert flux.run_files([p], {"month": "2026-03"})["flags"] == []
    p = ledger(tmp_path, [("A", "1100.01", "Food", "2026-03-05"), ("A", "1000.00", "Food", "2026-02-05")])
    assert len(flux.run_files([p], {"month": "2026-03"})["flags"]) == 1


def test_rule_both_vs_either(tmp_path):
    p = ledger(tmp_path, [("Rent", "3150.00", "Housing", "2026-03-01"), ("Rent", "3000.00", "Housing", "2026-02-01")])
    assert flux.run_files([p], {"month": "2026-03"})["flags"] == []
    assert len(flux.run_files([p], {"month": "2026-03", "rule": "either"})["flags"]) == 1


def test_missing_comparison_month_is_skipped(tmp_path):
    p = ledger(tmp_path, [("A", "500.00", "Food", "2026-03-05"), ("A", "100.00", "Food", "2026-02-05")])
    res = flux.run_files([p], {"month": "2026-03"})
    assert [f["comparison"] for f in res["flags"]] == ["prior_month"]
    assert "prior_year" in res["summary"]["notes"][0]


def test_drivers_and_other_merchants():
    res = flux.run_files([SKILL / "examples" / "ledger.csv"], {"month": "2026-11"})
    food = next(f for f in res["flags"] if f["category"] == "Food & Dining" and f["comparison"] == "prior_month")
    assert food["change"] == "185.73" and food["change_pct"] == "+67.6%"
    assert [d["merchant"] for d in food["drivers"]] == ["The Keg - dinner"]
    assert food["drivers"][0]["transactions"][0]["ref"] == "ledger.csv:32"
    assert food["other_merchants_change"] == "-0.77"


def test_new_category_pct(tmp_path):
    p = ledger(tmp_path, [("Flight", "412.00", "Travel", "2026-03-05"), ("x", "5.00", "Food", "2026-02-05")])
    (f,) = flux.run_files([p], {"month": "2026-03"})["flags"]
    assert f["change_pct"] == "new"


def test_bad_month():
    with pytest.raises(InputError):
        flux.Settings.from_dict({"month": "March"})
