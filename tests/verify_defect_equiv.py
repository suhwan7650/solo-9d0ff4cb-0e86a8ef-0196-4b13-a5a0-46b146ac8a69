#!/usr/bin/env python3
"""Cross-check ``rtl/defect_uart.v`` against the Python cycle twin.

Runs ``rtl/defect_uart.v`` + ``sim/tb_defect_uart.v`` under Icarus Verilog
on canonical defect scenarios and broad randomized beat vectors (multiple
line requests, random 8-bit pixels incl. 255, arbitrary CTS gating and
mid-stream resets), and compares every beat of
``ready / shift_clk / line_done / tx`` with
:func:`service.defect_reference.simulate_defect`.

It also compares the testbench's independent UART byte-monitor log
(``+BYTES``) with the bytes decoded from the Verilog ``tx`` waveform and
with the Python report stream.

Usage:
    python3 tests/verify_defect_equiv.py
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from service import defect_scenarios, scenarios  # noqa: E402
from service.defect_analysis import analyze_defect  # noqa: E402
from service.defect_engine import DefectVerilogEngine, find_defect_iverilog  # noqa: E402
from service.defect_protocol import DefectRequest  # noqa: E402
from service.defect_reference import simulate_defect  # noqa: E402


def random_clock(rng: random.Random, n: int) -> list[int]:
    half = rng.choice([2, 2, 3, 3, 4])
    phase = rng.randint(0, 3)
    return scenarios.clock_wave(n, half=half, phase=phase)


def random_vector(rng: random.Random) -> dict:
    n = rng.randint(80, 520)
    main = random_clock(rng, n)
    backup = random_clock(rng, n)

    # With high probability freeze main at an early edge (stop-high/low),
    # exactly like the read-line equivalence vectors.
    if rng.random() < 0.8:
        edges = scenarios.rising_edges(main) + scenarios.falling_edges(main)
        edges = [e for e in edges if e < n - 30]
        if edges:
            main = scenarios.freeze(main, rng.choice(edges))

    # 1..4 one-beat line requests at well-separated beats (never beat 0).
    req = [0] * n
    n_req = rng.randint(1, 4)
    candidates = list(range(2, n - 40, rng.choice([12, 18, 26, 40])))
    rng.shuffle(candidates)
    for b in candidates[:n_req]:
        req[b] = 1
    if not any(req):
        req[rng.randint(1, 3)] = 1

    # Random 8-bit pixels; sprinkle 255 values so invalid-line handling is
    # exercised at shift-rise beats (and elsewhere, since pixels are per beat).
    pixels = [rng.randint(0, 255) for _ in range(n)]
    for _ in range(rng.randint(0, 6)):
        pixels[rng.randrange(n)] = 255

    # CTS: mostly high with random low runs; occasionally a long low prefix.
    cts = [1] * n
    if rng.random() < 0.7:
        for _ in range(rng.randint(1, 6)):
            start = rng.randrange(0, n)
            length = rng.randint(1, 40)
            for i in range(start, min(n, start + length)):
                cts[i] = 0
    if rng.random() < 0.3:
        cutoff = rng.randint(10, min(120, n))
        for i in range(cutoff):
            cts[i] = 0

    # Default beat-0 reset; sometimes add a mid-stream reset pulse.
    rst = [1 if i == 0 else 0 for i in range(n)]
    if rng.random() < 0.35 and n >= 120:
        rb = rng.randint(40, n - 40)
        width = rng.choice([1, 1, 2, 3])
        for i in range(rb, min(n, rb + width)):
            rst[i] = 1

    threshold = rng.randint(1, 254)
    return {
        "threshold": threshold, "main_clk": main, "backup_clk": backup,
        "line_req": req, "pixels": pixels, "cts": cts, "reset": rst,
    }


def compare_one(ivl: DefectVerilogEngine, vec: dict, tag: str) -> list[str]:
    norm = DefectRequest(
        threshold=vec["threshold"], main_clk=list(vec["main_clk"]),
        backup_clk=list(vec["backup_clk"]), line_req=list(vec["line_req"]),
        pixels=list(vec["pixels"]), cts=list(vec["cts"]), reset=list(vec["reset"]),
    )
    trace = ivl.run(norm)
    errs: list[str] = []
    twin = simulate_defect(
        norm.threshold, norm.main_clk, norm.backup_clk, norm.line_req,
        norm.pixels, norm.cts, norm.reset,
    )
    for name, v_arr, p_arr in (
        ("ready", trace.ready, twin.ready),
        ("shift", trace.shift_clk, twin.shift_clk),
        ("done", trace.line_done, twin.line_done),
        ("tx", trace.tx, twin.tx),
    ):
        if v_arr != p_arr:
            for i, (a, b) in enumerate(zip(v_arr, p_arr)):
                if a != b:
                    errs.append(
                        f"[{tag}] {name} mismatch @{i}: verilog={a} python={b} "
                        f"v={v_arr[max(0,i-3):i+4]} p={p_arr[max(0,i-3):i+4]}"
                    )
                    break
            if len(v_arr) != len(p_arr):
                errs.append(f"[{tag}] {name} length {len(v_arr)} != {len(p_arr)}")
    if trace.tx_bytes != twin.tx_bytes:
        errs.append(f"[{tag}] bytes verilog-decode={trace.tx_bytes} python={twin.tx_bytes}")
    mm = [e for e in trace.events if e.get("type") == "engine_mismatch"]
    for e in mm:
        errs.append(f"[{tag}] engine mismatch event: {e.get('detail')}")
    return errs


def main() -> int:
    exe, vvp = find_defect_iverilog()
    print(f"iverilog={exe} vvp={vvp}")
    if not exe or not vvp:
        print("SKIP: Icarus Verilog not available on PATH.")
        print("Install iverilog or run via the compose 'verify' profile.")
        return 2

    ivl = DefectVerilogEngine()
    if not ivl.available:
        print("FAIL: DefectVerilogEngine reports unavailable")
        return 2
    try:
        ivl._ensure_compiled()
        print(f"compiled defect RTL+TB -> {ivl._vvp}")
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: compilation failed:\n{exc}")
        return 2

    all_errors: list[str] = []
    n_vectors = 0

    # 1) Canonical defect scenarios (through the parser-free builders).
    for s in defect_scenarios.list_defect_scenarios():
        sc = defect_scenarios.build_defect_scenario(s["name"])
        vec = {
            "threshold": sc.threshold, "main_clk": sc.main_clk,
            "backup_clk": sc.backup_clk, "line_req": sc.line_req,
            "pixels": sc.pixels, "cts": sc.cts,
            "reset": [1 if i == 0 else 0 for i in range(len(sc.main_clk))],
        }
        errs = compare_one(ivl, vec, f"scenario:{s['name']}")
        n_vectors += 1
        if errs:
            all_errors.extend(errs)
        else:
            norm = DefectRequest(
                threshold=sc.threshold, main_clk=sc.main_clk,
                backup_clk=sc.backup_clk, line_req=sc.line_req,
                pixels=sc.pixels, cts=sc.cts, reset=vec["reset"],
            )
            trace = ivl.run(norm)
            verdict = analyze_defect(norm, trace)
            status = "PASS" if verdict["ok"] else "CHECK-FAIL"
            print(f"  [{status}] scenario={s['name']:22s} n={len(sc.main_clk):4d} "
                  f"lines={len(trace.lines)} bytes={len(trace.tx_bytes)} "
                  f"peak={trace.peak_occupancy}")
            if not verdict["ok"]:
                all_errors.append(
                    f"[analysis {s['name']}] " + "; ".join(verdict["violations"][:6])
                )

    # 2) Randomized vectors.
    rng = random.Random(20261210)
    for t in range(160):
        vec = random_vector(rng)
        errs = compare_one(ivl, vec, f"random#{t} n={len(vec['main_clk'])}")
        n_vectors += 1
        if errs:
            all_errors.extend(errs)
            print(errs[0])
            if len(all_errors) > 8:
                break

    # 3) Explicit threshold boundary vectors on a simple one-line geometry.
    base = defect_scenarios.defect_basic(n=200, threshold=1)
    for thr in (1, 2, 127, 128, 253, 254):
        vec = {
            "threshold": thr, "main_clk": base.main_clk,
            "backup_clk": base.backup_clk, "line_req": base.line_req,
            "pixels": base.pixels, "cts": base.cts,
            "reset": [1 if i == 0 else 0 for i in range(200)],
        }
        errs = compare_one(ivl, vec, f"threshold:{thr}")
        n_vectors += 1
        if errs:
            all_errors.extend(errs)

    print(f"\nCompared {n_vectors} defect vectors beat-for-beat (Verilog vs Python).")
    if all_errors:
        print("DEFECT EQUIVALENCE FAILURES:")
        for e in all_errors[:25]:
            print(" -", e)
        return 1
    print("ALL DEFECT VERILOG <-> PYTHON TRACES MATCH; TB byte monitor agrees; "
          "canonical checks pass.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
