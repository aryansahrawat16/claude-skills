---
name: month-end-close
description: Month-end close help for bank reconciliation and flux (variance) analysis. Use when the user wants to reconcile a bank statement CSV against their ledger or expense export, find unmatched/duplicate/missing transactions, explain an unreconciled difference, draft adjusting journal entries for bank fees or interest, or compare this month's spending by category to last month or the same month last year and explain the big changes.
---

# Month-end close

This skill covers two jobs, bank reconciliation and flux analysis. The Python scripts in
`scripts/` (next to this file) do all the matching and all the math. You run them, read what
they produce, explain it in plain English, and get a person to approve anything that would
change the books.

## Rules

1. Don't do arithmetic yourself. Every number you give the user has to come from a script
   output (`summary.json`, `exceptions.csv`, `flags.json` or `report.md`). If you need a
   number the scripts don't produce, say that instead of working it out.
2. Don't post journal entries. The scripts only propose them. Show them, say clearly that
   they're proposals, and ask the user to approve, change or reject each one. Don't edit the
   ledger file.
3. When you mention a transaction, cite its source row (`bank.csv:14`, `ledger.csv:7`) so
   anyone can find it in the original file.
4. Leave the inputs and outputs in a report folder alone, since `manifest.json` has their
   hashes. The one file you write there is `explanations.md`, for flux.
5. If a script exits with an error, show the user the error and fix the input or settings
   together. Don't fall back to doing the work by hand.

## Inputs

The ledger is the expense app export, with columns `ID,Title,Amount,Category,Date,Notes`.
Amount is money spent, so it's positive, and a negative Amount counts as a refund.

The bank statement is a CSV with a date, a description, and either a signed `Amount`
(negative means money out) or separate `Debit` and `Credit` columns. A `Balance` column is
optional, but it lets the script catch a missing statement line.

If the columns don't fit either format, read `reference/formats.md` and ask the user how to
map them. Don't guess which way the signs go.

## Bank reconciliation

1. Ask for (or confirm) the bank CSV, the ledger CSV, and the book opening balance, meaning
   cash per books at the start of the period. The period dates are optional, and so are the
   bank opening and ending balances unless the statement has no `Balance` column.
2. Run:
   ```bash
   python scripts/reconcile.py --bank BANK.csv --ledger LEDGER.csv \
     --set book_opening_balance=1234.56 [--config config.json] [--out reports]
   ```
   The other settings (`date_window_days`, `timing_window_days`, keyword lists, account
   names) are in `reference/formats.md`.
3. Open `report.md` and `summary.json` in the report folder the script prints, then tell
   the user:
   - whether it reconciled, and the unexplained difference from `summary.json`
   - the exceptions, grouped the way the report groups them (in the bank but not the
     ledger, in the ledger but not the bank, likely duplicates, amount mismatches, cutoff)
   - which items still need investigation (`explained = no`), and what to check for each
     one, based on its `reason`
   - any `warnings`. A broken running balance, for example, usually means a statement
     line is missing
   - any low-confidence matches that deserve a second look
4. Show the entries from `proposed_journal_entries.csv` as a table labeled "PROPOSED, not
   posted", and ask the user to approve, change or reject each one.
5. Give the report folder path, and mention that `python scripts/replay.py <folder>` re-runs
   it and checks the result comes out identical.

## Flux analysis

1. Confirm the ledger file or files, the month (`YYYY-MM`) and the thresholds. By default a
   category is flagged when its change is over 10% and also over $100 (`rule=both`).
2. Run:
   ```bash
   python scripts/flux.py --ledger LEDGER.csv --month 2026-11 \
     [--set pct_threshold=0.10 --set abs_threshold=100 --set rule=both] [--out reports]
   ```
3. Read `flags.json`. For each flag, write two to four plain sentences in `explanations.md`,
   under the `## F<n>` heading that's already there:
   - say what changed and by how much, copying `change` and `change_pct`
   - name the driver transactions from `drivers[].transactions`, with their amounts and
     row refs
   - if `other_merchants_change` is small, it's fine to say the rest is small changes
     elsewhere
   - stick to those transactions. A note on a transaction, like "birthday dinner", is part
     of the data and you can use it. A reason you'd have to guess isn't. If the titles and
     notes don't make the cause clear, say so and suggest what to ask the user.
4. Run `python scripts/check_explanations.py <report folder>`. It fails if you used a number
   that isn't in `flags.json`, cited the wrong row or skipped a flag. Fix the text and run it
   again until it passes.
5. Show the user the flux table from `report.md` along with your explanations.

## Doing both

Run reconciliation first. If it finds unrecorded items or duplicates in the ledger, tell the
user the flux numbers will change once those entries are approved and fixed, then run flux.
