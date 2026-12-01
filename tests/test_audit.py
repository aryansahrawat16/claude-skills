import json
import shutil

import check_explanations
import flux
import reconcile
import replay
from conftest import SKILL

EX = SKILL / "examples"


def only_dir(path):
    (d,) = [p for p in path.iterdir() if p.is_dir()]
    return d


def test_reconcile_report_folder_and_replay(tmp_path):
    rc = reconcile.main(["--bank", str(EX / "bank_2026-11.csv"), "--ledger", str(EX / "ledger.csv"),
                         "--config", str(EX / "config.json"), "--out", str(tmp_path)])
    assert rc == 0
    d = only_dir(tmp_path)
    m = json.loads((d / "manifest.json").read_text())
    assert set(m["inputs"]) == {"bank", "ledger"}
    assert len(m["inputs"]["bank"]["sha256"]) == 64
    assert m["settings"]["book_opening_balance"] == "3000.00"
    assert "run_at_utc" in m and "exceptions.csv" in m["outputs"]
    assert (d / "inputs" / "bank" / "bank_2026-11.csv").exists()
    assert replay.replay(d) == []


def test_replay_catches_edited_input(tmp_path):
    reconcile.main(["--bank", str(EX / "bank_2026-11.csv"), "--ledger", str(EX / "ledger.csv"), "--out", str(tmp_path)])
    d = only_dir(tmp_path)
    with open(d / "inputs" / "ledger" / "ledger.csv", "a") as f:
        f.write("99,Sneaky,1.00,Other,2026-11-20,\n")
    assert any("hash changed" in p for p in replay.replay(d))


def test_replay_catches_edited_output(tmp_path):
    reconcile.main(["--bank", str(EX / "bank_2026-11.csv"), "--ledger", str(EX / "ledger.csv"), "--out", str(tmp_path)])
    d = only_dir(tmp_path)
    m = json.loads((d / "manifest.json").read_text())
    m["outputs"]["summary.json"] = "0" * 64
    (d / "manifest.json").write_text(json.dumps(m))
    assert replay.replay(d) == ["output summary.json differs from the original run"]


def flux_dir(tmp_path):
    assert flux.main(["--ledger", str(EX / "ledger.csv"), "--month", "2026-11", "--out", str(tmp_path)]) == 0
    return only_dir(tmp_path)


def test_flux_replay(tmp_path):
    assert replay.replay(flux_dir(tmp_path)) == []


GOOD = """
## F1: Food & Dining vs last month
Up $185.73 (+67.6%), almost all a birthday dinner at The Keg for $186.50 (ledger.csv:32). Everything else netted to -$0.77.
## F2: Shopping vs last month
Nothing last month. Amazon desk lamp $120.00 (ledger.csv:27) and a Best Buy cable $34.99 (ledger.csv:34).
## F3: Travel vs last month
Flight to Vancouver, $412.00 (ledger.csv:28).
## F4: Food & Dining vs same month last year
Up $202.93, mostly the Keg dinner, $186.50 (ledger.csv:32).
## F5: Travel vs same month last year
Flight to Vancouver, $412.00 (ledger.csv:28).
"""


def test_explanations_pass_when_grounded(tmp_path):
    d = flux_dir(tmp_path)
    (d / "explanations.md").write_text(GOOD)
    assert check_explanations.check(d) == []


def test_explanations_fail_on_made_up_numbers_and_rows(tmp_path):
    d = flux_dir(tmp_path)
    bad = GOOD.replace("$34.99 (ledger.csv:34).", "$34.99 (ledger.csv:34), about $155 total.")
    bad = bad.replace("Up $202.93, mostly the Keg dinner, $186.50 (ledger.csv:32).", "Keg dinner (ledger.csv:30).")
    (d / "explanations.md").write_text(bad)
    problems = check_explanations.check(d)
    assert any("F2" in p and "$155" in p for p in problems)
    assert any("F4" in p and "ledger.csv:30" in p for p in problems)


def test_template_fails_until_filled(tmp_path):
    d = flux_dir(tmp_path)
    assert len(check_explanations.check(d)) == 5
