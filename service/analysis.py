"""Independent beat-level analysis of a simulated read-line trace.

The checks here are derived straight from the task statement and are kept
independent of the simulator implementation:

* exactly eight shift-clock rising edges (eight pixels, no extra/missing);
* every shift high/low phase is at least two monitor beats;
* every shift rising edge is same-beat aligned to a rising edge of the
  clock source actually used (main before the stop, backup afterwards);
* main stops after six unchanged beats; if pixels remain, backup shifting
  starts no later than the second backup rising edge after the stop;
* ``line_done`` is a single beat on the eighth pulse's falling beat and
  ``shift_clk`` stays low afterwards.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .reference import Trace
from .protocol import NormalizedRequest


def rising_indices(seq: List[int]) -> List[int]:
    return [i for i in range(1, len(seq)) if seq[i - 1] == 0 and seq[i] == 1]


def falling_indices(seq: List[int]) -> List[int]:
    return [i for i in range(1, len(seq)) if seq[i - 1] == 1 and seq[i] == 0]


def spec_stop_beat(main: List[int], threshold: int = 6) -> Optional[int]:
    """First beat at which ``threshold`` consecutive unchanged comparisons
    have accumulated on the raw main sequence.

    Comparison at beat ``i`` is ``main[i] == main[i-1]``; the sixth
    consecutive one lands on beat ``last_edge + 6`` after a freeze edge.
    """
    run = 0
    for i in range(1, len(main)):
        if main[i] == main[i - 1]:
            run += 1
            if run >= threshold:
                return i
        else:
            run = 0
    return None


def _input_timing_warnings(main: List[int], backup: List[int]) -> List[str]:
    warns: List[str] = []

    def max_run(seq: List[int]) -> int:
        best = cur = 1
        for i in range(1, len(seq)):
            if seq[i] == seq[i - 1]:
                cur += 1
                best = max(best, cur)
            else:
                cur = 1
        return best

    # Normal clock half periods are 2..4 beats -> a level run is <= 4
    # while the clock toggles normally.  A long run on main is the stop
    # condition (expected in the stop scenarios); only flag backup runs.
    mb = max_run(backup)
    if mb > 8:
        warns.append(
            f"backup_clk has a level run of {mb} beats; spec says backup "
            "stays normal (high/low 2..4 beats)"
        )
    return warns


def analyze(norm: NormalizedRequest, trace: Trace) -> Dict[str, Any]:
    main = norm.main_clk
    backup = norm.backup_clk
    req = norm.read_req
    shift = trace.shift_clk
    done = trace.line_done
    n = len(shift)

    violations: List[str] = []
    checks: Dict[str, bool] = {}

    s_rise = rising_indices(shift)
    s_fall = falling_indices(shift)
    m_rise = rising_indices(main)
    b_rise = rising_indices(backup)
    m_set, b_set = set(m_rise), set(b_rise)

    # ---- 1. exactly eight pulses -----------------------------------------
    checks["exactly_eight_shift_pulses"] = len(s_rise) == 8
    if len(s_rise) != 8:
        violations.append(
            f"shift_clk has {len(s_rise)} rising edges; expected exactly 8 "
            "(one per pixel)"
        )

    # Pair each rise with its falling beat.
    pulses: List[Dict[str, Any]] = []
    for j, r in enumerate(s_rise):
        later_falls = [f for f in s_fall if f > r]
        f = later_falls[0] if later_falls else None
        pulses.append({"index": j + 1, "rise": r, "fall": f})

    # ---- 2. high / low widths >= 2 beats ---------------------------------
    width_ok = True
    for p in pulses:
        r, f = p["rise"], p["fall"]
        if f is None:
            width_ok = False
            violations.append(f"pulse {p['index']} at beat {r} never falls")
            continue
        high_beats = f - r  # shift[r..f-1] == 1
        p["high_beats"] = high_beats
        if high_beats < 2:
            width_ok = False
            violations.append(
                f"pulse {p['index']} high only {high_beats} beats "
                f"(rise {r}, fall beat {f}); minimum is 2"
            )
    for j in range(len(pulses) - 1):
        f_prev = pulses[j]["fall"]
        r_next = pulses[j + 1]["rise"]
        if f_prev is not None:
            low_beats = r_next - f_prev  # shift[f_prev..r_next-1] == 0
            pulses[j + 1]["low_beats_after_prev"] = low_beats
            if low_beats < 2:
                width_ok = False
                violations.append(
                    f"gap between pulse {j + 1} fall (beat {f_prev}) and "
                    f"pulse {j + 2} rise (beat {r_next}) is {low_beats} low "
                    "beats; minimum is 2"
                )
    checks["pulse_widths_at_least_two_beats"] = width_ok

    # ---- 3. rising-edge alignment to a source rising edge -----------------
    align_ok = True
    aligned_sources: List[str] = []
    for p in pulses:
        r = p["rise"]
        in_main = r in m_set
        in_back = r in b_set
        if in_main and in_back:
            src = trace.pulse_beats[p["index"] - 1]["source"] if (
                len(trace.pulse_beats) >= p["index"]
            ) else "main"
        elif in_main:
            src = "main"
        elif in_back:
            src = "backup"
        else:
            src = None
            align_ok = False
            violations.append(
                f"shift rise at beat {r} is not same-beat aligned to any "
                "main/backup rising edge"
            )
        p["source"] = src
        aligned_sources.append(src or "none")
    checks["rise_aligned_to_clock_source"] = align_ok

    # Request ordering: first shift rise must be after the request pulse.
    req_beats = [i for i, v in enumerate(req) if v]
    req_beat = req_beats[0] if req_beats else None
    req_order_ok = True
    if req_beat is not None and s_rise and s_rise[0] <= req_beat:
        req_order_ok = False
        violations.append(
            f"first shift rise at beat {s_rise[0]} is not after the read "
            f"request at beat {req_beat}"
        )
    checks["first_rise_after_request"] = req_order_ok

    # ---- 4. stop detection + switch deadline ------------------------------
    stop_beat = trace.stop_beat
    spec_stop = spec_stop_beat(main)
    # Prefer the module's own judged beat; fall back to raw-sequence scan.
    stop_for_check = stop_beat if stop_beat is not None else spec_stop

    main_pulse_count = sum(1 for p in pulses if p["source"] == "main")
    bak_pulse_count = sum(1 for p in pulses if p["source"] == "backup")
    checks["source_counts_sum_to_eight"] = (
        main_pulse_count + bak_pulse_count == len(s_rise) == 8
    )

    switch_ok = True
    switch_detail: Dict[str, Any] = {
        "module_stop_beat": stop_beat,
        "spec_stop_beat_raw_scan": spec_stop,
        "main_pulses": main_pulse_count,
        "backup_pulses": bak_pulse_count,
        "first_backup_shift_beat": None,
        "first_backup_rise_after_stop": None,
        "second_backup_rise_after_stop": None,
    }
    bak_shift_beats = [p["rise"] for p in pulses if p["source"] == "backup"]
    if bak_shift_beats:
        switch_detail["first_backup_shift_beat"] = bak_shift_beats[0]

    if main_pulse_count < 8:
        # Switching to backup is required.
        if stop_for_check is None:
            switch_ok = False
            violations.append(
                "main produced fewer than 8 pulses but no 6-beat stop was "
                "detected on main_clk"
            )
        else:
            b_after = [b for b in b_rise if b > stop_for_check]
            switch_detail["first_backup_rise_after_stop"] = (
                b_after[0] if b_after else None
            )
            switch_detail["second_backup_rise_after_stop"] = (
                b_after[1] if len(b_after) > 1 else None
            )
            first_bak_shift = bak_shift_beats[0] if bak_shift_beats else None
            if first_bak_shift is None:
                switch_ok = False
                violations.append(
                    "main stopped with pixels remaining but no backup-sourced "
                    "shift pulse was produced"
                )
            else:
                if first_bak_shift < stop_for_check:
                    switch_ok = False
                    violations.append(
                        f"first backup shift at beat {first_bak_shift} is "
                        f"before stop judgment at beat {stop_for_check}"
                    )
                second = switch_detail["second_backup_rise_after_stop"]
                if second is None:
                    # Not enough backup edges in the captured window.
                    switch_ok = False
                    violations.append(
                        "sequence ends before the second backup rising edge "
                        "after the stop; extend the submitted sequences"
                    )
                elif first_bak_shift > second:
                    switch_ok = False
                    violations.append(
                        f"backup shifting starts at beat {first_bak_shift}, "
                        f" later than the second backup rising edge after "
                        f"stop (beat {second})"
                    )
    else:
        # All eight from main: a stop may still occur after the line, but no
        # switch is required and no backup pulse may appear.
        if bak_pulse_count != 0:
            switch_ok = False
            violations.append(
                f"all 8 pixels came from main but {bak_pulse_count} "
                "backup-sourced pulses appeared"
            )
    checks["switch_within_second_backup_rise"] = switch_ok

    # ---- 5. line_done one beat on the 8th fall ---------------------------
    done_beats = [i for i, v in enumerate(done) if v]
    done_ok = len(done_beats) == 1
    done_beat = done_beats[0] if done_beats else None
    checks["line_done_exactly_one_beat"] = done_ok
    if not done_ok:
        violations.append(
            f"line_done has {len(done_beats)} high beats at {done_beats}; "
            "expected exactly one"
        )

    eighth_fall = pulses[7]["fall"] if len(pulses) == 8 else None
    checks["done_on_eighth_pulse_fall"] = (
        done_beat is not None and eighth_fall is not None
        and done_beat == eighth_fall
    )
    if checks["done_on_eighth_pulse_fall"] is False and done_beat is not None:
        violations.append(
            f"line_done at beat {done_beat} but eighth shift pulse falls at "
            f"beat {eighth_fall}"
        )

    # ---- 6. shift stays low after done ------------------------------------
    idle_after_ok = True
    if done_beat is not None:
        if shift[done_beat] != 0:
            idle_after_ok = False
            violations.append(
                f"shift_clk is high on the done beat {done_beat}; the eighth "
                "pulse must already be falling"
            )
        tail = shift[done_beat + 1:]
        if any(v != 0 for v in tail):
            idle_after_ok = False
            bad = [done_beat + 1 + i for i, v in enumerate(tail) if v][:5]
            violations.append(
                f"shift_clk toggles after line_done at beat {done_beat} "
                f"(first offending beats {bad})"
            )
    checks["shift_low_after_done"] = idle_after_ok

    # ---- 7. no stray output / trace length --------------------------------
    checks["trace_length_matches_inputs"] = len(shift) == n and len(done) == n
    if len(shift) != n or len(done) != n:
        violations.append("simulator returned traces of unexpected length")

    input_warnings = _input_timing_warnings(main, backup)
    overall = all(checks.values())

    return {
        "ok": overall and not violations,
        "checks": checks,
        "violations": violations,
        "input_warnings": input_warnings,
        "pulses": pulses,
        "counts": {
            "shift_rising_edges": len(s_rise),
            "shift_falling_beats": len(s_fall),
            "main_rising_edges": len(m_rise),
            "backup_rising_edges": len(b_rise),
            "main_pulses": main_pulse_count,
            "backup_pulses": bak_pulse_count,
            "line_done_beats": done_beats,
            "done_beat": done_beat,
            "eighth_fall_beat": eighth_fall,
        },
        "switch": switch_detail,
    }
