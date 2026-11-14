#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio (ai-pcb-platform) E2E Test Suite Runner
Executes `tests/test_e2e_optimization_inventory.py` with tiered filtering and feature-level reporting.

Usage:
    python3 scripts/run_e2e_inventory_tests.py
    python3 scripts/run_e2e_inventory_tests.py --tier 1
    python3 scripts/run_e2e_inventory_tests.py --tier 2
    python3 scripts/run_e2e_inventory_tests.py --feature F05
    python3 scripts/run_e2e_inventory_tests.py -v
"""

import os
import sys
import argparse
import subprocess
import time

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_FILE = os.path.join(PLATFORM_ROOT, "tests", "test_e2e_optimization_inventory.py")


def main():
    parser = argparse.ArgumentParser(description="Vulcan Studio E2E & Optimization Inventory Test Runner")
    parser.add_argument("--tier", type=str, choices=["1", "2", "3", "4", "5", "all"], default="all",
                        help="Filter test execution by Tier (1: Feature, 2: Boundary, 3: Combo, 4: Real-World, 5: Adversarial, all)")
    parser.add_argument("--feature", type=str, default="",
                        help="Filter by Feature ID (e.g., F01, F05, F19, F34)")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Verbose pytest output")
    parser.add_argument("-x", "--exitfirst", action="store_true",
                        help="Exit instantly on first error or failure")
    parser.add_argument("-k", "--keyword", type=str, default="",
                        help="Additional pytest -k keyword expression")
    parser.add_argument("--capture", type=str, default="no", choices=["fd", "sys", "no"],
                        help="Pytest output capture mode (default: no)")
    args = parser.parse_args()

    pytest_args = [sys.executable, "-m", "pytest", TEST_FILE]

    if args.verbose:
        pytest_args.append("-v")
    else:
        pytest_args.append("-q")

    if args.exitfirst:
        pytest_args.append("-x")

    pytest_args.extend(["-s", f"--capture={args.capture}"])

    keyword_filters = []
    if args.feature:
        f_id = args.feature.upper()
        keyword_filters.append(f"f{f_id[1:] if f_id.startswith('F') else f_id}")
    elif args.tier != "all":
        tier_map = {
            "1": "TestTier1FeatureCoverage",
            "2": "TestTier2BoundaryCases",
            "3": "TestTier3CrossFeatureCombinations",
            "4": "TestTier4RealWorldScenarios",
            "5": "TestTier5AdversarialHardening",
        }
        keyword_filters.append(tier_map.get(args.tier, ""))

    if args.keyword:
        keyword_filters.append(args.keyword)

    if keyword_filters:
        combined_kw = " and ".join(keyword_filters)
        pytest_args.extend(["-k", combined_kw])

    print("=" * 80)
    print("🚀  Vulcan Studio (ai-pcb-platform) E2E Optimization Inventory Test Harness")
    print("=" * 80)
    print(f"Target Suite : {os.path.relpath(TEST_FILE, PLATFORM_ROOT)}")
    print(f"Filter Tier  : {args.tier.upper()}")
    print(f"Filter Feat  : {args.feature or 'ALL (F01-F35)'}")
    print(f"Command Line : {' '.join(pytest_args)}")
    print("=" * 80)

    t0 = time.time()
    res = subprocess.run(pytest_args, cwd=PLATFORM_ROOT)
    elapsed = time.time() - t0

    print("\n" + "=" * 80)
    print(f"⏱️  Execution completed in {elapsed:.2f} seconds | Exit code: {res.returncode}")
    print("=" * 80)

    sys.exit(res.returncode)


if __name__ == "__main__":
    main()
