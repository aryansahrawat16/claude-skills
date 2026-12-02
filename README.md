# claude-skills

Claude Skills I've built. Each one lives in `skills/<name>/` with a `SKILL.md` that tells
Claude when to use it and what to do, plus whatever scripts it needs.

| Skill | What it does |
|---|---|
| [month-end-close](skills/month-end-close/SKILL.md) | Bank reconciliation and flux analysis for a month-end close |

## month-end-close

This skill does two parts of a month-end close.

Bank reconciliation matches a bank statement CSV against the ledger (the CSV my
[expense app](https://github.com/aryansahrawat16/expense-management-platform) exports). It
finds what doesn't match, works out the unexplained difference, and drafts adjusting journal
entries that a person has to approve.

Flux analysis compares this month's spending by category to last month and to the same month
last year. It flags the big changes and lists the transactions behind each one, and Claude
writes a short explanation for each flag using only those transactions.

The Python scripts do all the matching and all the math. Claude never does arithmetic: it
runs the scripts, reads what they produce, explains it and asks for approval. If one of its
explanations contains a number the scripts didn't produce, a checker script rejects it.

### What it handles

- matching on exact amount (in integer cents) and a date window, with description similarity
  deciding between candidates. Same-amount, same-day collisions get paired by description
- duplicates on either side, told apart from real repeat purchases
- $0.01 differences and transposed digits (65.40 vs 56.40), reported as amount mismatches
- partial refunds, linked back to the original purchase so the credit hits the right account
- timing differences at month-end, prior-period items clearing this month, and cutoff errors
  (charged Jan 31, entered as Feb 1)
- bank fees and interest, with a proposed journal entry for each. Nothing is ever posted
- a missing statement line, caught by checking the running balance

### Layout

```
skills/month-end-close/
  SKILL.md                  instructions Claude follows
  reference/formats.md      column formats, settings, how matching works
  scripts/
    reconcile.py            bank reconciliation
    flux.py                 flux analysis
    check_explanations.py   checks Claude's flux write-ups against the data
    replay.py               re-runs a saved report and compares hashes
    common.py               CSV loading, cents math, similarity, audit folder
  examples/                 sample bank statement, ledger and config
evals/
  reconciliation/cases/     25 labeled cases
  flux/cases/               10 labeled cases
  run_evals.py              scores everything, writes evals/results.json
tests/                      pytest
```

## Install in Claude Code

Skills are folders Claude Code picks up from `~/.claude/skills/` (all your projects) or
`.claude/skills/` inside a project.

```bash
git clone https://github.com/aryansahrawat16/claude-skills.git
```

```bash
pip install -r claude-skills/requirements.txt
```

```bash
mkdir -p ~/.claude/skills && ln -s "$PWD/claude-skills/skills/month-end-close" ~/.claude/skills/month-end-close
```

A symlink means a `git pull` updates the skill. Copy the folder instead if you want it frozen.
Then start Claude Code and ask something like *"reconcile bank_nov.csv against my expense
export, opening balance is 3000"* or *"run a flux analysis for November"*. Claude picks the
skill from its description, or you can type `/month-end-close`.

You can also run the scripts yourself:

```bash
cd skills/month-end-close
python scripts/reconcile.py --bank examples/bank_2026-11.csv --ledger examples/ledger.csv --config examples/config.json
python scripts/flux.py --ledger examples/ledger.csv --month 2026-11
```

## Sample output

### Reconciliation (from `examples/`)

```
# Bank reconciliation 2026-11-01 to 2026-11-30

Status: NOT RECONCILED: unexplained difference $49.30

| Balance per bank                    |  $341.55 |
| Less outstanding items (timing)     |  -$34.99 |
| Adjusted bank balance               |  $306.56 |
| Balance per books                   |  $214.80 |
| Adjustments from proposed entries   |   $42.46 |
| Adjusted book balance               |  $257.26 |
| Unexplained difference              |   $49.30 |
|   ...traced to specific rows        |   $49.30 |
|   ...not traced to any row          |    $0.00 |

Matched 11 pairs (0 low confidence). 9 exceptions, 4 still need investigation.
```

| Source | Description | Amount | Type | Explained | Reason |
|---|---|---:|---|---|---|
| bank_2026-11.csv:12 | AMZN MKTP CA REFUND | $30.00 | refund | yes | partial refund of ledger.csv:27 (Amazon - desk lamp, $120.00) |
| bank_2026-11.csv:15 | SPOTIFY P1A2B3 | -$11.99 | unrecorded | NO | in the bank but not the ledger; needs investigation |
| bank_2026-11.csv:16 | MONTHLY ACCOUNT FEE | -$4.95 | bank fee | yes | bank fee not recorded in the ledger |
| bank_2026-11.csv:17 | INTEREST PAID | $0.42 | interest | yes | interest not recorded in the ledger |
| ledger.csv:23 | Esso gas | -$61.20 | not in bank | NO | nothing in the bank within 3 days |
| ledger.csv:34 | Best Buy - HDMI cable | -$34.99 | timing | yes | within 3 days of period end |
| ledger.csv:30 | Netflix | -$16.99 | duplicate | yes | same amount, date and title as ledger.csv:29 |
| bank_2026-11.csv:11 / ledger.csv:31 | Loblaws | -$96.34 / -$96.43 | amount mismatch | NO | differ by $0.09 (looks like two digits were swapped) |

Proposed entries (not posted, waiting for approval):

| JE | Account | Debit | Credit | Memo |
|---|---|---:|---:|---|
| JE-001 | 1000 Cash - Operating | 0.09 | | bank shows $96.34, ledger has $96.43 |
| | Expense - Food & Dining | | 0.09 | |
| JE-002 | 1000 Cash - Operating | 30.00 | | refund: AMZN MKTP CA REFUND |
| | Expense - Shopping | | 30.00 | |
| JE-003 | 6100 Bank Fees | 4.95 | | bank fee |
| | 1000 Cash - Operating | | 4.95 | |
| JE-004 | 1000 Cash - Operating | 0.42 | | interest |
| | 4100 Interest Income | | 0.42 | |
| JE-005 | 1000 Cash - Operating | 16.99 | | reverse duplicate entry ledger.csv:30 |
| | Expense - Entertainment | | 16.99 | |

The $49.30 is the Esso gas ($61.20, entered in the ledger but never charged to this
account) minus Spotify ($11.99, charged but never entered) plus the $0.09 Loblaws typo. Each
one has a row reference, so whoever does the close knows which lines to go look at.

### Flux (November 2026)

```
## F1: Food & Dining vs last month
$274.55 in 2026-10 -> $460.28 in 2026-11 ($185.73, +67.6%)
Drivers:
- The Keg - dinner: $0.00 -> $186.50 ($186.50)
  - ledger.csv:32 2026-11-21 The Keg - dinner $186.50
- All other merchants: -$0.77
```

What Claude writes in `explanations.md` for that flag (this passes `check_explanations.py`):

> Up $185.73 (+67.6%), almost all from a birthday dinner at The Keg for $186.50
> (ledger.csv:32). Everything else netted to -$0.77.

If Claude had written "about $186" or "roughly 68%", the check would fail. Same if it cited
a row that isn't one of that flag's transactions.

## Audit trail

Every run creates `reports/<tool>-<UTC timestamp>/`:

- `inputs/`: copies of the input files
- `manifest.json`: SHA-256 of each input, every setting (defaults included), timestamp,
  Python and pandas versions, the command, and SHA-256 of each output
- the outputs: `report.md`, `summary.json`, `exceptions.csv`, `matches.csv`,
  `proposed_journal_entries.csv` (or `flags.json`, `flux_table.csv` for flux)

Every exception, match and driver transaction carries a `file.csv:row` reference (the row
number you'd see in Excel). Outputs never contain the timestamp, so they're byte-for-byte
reproducible:

```bash
python scripts/replay.py reports/reconcile-20261201T210339Z
# replay OK: inputs unchanged and every output is identical
```

If someone edits an input or an output after the run, replay says which one.

## Evals

There are 35 hand-labeled cases, 25 for reconciliation and 10 for flux. I worked out each
answer by hand from the scenario before running the code on it.

Most of them are the cases that trip reconciliations up in practice. There are duplicates on
both sides, plus real repeat purchases that only look like duplicates. There are $0.01
differences, a transposition, and three $25 charges on the same day. Some cases cross
month-end: a purchase that hasn't cleared, a prior-period item clearing, a cutoff error.
Others cover partial refunds, an opening balance that's off, a statement export missing a
line, and a bank line for "COFFEE", which contains the word "fee". For flux, there's a real
variance sitting next to noise, a change of exactly 10% and $100, and a comparison month
with no data at all.

```bash
python evals/run_evals.py
```

| Metric | Result |
|---|---|
| Reconciliation exception precision | 94.1% (32/34) |
| Reconciliation exception recall | 94.1% (32/34) |
| Same, matching on row only (ignoring kind) | 100% / 100% |
| Cases with the exact unexplained difference | 100% (25/25) |
| Same-amount collision pairs matched correctly | 8/8 |
| Flux flag precision | 100% (12/12) |
| Flux flag recall | 100% (12/12) |

An exception only counts as correct if the side, the row and the kind all match.

The one miss is on purpose. `R07_one_cent_cryptic_names` is a coffee that's a cent off where
the bank says `SQ *JOES CAFE` and the ledger says `Coffee with Sam`. A person can tell it's
the same purchase; word similarity can't. The tool still flags both rows and gets the
unexplained difference exactly right (-$0.01). It just labels them "bank only" and "ledger
only" instead of one amount mismatch. I left it in so the eval isn't tuned to 100%.

Flux scoring 100% is a weaker claim than it looks: I wrote those 10 cases knowing how the
thresholds work. Real exports would be a better test.

CI (`.github/workflows/ci.yml`) runs the tests and evals on every push on Python 3.10 and
3.13. It fails if precision or recall drops below 90%, if the exact-difference rate drops
below 95%, or if `evals/results.json` in the repo is out of date.

## Design notes

Money is stored as integer cents. Every amount goes through `Decimal` first, because with
floats 0.1 + 0.2 isn't 0.3, and a reconciliation would end up showing differences that
aren't real.

Matching is greedy. For each pair with the same amount inside the date window, the cost is
`(1 - description similarity) + 0.1 x days apart`, and the cheapest pairs get taken first.
Row order breaks ties, so the output is the same every run. An optimal assignment (the
Hungarian algorithm) would only give a different answer in rare collision cases, and greedy
is much easier to walk an auditor through.

"Unexplained" means I don't know the cause yet. Fees, interest, refunds, duplicates, timing
and cutoff items count as explained, since each one either has a proposed entry or clears
next month. Amount mismatches, unrecorded charges and ledger items that never hit the bank
stay unexplained until someone looks at them. If part of the difference can't be traced to
any row, that usually means the opening balances are off or the statement is missing a line.

Flux flags need both thresholds by default. With "over 10%" alone, a $3 change on Netflix
gets flagged. With "over $100" alone, a 5% rent increase does. Requiring both keeps the list
to changes someone would actually ask about, and you can switch it to either in the settings.

Claude writes the explanations and the scripts produce the numbers. A model is good at
describing a birthday dinner at The Keg in one clear sentence. It shouldn't be the thing
adding up a ledger, which is why `check_explanations.py` exists.

## Limitations

- Similarity is word and character overlap, so cryptic bank descriptions (R07) can be missed.
- The ledger is an expense tracker, so income like a paycheque always shows up as unexplained
  in the bank.
- One bank account and one currency per run.
- The proposed entries use a simple chart of accounts (configurable in settings).

## Tests

```bash
pip install -r requirements.txt
pytest -q
```
