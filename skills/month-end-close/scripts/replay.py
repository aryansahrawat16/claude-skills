"""Re-run a saved report and prove it gives the same answer.

    python replay.py <report folder>

1. Checks the copied inputs still match the hashes in manifest.json.
2. Re-runs the same script with the saved settings into a temp folder.
3. Compares every output file hash with the manifest.

Exit code 0 means anyone re-running this gets byte-identical results.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flux  # noqa: E402
import reconcile  # noqa: E402
from common import sha256_file  # noqa: E402


def replay(report_dir) -> List[str]:
    report_dir = Path(report_dir)
    manifest = json.loads((report_dir / "manifest.json").read_text())
    problems = []
    paths = {}
    for name, info in manifest["inputs"].items():
        p = report_dir / info["copied_to"]
        paths[name] = p
        if not p.exists():
            problems.append(f"input {name}: {p} is missing")
        elif sha256_file(p) != info["sha256"]:
            problems.append(f"input {name}: hash changed, the file was edited after the run")
    if problems:
        return problems

    tool = manifest["tool"].split("/")[-1]
    with tempfile.TemporaryDirectory() as tmp:
        if tool == "reconcile":
            result = reconcile.run_files(paths["bank"], paths["ledger"], manifest["settings"])
            outputs = reconcile.write_outputs(result, Path(tmp))
        elif tool == "flux":
            ledgers = [paths[k] for k in sorted(paths, key=lambda k: int(k.split("_")[1]))]
            result = flux.run_files(ledgers, manifest["settings"])
            outputs = flux.write_outputs(result, Path(tmp))
        else:
            return [f"don't know how to replay {manifest['tool']}"]
        fresh = {p.name: sha256_file(p) for p in outputs}

    for name, expected in manifest["outputs"].items():
        if fresh.get(name) != expected:
            problems.append(f"output {name} differs from the original run")
    for name in sorted(set(fresh) - set(manifest["outputs"])):
        problems.append(f"output {name} is new since the original run")
    return problems


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__)
        return 2
    problems = replay(argv[0])
    if problems:
        print("replay FAILED:")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("replay OK: inputs unchanged and every output is identical")
    return 0


if __name__ == "__main__":
    sys.exit(main())
