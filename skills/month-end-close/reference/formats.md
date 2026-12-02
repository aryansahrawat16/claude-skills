# File formats, settings and outputs

## Ledger CSV (expense app export)

```
ID,Title,Amount,Category,Date,Notes
19,Rent - November,1500.00,Housing,2026-11-01,e-transfer to landlord
```

- `Amount` is money spent, positive. Negative means a refund (money back).
- The app prefixes text that starts with `= + - @` with `'` so Excel won't run it as a
  formula. The loader strips that back off.
- Dates: one format per file, ISO preferred. Also reads `MM/DD/YYYY`, `DD/MM/YYYY`, `YYYY/MM/DD`.
- Internally each row gets a cash effect: spend of 12.50 becomes -12.50, so it lines up
  with the bank's sign.

## Bank statement CSV

Any of these headers work (case-insensitive):

| Field | Accepted headers |
|---|---|
| date | Date, Transaction Date, Posted Date, Posting Date, Trans Date |
| description | Description, Details, Memo, Payee, Merchant, Name, Transaction |
| amount | Amount, Transaction Amount (signed, negative = money out) |
| or debit/credit | Debit / Withdrawal / Money Out and Credit / Deposit / Money In |
| balance (optional) | Balance, Running Balance |

Amounts like `$1,234.50`, `(12.00)` and `-12` are all fine.

## Row references

Every row is referred to as `file.csv:N`, where N is the line in the file with the header as
line 1. That's the same row number you see when you open the file in Excel.

## Reconciliation settings

| Setting | Default | What it does |
|---|---|---|
| `date_window_days` | 3 | bank and ledger dates can be this many days apart and still match |
| `day_cost` | 0.1 | how much a day of gap counts against a match vs. description similarity |
| `near_match_tolerance` | 1.00 | leftover pairs this close in amount are reported as an amount mismatch |
| `near_match_min_similarity` | 0.5 | ...if their descriptions are at least this similar |
| `timing_window_days` | 3 | ledger-only items this close to period end are outstanding (timing) |
| `duplicate_window_days` | 2 | duplicates must be this close in date |
| `duplicate_min_similarity` | 0.8 | ...and this similar in description |
| `fee_keywords` / `interest_keywords` / `refund_keywords` | see script | classify bank-only rows |
| `period_start` / `period_end` | month of the last bank row | the period being closed |
| `book_opening_balance` | 0.00 | cash per books at the start of the period |
| `bank_opening_balance` | from Balance column, else = book | |
| `bank_ending_balance` | last Balance, else opening + activity | |
| `accounts` | see script | account names used in proposed entries |

## How matching works

Matching runs in three passes.

1. The exact pass looks at bank/ledger pairs with the same amount in cents and dates within
   `date_window_days`. Each pair gets a cost of `(1 - description similarity) + day_cost * days apart`,
   and the cheapest pairs are taken first, using each row once. When several charges have the
   same amount on the same day, the description decides, and row order breaks any tie after
   that, so two runs always give the same answer.
2. The near pass pairs up leftovers with similar descriptions whose amounts are within
   `near_match_tolerance`, or whose digits are swapped (65.40 vs 56.40, which can be well over
   the tolerance). These come out as `amount_mismatch`.
3. Whatever is left gets a label. On the bank side that's a duplicate charge, bank fee,
   interest, refund (linked to the purchase it refunds) or unrecorded, which needs
   investigation. On the ledger side it's a duplicate entry, timing (close to period end) or
   not in bank, which also needs investigation. A matched pair where the ledger dated the
   entry after period end is a cutoff item.

Ledger rows just outside the period can still match, which is how items crossing month-end
pair up. Only in-period ledger rows count toward the book balance.

## Unexplained difference

```
difference  = bank ending balance - book ending balance
explained   = items with a known cause (timing, fees, interest, refunds, duplicates, cutoff)
unexplained = difference - explained
```

Unexplained is split into the part traced to specific rows (amount mismatches, unrecorded or
missing items) and the part not traced to any row. The untraced part usually means the opening
balances are wrong or the statement is missing a line (see warnings).

## Reconciliation outputs

| File | What's in it |
|---|---|
| `report.md` | the reconciliation in the classic two-sided format, plus exception tables |
| `summary.json` | balances, counts, unexplained difference, warnings |
| `matches.csv` | every matched pair with day gap, similarity and confidence |
| `exceptions.csv` | every exception with row ref, kind, explained yes/no, reason, proposed JE |
| `proposed_journal_entries.csv` | debit/credit lines, status PROPOSED |
| `result.json` | all of the above in one file |
| `manifest.json` | input hashes, settings, timestamp, versions, output hashes |
| `inputs/` | copies of the input files |

## Flux settings

| Setting | Default | |
|---|---|---|
| `month` | required | `YYYY-MM` |
| `pct_threshold` | 0.10 | |
| `abs_threshold` | 100.00 | |
| `rule` | both | `both` = over % AND over $, `either` = over % OR over $ |
| `driver_coverage` | 0.8 | list merchants until they cover this share of the change |
| `max_drivers` | 5 | |
| `comparisons` | prior_month, prior_year | |

A comparison month with no ledger rows at all is skipped, otherwise every category would
look new.

## Flux outputs

| File | What's in it |
|---|---|
| `report.md` | category tables and flags with drivers |
| `flux_table.csv` | every category for every comparison |
| `flags.json` | flagged categories with drivers, transactions and row refs |
| `explanations_template.md` | headings for each flag |
| `explanations.md` | where Claude writes the explanations (not hashed) |
| `manifest.json`, `inputs/` | same as reconciliation |
