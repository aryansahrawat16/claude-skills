import sys

from conftest import ROOT

sys.path.insert(0, str(ROOT / "evals"))
import run_evals  # noqa: E402


def test_eval_suite_has_enough_cases_and_scores():
    res = run_evals.score()
    m = res["metrics"]
    assert m["reconciliation"]["cases"] + m["flux"]["cases"] >= 20
    for r in res["reconciliation_cases"]:
        assert "error" not in r, r
    assert 0 <= m["reconciliation"]["exception_recall"] <= 1
