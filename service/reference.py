"""Cycle-accurate reference model of ``rtl/read_line.v``.

Every call to :func:`simulate` walks the submitted sequences beat by beat,
exactly mirroring the single ``posedge clk`` always block in the Verilog
module.  Index ``i`` of the returned traces is the register output *after*
the monitoring-clock rising edge that samples input beat ``i`` — the same
alignment the file-driven testbench records.

This model is also the fallback engine of the HTTP service when Icarus
Verilog is not installed; ``tests/verify_equiv.py`` proves it matches the
real Verilog simulation on random and scenario vectors.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Dict, Any

L_IDLE, L_RUN, L_DONE = 0, 1, 2
P_IDLE, P_HIGH = 0, 1


@dataclass
class Trace:
    shift_clk: List[int]
    line_done: List[int]
    events: List[Dict[str, Any]] = field(default_factory=list)
    # Internal bookkeeping useful to the analyzer / tests.
    stop_beat: Optional[int] = None
    switch_beat: Optional[int] = None
    done_beat: Optional[int] = None
    pulse_beats: List[Dict[str, Any]] = field(default_factory=list)


def simulate(
    read_req: Sequence[int],
    main_clk: Sequence[int],
    backup_clk: Sequence[int],
    rst: Optional[Sequence[int]] = None,
    *,
    pixels: int = 8,
    stop_beats: int = 6,
    high_beats: int = 2,
) -> Trace:
    """Simulate one read-line request over ``N`` monitoring beats.

    Parameters
    ----------
    read_req, main_clk, backup_clk:
        Binary level sequences, all of equal length ``N``.
    rst:
        Optional reset sequence.  Defaults to synchronous reset active only
        on beat 0 (the protocol always guarantees both clocks are low at
        reset).
    """
    n = len(main_clk)
    if not (len(read_req) == n and len(backup_clk) == n):
        raise ValueError("read_req/main_clk/backup_clk must have equal length")
    if rst is None:
        rst = [1 if i == 0 else 0 for i in range(n)]
    elif len(rst) != n:
        raise ValueError("rst length must match clock sequences")

    # --- registers (reset state) ---
    lstate = L_IDLE
    pstate = P_IDLE
    main_d = 0
    bak_d = 0
    stall_cnt = 0
    main_stopped = False
    use_backup = False
    pix = 0
    hi_cnt = 0
    shift_clk_reg = 0
    line_done_reg = 0

    out_shift: List[int] = []
    out_done: List[int] = []
    events: List[Dict[str, Any]] = []
    pulse_beats: List[Dict[str, Any]] = []
    stop_beat: Optional[int] = None
    switch_beat: Optional[int] = None
    done_beat: Optional[int] = None

    for i in range(n):
        r = int(rst[i]) & 1
        req = int(read_req[i]) & 1
        m = int(main_clk[i]) & 1
        b = int(backup_clk[i]) & 1

        # Combinational edge detects from current sample + previous history.
        main_rise = 1 if (m == 1 and main_d == 0) else 0
        main_fall = 1 if (m == 0 and main_d == 1) else 0
        bak_rise = 1 if (b == 1 and bak_d == 0) else 0

        stop_now = (
            lstate == L_RUN
            and not main_rise
            and not main_fall
            and stall_cnt >= stop_beats - 1
        )

        main_trig = (
            lstate == L_RUN and pstate == P_IDLE and main_rise
            and not main_stopped and not use_backup
        )
        bak_trig = (
            lstate == L_RUN and pstate == P_IDLE and bak_rise and use_backup
        )
        trigger = bool(main_trig or bak_trig)
        trig_source = "main" if main_trig else ("backup" if bak_trig else None)

        done_pulse = (
            lstate == L_RUN and pstate == P_HIGH
            and hi_cnt == 1 and pix == pixels
        )

        if r:
            # ---- synchronous reset ----
            lstate = L_IDLE
            pstate = P_IDLE
            main_d = 0
            bak_d = 0
            stall_cnt = 0
            main_stopped = False
            use_backup = False
            pix = 0
            hi_cnt = 0
            shift_clk_reg = 0
            line_done_reg = 0
            out_shift.append(0)
            out_done.append(0)
            continue

        # line_done register follows done_pulse (one-beat pulse).
        line_done_reg = 1 if done_pulse else 0

        # Edge-history registers update every beat.
        main_d = m
        bak_d = b

        if lstate == L_IDLE:
            shift_clk_reg = 0
            pstate = P_IDLE
            hi_cnt = 0
            stall_cnt = 0
            main_stopped = False
            use_backup = False
            pix = 0
            if req:
                lstate = L_RUN
                events.append({"beat": i, "type": "request"})

        elif lstate == L_RUN:
            # --- main stop detection ---
            if main_rise or main_fall:
                stall_cnt = 0
            elif stall_cnt < stop_beats + 1:
                stall_cnt += 1

            # Stop is a one-time judgment: the hardware flags are sticky and
            # the same assignment is harmlessly repeated, but event/beat
            # bookkeeping must record only the first judgment beat.
            if stop_now and pix < pixels and not main_stopped:
                main_stopped = True
                use_backup = True
                stop_beat = i
                switch_beat = i
                events.append({
                    "beat": i,
                    "type": "main_stop",
                    "stall_beats": stop_beats,
                })
                events.append({
                    "beat": i,
                    "type": "switch_to_backup",
                    "note": "selector registered; first backup rise after this beat triggers",
                })

            # --- shift pulse generator ---
            if trigger:
                shift_clk_reg = 1
                pstate = P_HIGH
                hi_cnt = high_beats
                pix += 1
                events.append({
                    "beat": i,
                    "type": "shift_rise",
                    "source": trig_source,
                    "pixel": pix,
                })
                pulse_beats.append({
                    "pixel": pix,
                    "rise_beat": i,
                    "source": trig_source,
                    "fall_beat": None,
                })
            elif pstate == P_HIGH:
                if hi_cnt <= 1:
                    # Falling beat: shift goes low this beat.
                    shift_clk_reg = 0
                    pstate = P_IDLE
                    if pulse_beats:
                        pulse_beats[-1]["fall_beat"] = i
                    events.append({
                        "beat": i,
                        "type": "shift_fall",
                        "source": pulse_beats[-1]["source"] if pulse_beats else None,
                        "pixel": pix,
                    })
                    if pix == pixels:
                        lstate = L_DONE
                        done_beat = i
                        events.append({
                            "beat": i,
                            "type": "line_done",
                            "pixel": pixels,
                        })
                else:
                    shift_clk_reg = 1
                    hi_cnt -= 1
            else:
                shift_clk_reg = 0

        elif lstate == L_DONE:
            lstate = L_DONE
            pstate = P_IDLE
            hi_cnt = 0
            shift_clk_reg = 0

        else:  # pragma: no cover - defensive
            lstate = L_IDLE
            pstate = P_IDLE
            stall_cnt = 0
            main_stopped = False
            use_backup = False
            pix = 0
            hi_cnt = 0
            shift_clk_reg = 0

        out_shift.append(shift_clk_reg)
        out_done.append(line_done_reg)

    return Trace(
        shift_clk=out_shift,
        line_done=out_done,
        events=events,
        stop_beat=stop_beat,
        switch_beat=switch_beat,
        done_beat=done_beat,
        pulse_beats=pulse_beats,
    )
