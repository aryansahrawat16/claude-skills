---
name: month-end-close
description: Month-end close help for bank reconciliation and flux (variance) analysis. Use when the user wants to reconcile a bank statement CSV against their ledger or expense export, find unmatched/duplicate/missing transactions, explain an unreconciled difference, draft adjusting journal entries for bank fees or interest, or compare this month's spending by category to last month or the same month last year and explain the big changes.
---

# Month-end close

Two jobs: **bank reconciliation** and **flux analysis**. Python scripts in `scripts/`
(next to this file) do all the matching and all the math. Your job is to run them,
read their output, explain it in plain English and get a human to approve anything
that changes the books.

## Hard rules

1. **Never do arithmetic yourself.** Every number you tell the user must be copied from a
   script output (`summary.json`, `exceptions.csv`, `flags.json`, `report.md`). If you need a
   number the scripts don't produce, say so instead of working it out.
2. **Never post journal entries.** The scripts only *propose* entries. Show them, say they
   are proposals, and ask the user to approve or change each one. Don't edit the ledger file.
3. **Always cite the source row** (`bank.csv:14`, `ledger.csv:7`) when you talk about a
   transaction, so anyone can find it in the original file.
4. **Don't edit inputs or outputs** inside a report folder. They are hashed in
   `manifest.json`. The only file you write there is `explanations.md` for flux.
5. If a script exits with an error, show the error and fix the input or settings with the
   user. Don't fall back to doing the work by hand.

## Inputs

- **Ledger**: the expense app export, columns `ID,Title,Amount,Category,Date,Notes`.
  Amount is money spent (positive). A negative Amount is treated as a refund.
- **Bank statement**: CSV with a date, a description and either a signed `Amount`
  (negative = money out) or `Debit`/`Credit` columns. `Balance` is optional but helps.

If the columns don't fit, read `reference/formats.md` and ask the user how to map them.
Don't guess at sign conventions.

## Bank reconciliation

1. Ask for (or confirm) the bank CSV, the ledger CSV, and the **book opening balance**
   (cash per books at the start of the period). Optional: period dates, and the bank
   opening/ending balance if the statement has no `Balance` column.
2. Run:
   ```bash
   python scripts/reconcile.py --bank BANK.csv --ledger LEDGER.csv \
     --set book_opening_balance=1234.56 [--config config.json] [--out reports]
   ```
   Other settings (`date_window_days`, `timing_window_days`, keyword lists, account names)
   are described in `reference/formats.md`.
3. Open `report.md` and `summary.json` from the report folder it prints. Tell the user:
   - whether it reconciled, and the **unexplained difference** (from `summary.json`)
   - the exceptions, grouped as the report groups them: in the bank but not the ledger,
     in the ledger but not the bank, likely duplicates, amount mismatches, cutoff items
   - which items still need investigation (`explained = no`) and what to check for each,
     using the `reason` column
   - any `warnings` (for example a broken running balance means a missing statement line)
   - any low-confidence matches worth a second look
4. Show the proposed journal entries from `proposed_journal_entries.csv` as a table, labeled
   **PROPOSED, not posted**, and ask the user to approve, change or reject each one.
5. Give the report folder path and mention that `python scripts/replay.py <folder>` re-runs
   it and checks that the result is identical.

## Flux analysis

1. Confirm the ledger file(s), the month (`YYYY-MM`) and thresholds. Default: flag a
   category when the change is **over 10% and over $100** (`rule=both`).
2. Run:
   ```bash
   python scripts/flux.py --ledger LEDGER.csv --month 2026-11 \
     [--set pct_threshold=0.10 --set abs_threshold=100 --set rule=both] [--out reports]
   ```
3. Read `flags.json`. For each flag, write a short (2-4 sentence) plain-English explanation
   into `explanations.md` under that flag's existing `## F<n>` heading:
   - say what changed and by how much, copying `change` and `change_pct`
   - name the driver transactions from `drivers[].transactions`, with their amounts and row refs
   - if `other_merchants_change` is small, you can say the rest is small changes elsewhere
   - use **only** those transactions. Don't guess at reasons that aren't in the data (a note
     on the transaction counts, e.g. "birthday dinner"). If the cause isn't clear from the
     titles and notes, say so and suggest what to ask.
4. Run `python scripts/check_explanations.py <report folder>`. It fails if you used a number
   that isn't in `flags.json`, cited a wrong row or skipped a flag. Fix until it passes.
5. Show the user the flux table from `report.md` and your explanations.

## Doing both

Run reconciliation first. If it finds unrecorded items or duplicates in the ledger, tell the
user the flux numbers will move once those entries are approved and fixed, then run flux.
