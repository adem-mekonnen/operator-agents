"""Run pass^k evaluation over scenario tests.

Usage: uv run python scripts\run_evals.py --pass-k 3
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCENARIOS = [
    "tests/scenarios/test_asked_to_stop.py",
    "tests/scenarios/test_silent_replies.py",
    "tests/scenarios/test_quote_approval.py",
    "tests/scenarios/test_duplicate_inbox.py",
]


def run_once(scenario: str) -> tuple[int, str]:
    p = subprocess.run(
        [sys.executable, "-m", "pytest", str(ROOT / scenario), "-q"],
        capture_output=True, text=True, cwd=str(ROOT),
    )
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pass-k", type=int, default=3)
    args = ap.parse_args()

    results = {}
    for s in SCENARIOS:
        passes = 0
        for _ in range(args.pass_k):
            code, _ = run_once(s)
            if code == 0:
                passes += 1
        results[s] = {"pass_k": args.pass_k, "passes": passes, "pass_rate": passes / args.pass_k}
        print(f"{s}: {passes}/{args.pass_k}")

    out = ROOT / "evals" / "results" / f"pass_k_{args.pass_k}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"results written to {out}")

    all_green = all(v["passes"] == args.pass_k for v in results.values())
    return 0 if all_green else 1


if __name__ == "__main__":
    raise SystemExit(main())
