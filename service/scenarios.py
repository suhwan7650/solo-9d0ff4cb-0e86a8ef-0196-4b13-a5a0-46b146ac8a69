"""Canonical inspection scenarios.

Each builder returns a :class:`Scenario` with the three beat sequences and
the ground-truth geometry (source rising-edge indices, expected stop beat).
The HTTP demo endpoint and the test suite use these to exercise the exact
"main stops high / stops low during a line" cases from the task statement.

Beat convention (same as the Verilog testbench):

* Index ``i`` is one monitoring-clock beat; arrays are sampled at the
  rising edge of beat ``i``.
* A clock with half-period ``h`` (2..4) starting low at beat 0 is
  ``level[i] = (i // h) % 2``: low samples ``0..h-1``, first rising edge
  at index ``h``, high samples ``h..2h-1``, falling edge at ``2h`` ...
* Freezing at an edge index ``f`` holds the level that edge establishes
  from ``f`` onward.  The stop detector then judges at ``f + 6`` (six
  consecutive unchanged comparisons at beats ``f+1..f+6``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Dict, Any


@dataclass
class Scenario:
    name: str
    description: str
    read_req: List[int]
    main_clk: List[int]
    backup_clk: List[int]
    meta: Dict[str, Any]


def clock_wave(n: int, half: int, phase: int = 0) -> List[int]:
    """Normal clock: level toggles every ``half`` beats, first rise at ``phase+half``.

    ``phase`` shifts the whole schedule right by ``phase`` beats while the
    initial ``phase + ...`` samples stay low.
    """
    if not (2 <= half <= 4):
        raise ValueError("half period must be 2..4 beats per spec")
    out = [0] * n
    for i in range(n):
        t = i - phase
        if t < 0:
            out[i] = 0
        else:
            out[i] = (t // half) % 2
    return out


def rising_edges(seq: List[int]) -> List[int]:
    return [i for i in range(1, len(seq)) if seq[i] == 1 and seq[i - 1] == 0]


def falling_edges(seq: List[int]) -> List[int]:
    return [i for i in range(1, len(seq)) if seq[i] == 0 and seq[i - 1] == 1]


def freeze(seq: List[int], at: int) -> List[int]:
    """Hold the level established at edge beat ``at`` for all i >= at."""
    out = list(seq)
    level = out[at]
    for i in range(at, len(out)):
        out[i] = level
    return out


def backup_wave_after(n: int, stop_beat: int, half: int = 2):
    """Build a spec-normal backup clock (every level 2..4 beats) whose first
    rising edge strictly after ``stop_beat`` lands as early as the allowed
    phase choices permit (within one rise spacing).

    Returns ``(wave, first_rise_after_stop)``.  The first rise index ``R``
    itself is kept in 2..4 so the initial low phase also obeys the 2..4 beat
    rule; rise spacing is ``2*half``.
    """
    spacing = 2 * half
    best_b = None
    best_r = None
    for r0 in range(2, 5):  # first rising edge at beat r0 in {2,3,4}
        # smallest j >= 0 with r0 + spacing*j > stop_beat
        j = max(0, (stop_beat + 1 - r0 + spacing - 1) // spacing)
        b = r0 + spacing * j
        if b < n and (best_b is None or b < best_b):
            best_b, best_r = b, r0
    if best_r is None:  # pragma: no cover - n is always large in callers
        return clock_wave(n, half=half, phase=0), None
    wave = clock_wave(n, half=half, phase=best_r - half)
    return wave, best_b


def _req_pulse(n: int, beat: int = 1, width: int = 1) -> List[int]:
    req = [0] * n
    for k in range(width):
        if 0 <= beat + k < n:
            req[beat + k] = 1
    return req


def build_scenario(name: str, n: int = 180) -> Scenario:
    name = name.lower()
    if name in ("normal_main", "normal", "main_normal"):
        return _normal_main(n)
    if name in ("main_stop_high", "stop_high", "main_stops_high"):
        return _stop_high(n, label="main_stop_high")
    if name in ("main_stop_low", "stop_low", "main_stops_low"):
        return _stop_low(n, label="main_stop_low")
    if name in ("main_never_rises", "main_stuck_low", "stuck_low"):
        return _stuck_low(n)
    if name in ("main_stop_high_early", "stop_high_early"):
        return _stop_high(n, k=2, label="main_stop_high_early")
    if name in ("main_stop_low_late", "stop_low_late"):
        return _stop_low(n, k=6, label="main_stop_low_late")
    raise KeyError(f"unknown scenario {name!r}")


def list_scenarios() -> List[Dict[str, str]]:
    return [
        {"name": "normal_main", "description": "主钟全程正常，8 个像素全部由主钟移位"},
        {"name": "main_stop_high", "description": "主钟读出 3 个像素后停高，换备钟补齐 5 个"},
        {"name": "main_stop_low", "description": "主钟读出 3 个像素后停低，换备钟补齐 5 个"},
        {"name": "main_stop_high_early", "description": "主钟仅读出 2 个像素即停高，备钟补齐 6 个"},
        {"name": "main_stop_low_late", "description": "主钟读出 6 个像素后停低，备钟补齐 2 个"},
        {"name": "main_never_rises", "description": "主钟复位后始终低电平，判停后全程由备钟读 8 个"},
    ]


def _normal_main(n: int) -> Scenario:
    mh = 3
    main = clock_wave(n, half=mh)
    bak = clock_wave(n, half=2, phase=1)
    req = _req_pulse(n, beat=1)
    main_rises = rising_edges(main)
    # 8th main rise: index (2*8-1)*mh = 15*3 = 45; fall of 8th pulse at 47.
    eighth_rise = main_rises[7]
    done_beat = eighth_rise + 2  # HIGH_BEATS=2 -> fall beat = rise+2
    return Scenario(
        name="normal_main",
        description="主钟全程正常（半周期 3 拍），8 个移位脉冲全部对齐主钟上升沿。",
        read_req=req,
        main_clk=main,
        backup_clk=bak,
        meta={
            "main_half": mh,
            "main_rises": main_rises[:8],
            "expected_pulses": 8,
            "expected_main_pulses": 8,
            "expected_backup_pulses": 0,
            "expected_done_beat": done_beat,
            "stop_beat": None,
        },
    )


def _stop_high(n: int, k: int = 3, label: str = "main_stop_high") -> Scenario:
    """Main produces ``k`` rising edges (k pixels), then freezes high at the
    k-th rising edge."""
    mh = 3
    main0 = clock_wave(n, half=mh)
    rises = rising_edges(main0)
    f = rises[k - 1]            # k-th rise index; freeze at this edge -> hold 1
    main = freeze(main0, f)
    # Backup runs normally with a phase chosen so a rise lands right after
    # the stop judgment s = f + 6 (well inside the second-edge deadline).
    s = f + 6
    bak, _ = backup_wave_after(n, s)
    req = _req_pulse(n, beat=1)
    bak_rises_after = [b for b in rising_edges(bak) if b > s]
    return Scenario(
        name=label,
        description=(
            f"主钟在第 {k} 个上升沿（beat {f}）后停高；判停 beat {s}；"
            f"之后由备钟完成剩余 {8 - k} 个像素。"
        ),
        read_req=req,
        main_clk=main,
        backup_clk=bak,
        meta={
            "main_half": mh,
            "freeze_beat": f,
            "freeze_level": 1,
            "stop_beat": s,
            "main_pulses_before_stop": k,
            "expected_main_pulses": k,
            "expected_backup_pulses": 8 - k,
            "backup_rises_after_stop": bak_rises_after[:4],
            "second_backup_rise_after_stop": (
                bak_rises_after[1] if len(bak_rises_after) > 1 else None
            ),
        },
    )


def _stop_low(n: int, k: int = 3, label: str = "main_stop_low") -> Scenario:
    """Main produces ``k`` pulses; freeze low at the falling edge that ends
    the k-th high phase (index 2*k*mh)."""
    mh = 3
    main0 = clock_wave(n, half=mh)
    falls = falling_edges(main0)
    f = falls[k - 1]            # k-th falling edge -> level becomes 0
    main = freeze(main0, f)
    s = f + 6
    bak, _ = backup_wave_after(n, s)
    req = _req_pulse(n, beat=1)
    bak_rises_after = [b for b in rising_edges(bak) if b > s]
    return Scenario(
        name=label,
        description=(
            f"主钟第 {k} 个高电平在 beat {f} 落下后停低；判停 beat {s}；"
            f"之后由备钟完成剩余 {8 - k} 个像素。"
        ),
        read_req=req,
        main_clk=main,
        backup_clk=bak,
        meta={
            "main_half": mh,
            "freeze_beat": f,
            "freeze_level": 0,
            "stop_beat": s,
            "main_pulses_before_stop": k,
            "expected_main_pulses": k,
            "expected_backup_pulses": 8 - k,
            "backup_rises_after_stop": bak_rises_after[:4],
            "second_backup_rise_after_stop": (
                bak_rises_after[1] if len(bak_rises_after) > 1 else None
            ),
        },
    )


def _stuck_low(n: int) -> Scenario:
    """Main is low from reset and never rises.

    Beat 0 is the reset beat; the request at beat 1 is accepted at the beat-1
    edge and the RUN stop counter starts evaluating from beat 2, so the sixth
    unchanged comparison lands on beat 7 (equivalent to the raw-sequence scan
    that counts from beat 1).  Backup (half=2, first rise at beat 2) is used
    from its first rise after the judgment and supplies all 8 pulses.
    """
    main = [0] * n
    bak = clock_wave(n, half=2, phase=0)  # rises at 2, 6, 10, 14, ...
    req = _req_pulse(n, beat=1)
    s = 7
    bak_rises_after = [b for b in rising_edges(bak) if b > s]
    return Scenario(
        name="main_never_rises",
        description="主钟全程低电平；beat 7 判停，备钟从其后首个上升沿（beat 10）起读满 8 个。",
        read_req=req,
        main_clk=main,
        backup_clk=bak,
        meta={
            "freeze_beat": 0,
            "freeze_level": 0,
            "stop_beat": s,
            "expected_main_pulses": 0,
            "expected_backup_pulses": 8,
            "backup_rises_after_stop": bak_rises_after[:4],
            "second_backup_rise_after_stop": (
                bak_rises_after[1] if len(bak_rises_after) > 1 else None
            ),
        },
    )
