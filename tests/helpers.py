import csv
from pathlib import Path


def write_bank(path: Path, rows, header=("Date", "Description", "Amount")):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


def write_ledger(path: Path, rows):
    """rows: (title, amount, category, date[, notes])"""
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ID", "Title", "Amount", "Category", "Date", "Notes"])
        for i, r in enumerate(rows, 1):
            r = list(r) + [""] * (5 - len(r))
            w.writerow([i, *r])
    return path
