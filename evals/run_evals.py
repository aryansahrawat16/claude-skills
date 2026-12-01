"""Score the month-end-close scripts against the labeled cases.

    python evals/run_evals.py [--min-recall 0.9 ...]

Reconciliation: precision/recall on exceptions (side + row + kind), % of cases
with the exact unexplained difference, and pairing accuracy on the collision cases.
Flux: precision/recall on flagged (category, comparison) pairs.

Writes evals/results.json and prints a table.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "skills" / "month-end-close" / "scripts"))
import flux  # noqa: E402
import reconcile  # noqa: E402


def pr(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    return round(p, 4), round(r, 4)


def row_of(ref):
    return int(ref.rsplit(":", 1)[1])


def run_recon(case_dir: Path) -> dict:
    case = json.loads((case_dir / "case.json").read_text())
    exp = case["expected"]
    expected = {(e["side"], e["row"], e["kind"]) for e in exp["exceptions"]}
    out = {"id": case["id"], "description": case["description"], "tags": case["tags"]}
    try:
        result = reconcile.run_files(case_dir / "bank.csv", case_dir / "ledger.csv", case["settings"])
    except Exception as e:  # a crash is a failed case, not a crashed eval
        out.update(error=repr(e), tp=0, fp=0, fn=len(expected), exact_unexplained=False,
                   expected_unexplained=exp["unexplained_difference"], got_unexplained=None,
                   missed=sorted(map(list, expected)), extra=[])
        return out
    got = {(e["side"], e["source_row"], e["kind"]) for e in result["exceptions"]}
    unexplained = result["summary"]["balances"]["unexplained_difference"]
    out.update(
        tp=len(got & expected), fp=len(got - expected), fn=len(expected - got),
        rows_tp=len({g[:2] for g in got} & {e[:2] for e in expected}),
        rows_fp=len({g[:2] for g in got} - {e[:2] for e in expected}),
        rows_fn=len({e[:2] for e in expected} - {g[:2] for g in got}),
        expected_unexplained=exp["unexplained_difference"], got_unexplained=unexplained,
        exact_unexplained=unexplained == exp["unexplained_difference"],
        missed=sorted(map(list, expected - got)), extra=sorted(map(list, got - expected)),
    )
    if "matches" in exp:
        pairs = {(row_of(m["bank_ref"]), row_of(m["ledger_ref"])) for m in result["matches"]}
        want = {tuple(p) for p in exp["matches"]}
        out["pairs_expected"] = len(want)
        out["pairs_correct"] = len(want & pairs)
    return out


def run_flux(case_dir: Path) -> dict:
    case = json.loads((case_dir / "case.json").read_text())
    expected = {(f["category"], f["comparison"]) for f in case["expected"]["flags"]}
    out = {"id": case["id"], "description": case["description"], "tags": case["tags"]}
    try:
        result = flux.run_files([case_dir / "ledger.csv"], case["settings"])
    except Exception as e:
        out.update(error=repr(e), tp=0, fp=0, fn=len(expected), missed=sorted(map(list, expected)), extra=[])
        return out
    got = {(f["category"], f["comparison"]) for f in result["flags"]}
    out.update(tp=len(got & expected), fp=len(got - expected), fn=len(expected - got),
               missed=sorted(map(list, expected - got)), extra=sorted(map(list, got - expected)))
    return out


def score(cases_root: Path = HERE):
    recon = [run_recon(d) for d in sorted((cases_root / "reconciliation" / "cases").iterdir()) if d.is_dir()]
    fl = [run_flux(d) for d in sorted((cases_root / "flux" / "cases").iterdir()) if d.is_dir()]

    tot = lambda rows, k: sum(r.get(k, 0) for r in rows)  # noqa: E731
    rp, rr = pr(tot(recon, "tp"), tot(recon, "fp"), tot(recon, "fn"))
    rowp, rowr = pr(tot(recon, "rows_tp"), tot(recon, "rows_fp"), tot(recon, "rows_fn"))
    exact = sum(r["exact_unexplained"] for r in recon)
    pe, pc = tot(recon, "pairs_expected"), tot(recon, "pairs_correct")
    fp_, fr_ = pr(tot(fl, "tp"), tot(fl, "fp"), tot(fl, "fn"))
    metrics = {
        "reconciliation": {
            "cases": len(recon),
            "exception_precision": rp, "exception_recall": rr,
            "row_precision_ignoring_kind": rowp, "row_recall_ignoring_kind": rowr,
            "exact_unexplained_difference_pct": round(100 * exact / len(recon), 1),
            "exact_unexplained_cases": f"{exact}/{len(recon)}",
            "collision_pairs_correct": f"{pc}/{pe}",
            "tp": tot(recon, "tp"), "fp": tot(recon, "fp"), "fn": tot(recon, "fn"),
        },
        "flux": {
            "cases": len(fl), "flag_precision": fp_, "flag_recall": fr_,
            "tp": tot(fl, "tp"), "fp": tot(fl, "fp"), "fn": tot(fl, "fn"),
        },
    }
    return {"metrics": metrics, "reconciliation_cases": recon, "flux_cases": fl}


def print_table(res):
    print(f"{'case':38} {'TP':>3} {'FP':>3} {'FN':>3}  {'unexplained (want / got)':28} ok")
    print("-" * 82)
    for r in res["reconciliation_cases"]:
        ok = r["fp"] == 0 and r["fn"] == 0 and r["exact_unexplained"]
        un = f"{r['expected_unexplained']} / {r.get('got_unexplained')}"
        print(f"{r['id']:38} {r['tp']:>3} {r['fp']:>3} {r['fn']:>3}  {un:28} {'yes' if ok else 'NO'}")
        for kind in ("missed", "extra"):
            for item in r.get(kind, []):
                print(f"{'':40}{kind}: {item}")
        if r.get("error"):
            print(f"{'':40}error: {r['error']}")
    print()
    print(f"{'case':38} {'TP':>3} {'FP':>3} {'FN':>3}  ok")
    print("-" * 52)
    for r in res["flux_cases"]:
        ok = r["fp"] == 0 and r["fn"] == 0
        print(f"{r['id']:38} {r['tp']:>3} {r['fp']:>3} {r['fn']:>3}  {'yes' if ok else 'NO'}")
        for kind in ("missed", "extra"):
            for item in r.get(kind, []):
                print(f"{'':40}{kind}: {item}")
    m = res["metrics"]
    rc, fx = m["reconciliation"], m["flux"]
    print()
    print("| Metric | Value |")
    print("|---|---|")
    print(f"| Reconciliation cases | {rc['cases']} |")
    print(f"| Exception precision | {rc['exception_precision']:.1%} |")
    print(f"| Exception recall | {rc['exception_recall']:.1%} |")
    print(f"| Row-level precision / recall (ignoring kind) | {rc['row_precision_ignoring_kind']:.1%} / {rc['row_recall_ignoring_kind']:.1%} |")
    print(f"| Exact unexplained difference | {rc['exact_unexplained_difference_pct']}% ({rc['exact_unexplained_cases']}) |")
    print(f"| Same-amount collision pairs correct | {rc['collision_pairs_correct']} |")
    print(f"| Flux cases | {fx['cases']} |")
    print(f"| Flux flag precision | {fx['flag_precision']:.1%} |")
    print(f"| Flux flag recall | {fx['flag_recall']:.1%} |")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(HERE / "results.json"))
    ap.add_argument("--min-precision", type=float, default=0.0, help="fail if any precision is below this")
    ap.add_argument("--min-recall", type=float, default=0.0, help="fail if any recall is below this")
    ap.add_argument("--min-exact", type=float, default=0.0, help="fail if exact-unexplained %% is below this")
    args = ap.parse_args(argv)

    res = score()
    Path(args.out).write_text(json.dumps(res, indent=2) + "\n")
    print_table(res)
    print(f"\nsaved {args.out}")

    rc, fx = res["metrics"]["reconciliation"], res["metrics"]["flux"]
    failures = []
    for name, v in [("exception precision", rc["exception_precision"]), ("flux precision", fx["flag_precision"])]:
        if v < args.min_precision:
            failures.append(f"{name} {v:.1%} < {args.min_precision:.1%}")
    for name, v in [("exception recall", rc["exception_recall"]), ("flux recall", fx["flag_recall"])]:
        if v < args.min_recall:
            failures.append(f"{name} {v:.1%} < {args.min_recall:.1%}")
    if rc["exact_unexplained_difference_pct"] < args.min_exact:
        failures.append(f"exact unexplained {rc['exact_unexplained_difference_pct']}% < {args.min_exact}%")
    if failures:
        print("\nEVAL GATE FAILED:\n  " + "\n  ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
