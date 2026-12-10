#!/usr/bin/env python3
"""Cross-check the delivered Verilog module against the Python cycle twin.

Runs ``rtl/read_line.v`` + ``sim/tb_read_line.v`` under Icarus Verilog for
canonical scenarios and randomized beat sequences, and compares every beat
of ``shift_clk`` / ``line_done`` with ``service.reference.simulate``.

Also runs the independent property analyzer over the canonical stop-high /
stop-low scenarios and asserts every spec invariant holds.

Usage:
    python3 tests/verify_equiv.py
Environment:
    PATH must include iverilog/vvp (in Docker it does; locally extract or
    apt-install iverilog).
"""

from __future__ import annotations

import os
import random
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from service import scenarios  # noqa: E402
from service.analysis import analyze  # noqa: E402
from service.engine import VerilogEngine, find_iverilog  # noqa: E402
from service.protocol import NormalizedRequest  # noqa: E402
from service.reference import simulate as py_sim  # noqa: E402


def random_normal_clock(rng: random.Random, n: int) -> list[int]:
    half = rng.choice([2, 2, 3, 3, 4])
    phase = rng.randint(0, 3)
    return scenarios.clock_wave(n, half=half, phase=phase)


def random_vector(rng: random.Random) -> tuple[list[int], list[int], list[int]]:
    n = rng.randint(40, 220)
    main = random_normal_clock(rng, n)
    backup = random_normal_clock(rng, n)
    req = [0] * n
    req_beat = rng.randint(0, 4)
    req[req_beat] = 1

    # With probability ~70% freeze main at a random edge (stop-high/low).
    if rng.random() < 0.75:
        edges = scenarios.rising_edges(main) + scenarios.falling_edges(main)
        edges = [e for e in edges if e < n - 12]
        if edges:
            f = rng.choice(edges)
            main = scenarios.freeze(main, f)
    # Occasionally inject arbitrary single-bit glitches? No: keep to spec-ish
    # clocks but vary phases/freeze points broadly.
    return req, main, backup


def compare_one(ivl: VerilogEngine, req, main, bak, rst=None) -> list[str]:
    norm = NormalizedRequest(main_clk=list(main), backup_clk=list(bak),
                             read_req=list(req), reset=rst)
    vtrace = ivl.run(norm)
    ptrace = py_sim(req, main, bak, rst)
    errs: list[str] = []
    if vtrace.shift_clk != ptrace.shift_clk:
        for i, (a, b) in enumerate(zip(vtrace.shift_clk, ptrace.shift_clk)):
            if a != b:
                lo = max(0, i - 4)
                errs.append(
                    f"shift mismatch at beat {i}: verilog={a} python={b} "
                    f"context v={vtrace.shift_clk[lo:i + 6]} "
                    f"p={ptrace.shift_clk[lo:i + 6]}"
                )
                break
        if len(vtrace.shift_clk) != len(ptrace.shift_clk):
            errs.append(
                f"shift length {len(vtrace.shift_clk)} vs {len(ptrace.shift_clk)}"
            )
    if vtrace.line_done != ptrace.line_done:
        for i, (a, b) in enumerate(zip(vtrace.line_done, ptrace.line_done)):
            if a != b:
                errs.append(
                    f"done mismatch at beat {i}: verilog={a} python={b} "
                    f"v={vtrace.line_done[max(0,i-3):i+4]} "
                    f"p={ptrace.line_done[max(0,i-3):i+4]}"
                )
                break
    return errs


def main() -> int:
    exe, vvp = find_iverilog()
    print(f"iverilog={exe} vvp={vvp}")
    if not exe or not vvp:
        print("SKIP: Icarus Verilog not available on PATH.")
        print("Install iverilog (apt-get install iverilog) or run via the")
        print("compose 'verify' profile: docker compose --profile verify run --rm verify")
        return 2

    ivl = VerilogEngine()
    if not ivl.available:
        print("FAIL: VerilogEngine reports unavailable")
        return 2
    try:
        ivl._ensure_compiled()
        print(f"compiled TB+RTL -> {ivl._vvp}")
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: compilation failed:\n{exc}")
        return 2

    all_errors: list[str] = []
    n_vectors = 0

    # 1) Canonical scenarios at several lengths.
    scenario_names = [s["name"] for s in scenarios.list_scenarios()]
    for name in scenario_names:
        for length in (120, 200):
            sc = scenarios.build_scenario(name, n=length)
            errs = compare_one(ivl, sc.read_req, sc.main_clk, sc.backup_clk)
            n_vectors += 1
            if errs:
                all_errors.append(f"[scenario {name} n={length}] " + "; ".join(errs))
            else:
                norm = NormalizedRequest(
                    main_clk=sc.main_clk, backup_clk=sc.backup_clk,
                    read_req=sc.read_req, reset=None)
                trace = py_sim(sc.read_req, sc.main_clk, sc.backup_clk)
                verdict = analyze(norm, trace)
                status = "PASS" if verdict["ok"] else "FAIL"
                print(f"  [{status}] scenario={name:28s} n={length} "
                      f"pulses={verdict['counts']['shift_rising_edges']} "
                      f"main={verdict['counts']['main_pulses']} "
                      f"bak={verdict['counts']['backup_pulses']} "
                      f"done@{verdict['counts']['done_beat']}")
                if not verdict["ok"]:
                    all_errors.append(
                        f"[analysis {name} n={length}] "
                        + "; ".join(verdict["violations"])
                    )

    # 2) Randomized vectors.
    rng = random.Random(20261209)
    for t in range(120):
        req, main, bak = random_vector(rng)
        errs = compare_one(ivl, req, main, bak)
        n_vectors += 1
        if errs:
            all_errors.append(f"[random #{t} n={len(main)}] " + "; ".join(errs))
            if len(all_errors) > 5:
                break

    # 3) Explicit reset-column variants on a stop-high vector.
    sc = scenarios.build_scenario("main_stop_high", n=160)
    rst = [0] * len(sc.main_clk)
    rst[0] = 1
    errs = compare_one(ivl, sc.read_req, sc.main_clk, sc.backup_clk, rst)
    n_vectors += 1
    if errs:
        all_errors.append("[explicit-reset] " + "; ".join(errs))

    print(f"\nCompared {n_vectors} vectors beat-for-beat.")
    if all_errors:
        print("EQUIVALENCE FAILURES:")
        for e in all_errors[:20]:
            print(" -", e)
        return 1
    print("ALL VERILOG <-> PYTHON TRACES MATCH; canonical invariant checks pass.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
