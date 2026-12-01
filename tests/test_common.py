import pytest

from common import InputError, fmt, fmt_money, load_bank, load_ledger, merchant_key, similarity, to_cents
from helpers import write_bank, write_ledger


@pytest.mark.parametrize("raw,cents", [
    ("12.50", 1250), ("$1,234.56", 123456), ("(12.00)", -1200), ("-3.1", -310),
    ("0.1", 10), ("'-45.00", -4500), ("", None), ("1.005", 101),
])
def test_to_cents(raw, cents):
    assert to_cents(raw) == cents


def test_no_float_drift():
    # 0.1 + 0.2 != 0.3 in floats, but it does in cents
    assert to_cents("0.1") + to_cents("0.2") == to_cents("0.3")


def test_formatting():
    assert fmt(-1250) == "-12.50"
    assert fmt(5) == "0.05"
    assert fmt_money(123456) == "$1,234.56"
    assert fmt_money(-99) == "-$0.99"


def test_similarity_handles_bank_noise():
    assert similarity("SQ *BLUE BOTTLE 0423", "Blue Bottle Coffee") > 0.6
    assert similarity("NETFLIX.COM", "Starbucks") < 0.3
    assert similarity("", "anything") == 0.0


def test_merchant_key_groups_monthly_titles():
    assert merchant_key("Rent - November") == merchant_key("Rent - October") == "rent"
    assert merchant_key("Amazon - desk lamp") == merchant_key("Amazon - headphones")


def test_ledger_loader_reads_expense_app_export(tmp_path):
    p = write_ledger(tmp_path / "l.csv", [
        ("'=SUM(A1)", "12.50", "Other", "2026-01-05", "'+note"),
        ("Refund", "-5.00", "Shopping", "2026-01-06"),
    ])
    df = load_ledger(p)
    assert list(df["description"]) == ["=SUM(A1)", "Refund"]
    assert list(df["notes"]) == ["+note", ""]
    assert list(df["cents"]) == [-1250, 500]  # cash effect: spend goes negative
    assert list(df["source_row"]) == [2, 3]


def test_bad_amount_names_the_row(tmp_path):
    p = write_ledger(tmp_path / "l.csv", [("ok", "1.00", "Other", "2026-01-05"), ("bad", "abc", "Other", "2026-01-06")])
    with pytest.raises(InputError, match="row 3"):
        load_ledger(p)


def test_bank_debit_credit_columns(tmp_path):
    p = write_bank(tmp_path / "b.csv", [("01/02/2026", "RENT", "$1,500.00", ""), ("01/31/2026", "INTEREST", "", "0.88")],
                   header=("Posted Date", "Details", "Withdrawals", "Deposits"))
    df = load_bank(p)
    assert list(df["cents"]) == [-150000, 88]
    assert str(df["date"].iloc[0]) == "2026-01-02"


def test_bank_missing_columns(tmp_path):
    p = write_bank(tmp_path / "b.csv", [("x", "y")], header=("Foo", "Bar"))
    with pytest.raises(InputError, match="need Date"):
        load_bank(p)
