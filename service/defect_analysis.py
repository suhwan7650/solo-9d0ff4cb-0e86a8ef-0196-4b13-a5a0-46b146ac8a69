"""Independent beat-level analysis for ``POST /defect-uart``.

The checks are derived directly from the task statement and are kept
independent of the simulator internals where practical:

* beat-array lengths / binary levels and reset behavior;
* the ready handshake rule (low while acquiring or when < 9 free bytes) and
  the 18-byte buffer ceiling;
* one 8-pixel shift line per accepted request, read-line timing/alignment;
* sticky main->backup switch after the 6-beat stop judgment;
* pixel sampling / 255-invalidation / threshold mask / byte ordering,
  end-to-end against the decoded UART byte stream;
* UART framing (2 beats/bit, LSB-first, start/stop cells), same-beat CTS
  gating at every frame start and frame integrity despite CTS changes;
* no Verilog/Python engine mismatch.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .defect_protocol import DefectRequest
from .defect_reference import (
    ACQ_IDLE,
    BUF_DEPTH,
    MIN_FREE,
    DefectTrace,
    build_line_message,
)


def rising_indices(seq: List[int]) -> List[int]:
    return [i for i in range(1, len(seq)) if seq[i - 1] == 0 and seq[i] == 1]


def falling_indices(seq: List[int]) -> List[int]:
    return [i for i in range(1, len(seq)) if seq[i - 1] == 1 and seq[i] == 0]


def analyze_defect(norm: DefectRequest, trace: DefectTrace) -> Dict[str, Any]:
    main = norm.main_clk
    backup = norm.backup_clk
    req = norm.line_req
    rst = norm.reset
    cts = norm.cts
    n = len(main)

    violations: List[str] = []
    checks: Dict[str, bool] = {}

    ready = trace.ready
    shift = trace.shift_clk
    done = trace.line_done
    tx = trace.tx

    def fail(key: str, msg: str) -> None:
        checks[key] = False
        violations.append(msg)

    def pass_(key: str) -> None:
        checks[key] = True

    #---- 0. lengths / binary ------------------------------------------------
    arrays = {"ready": ready, "shift_clk": shift, "line_done": done, "tx": tx,
              "buffer_count": trace.buffer_count, "acq_state": trace.acq_state}
    length_ok = all(len(a) == n for a in arrays.values())
    checks["trace_lengths_match_inputs"] = length_ok
    if not length_ok:
        bad = {k: len(v) for k, v in arrays.items() if len(v) != n}
        violations.append(f"output trace lengths mismatch input beats {n}: {bad}")

    binary_ok = all(
        all(v in (0, 1) for v in a)
        for a in (ready, shift, done, tx, trace.acq_state)
    )
    checks["outputs_are_binary"] = binary_ok
    if not binary_ok:
        violations.append("one or more beat outputs contain non-binary values (e.g. Verilog X)")

    count_ok = all(0 <= c <= BUF_DEPTH for c in trace.buffer_count)
    checks["buffer_occupancy_within_18"] = count_ok and trace.peak_occupancy <= BUF_DEPTH
    if not count_ok:
        bad = [i for i, c in enumerate(trace.buffer_count) if not (0 <= c <= BUF_DEPTH)][:5]
        violations.append(f"buffer occupancy out of [0,18] at beats {bad}")

    #---- 1. reset behavior --------------------------------------------------
    rst_col = rst if rst is not None else [1 if i == 0 else 0 for i in range(n)]
    reset_beats = [i for i, v in enumerate(rst_col) if v == 1]
    reset_ok = True
    for i in reset_beats:
        if not (ready[i] == 1 and tx[i] == 1 and shift[i] == 0 and done[i] == 0):
            reset_ok = False
            violations.append(
                f"reset beat {i}: outputs not in reset state "
                f"(ready={ready[i]}, tx={tx[i]}, shift={shift[i]}, done={done[i]})"
            )
        if trace.buffer_count[i] != 0 or trace.acq_state[i] != ACQ_IDLE:
            reset_ok = False
            violations.append(f"reset beat {i}: buffer/acquisition not cleared")
    checks["reset_clears_line_buffer_and_uart"] = reset_ok

    #---- 2. ready rule + handshake alignment --------------------------------
    ready_rule_ok = True
    for i in range(n):
        expected_ready = 1 if (
            trace.acq_state[i] == ACQ_IDLE
            and trace.buffer_count[i] <= BUF_DEPTH - MIN_FREE
        ) else 0
        if ready[i] != expected_ready:
            ready_rule_ok = False
            violations.append(
                f"ready[{i}]={ready[i]} violates rule (acq={trace.acq_state[i]}, "
                f"cnt={trace.buffer_count[i]}, expected {expected_ready})"
            )
            break
    checks["ready_low_while_reading_or_under_9_free"] = ready_rule_ok

    # Handshake beats inferred from the returned ready waveform: at beat i
    # the DUT sees the ready register produced at beat i-1 (row i-1).
    inferred_handshakes = []
    for i in range(1, n):
        if req[i] == 1 and rst_col[i] == 0 and ready[i - 1] == 1:
            inferred_handshakes.append(i)
    model_accepts = [ln.accept_beat for ln in trace.lines]
    handshake_ok = inferred_handshakes == model_accepts
    checks["request_ready_handshake_starts_lines"] = handshake_ok
    if not handshake_ok:
        violations.append(
            f"handshake beats from waveforms {inferred_handshakes} != "
            f"model line accepts {model_accepts}"
        )

    #---- 3. per-line shift geometry -----------------------------------------
    shift_rises = rising_indices(shift)
    shift_falls = falling_indices(shift)
    m_rises = set(rising_indices(main))
    b_rises = set(rising_indices(backup))
    done_beats = [i for i, v in enumerate(done) if v]

    lines_completed = [ln for ln in trace.lines if ln.done_beat is not None]
    all_completed = len(lines_completed) == len(trace.lines) and len(trace.lines) > 0
    checks["all_accepted_lines_completed"] = all_completed
    if not all_completed:
        violations.append(
            f"{len(trace.lines) - len(lines_completed)} accepted line(s) did not "
            "finish within the submitted beat window; extend the sequences"
        )

    line_geom_ok = True
    pulse_detail: List[Dict[str, Any]] = []
    for ln in lines_completed:
        rb = list(ln.shift_rise_beats)
        if len(rb) != 8:
            line_geom_ok = False
            violations.append(
                f"line #{ln.index} accepted@{ln.accept_beat} has "
                f"{len(rb)} shift rises; expected 8"
            )
            continue
        if ln.done_beat is None or done[ln.done_beat] != 1:
            line_geom_ok = False
            violations.append(f"line #{ln.index}: line_done not high at done beat")
        # The 8 rises must be a contiguous slice of the waveform rises and
        # the done beat must equal the 8th rise + 2 (HIGH_BEATS=2 fall).
        if rb[7] + 2 != ln.done_beat:
            line_geom_ok = False
            violations.append(
                f"line #{ln.index}: 8th rise {rb[7]} + 2 != done {ln.done_beat}"
            )
        for j, r in enumerate(rb):
            if r not in m_rises and r not in b_rises:
                line_geom_ok = False
                violations.append(
                    f"line #{ln.index} pulse {j + 1} rise@{r} not aligned to "
                    "a main/backup clock rise"
                )
            # width exactly 2 beats in this implementation family
            f = next((x for x in shift_falls if x > r), None)
            if f != r + 2:
                line_geom_ok = False
                violations.append(
                    f"line #{ln.index} pulse {j + 1} rise@{r} fall@{f}; "
                    "expected fall at rise+2"
                )
            src = ln.sources[j] if j < len(ln.sources) else None
            if src == "main" and r not in m_rises:
                line_geom_ok = False
                violations.append(f"line #{ln.index}: pulse@{r} labelled main but no main rise")
            if src == "backup" and r not in b_rises:
                line_geom_ok = False
                violations.append(f"line #{ln.index}: pulse@{r} labelled backup but no backup rise")
            pulse_detail.append({"line": ln.index, "pulse": j + 1,
                                "rise": r, "fall": f, "source": src})
    checks["eight_pulses_per_line_width2_aligned"] = line_geom_ok

    # line_done must be exactly one beat per completed line and nowhere else.
    done_ok = sorted(done_beats) == sorted(ln.done_beat for ln in lines_completed)
    checks["line_done_one_beat_per_line"] = done_ok
    if not done_ok:
        violations.append(
            f"line_done beats {done_beats} != per-line done beats "
            f"{[ln.done_beat for ln in lines_completed]}"
        )

    # Total shift rises match 8 per completed line (no stray pulses).
    total_rise_ok = len(shift_rises) == 8 * len(lines_completed)
    checks["no_stray_shift_pulses"] = total_rise_ok
    if not total_rise_ok:
        violations.append(
            f"shift_clk has {len(shift_rises)} rising edges; expected "
            f"{8 * len(lines_completed)} for {len(lines_completed)} completed lines"
        )

    #---- 4. clock switch timing + stickiness --------------------------------
    switch_ok = True
    switched_line_indices = []
    global_switch_beat: Optional[int] = None
    for ln in lines_completed:
        if "backup" in ln.sources:
            switched_line_indices.append(ln.index)
            stop_b = ln.main_stop_beat
            if stop_b is not None and global_switch_beat is None:
                global_switch_beat = stop_b
            bak_after = [i for i in rising_indices(backup) if stop_b is not None and i > stop_b]
            first_bak_shift = next((r for r, s in zip(ln.shift_rise_beats, ln.sources)
                                    if s == "backup"), None)
            if stop_b is not None and first_bak_shift is not None:
                second = bak_after[1] if len(bak_after) > 1 else None
                if first_bak_shift < stop_b or second is None or first_bak_shift > second:
                    switch_ok = False
                    violations.append(
                        f"line #{ln.index}: backup shift@{first_bak_shift} outside "
                        f"(stop@{stop_b}, 2nd backup rise@{second})"
                    )
    # Sticky: once a line used backup, every later completed line must use
    # backup for all its pulses (until a reset, which ends the segment).
    reset_set = set(reset_beats)
    seen_backup = False
    for ln in sorted(lines_completed, key=lambda x: x.accept_beat):
        # A reset between the previous line and this one clears stickiness.
        since = [rb for rb in reset_beats if ln.accept_beat > rb]
        last_reset = max(since) if since else None
        if last_reset is not None and last_reset > (
            max((l.accept_beat for l in lines_completed if l.accept_beat < ln.accept_beat),
                default=-1)
        ):
            seen_backup = False
        if seen_backup and ln.sources and any(s == "main" for s in ln.sources):
            switch_ok = False
            violations.append(
                f"line #{ln.index} uses main after the main clock had switched "
                "to sticky backup without an intervening reset"
            )
        if "backup" in ln.sources:
            seen_backup = True
    checks["clock_switch_deadline_and_sticky_backup"] = switch_ok

    #---- 5. pixel report construction + end-to-end bytes --------------------
    message_ok = True
    concat_messages: List[int] = []
    for ln in lines_completed:
        expected_msg, info = build_line_message(ln.pixels, norm.threshold)
        if ln.pixels != [norm.pixels[r] for r in ln.shift_rise_beats]:
            message_ok = False
            violations.append(
                f"line #{ln.index}: captured pixels {ln.pixels} do not match "
                f"pixels[] at shift rises {ln.shift_rise_beats}"
            )
        if ln.message != expected_msg:
            message_ok = False
            violations.append(
                f"line #{ln.index}: message {ln.message} != recomputed {expected_msg}"
            )
        # Mask bit order / threshold semantics.
        if not ln.invalid_255:
            recomputed_mask = 0
            for col, v in enumerate(ln.pixels):
                if v >= norm.threshold:
                    recomputed_mask |= 1 << col
            if ln.mask != recomputed_mask or (
                ln.message and ln.message[0] != recomputed_mask and recomputed_mask
            ):
                message_ok = False
                violations.append(
                    f"line #{ln.index}: mask {ln.mask:#04x} != recomputed "
                    f"{recomputed_mask:#04x} (threshold={norm.threshold})"
                )
        concat_messages.extend(ln.message)
    checks["pixel_threshold_mask_encoding"] = message_ok

    # Bytes whose frames actually reached the stop cell in the sender FSM
    # (frames killed by a mid-stream reset never emit uart_frame_done).
    completed_frames = [
        e for e in trace.events if e.get("type") == "uart_frame_done"
    ]
    completed_sent = [int(e["byte"]) for e in completed_frames]
    done_starts = [int(e.get("start_beat", -1)) for e in completed_frames]

    # With only the beat-0 reset the whole report concatenation must hit the
    # wire in FIFO order.  A later reset legitimately discards queued /
    # in-flight bytes, so reset-bearing traces only require the reset-aware
    # wire decode to equal the FSM-completed frames.
    clean_reset = all(i == 0 for i in reset_beats)
    wire_decode_ok = trace.tx_bytes == completed_sent
    if clean_reset:
        stream_ok = (
            wire_decode_ok
            and concat_messages == trace.tx_bytes
            and trace.sent_bytes == concat_messages
            and not trace.decode_warnings
        )
    else:
        stream_ok = wire_decode_ok
    checks["report_bytes_match_uart_stream"] = stream_ok
    if not stream_ok:
        violations.append(
            f"report concat {concat_messages} vs decoded tx bytes {trace.tx_bytes} "
            f"vs FSM-completed {completed_sent} vs FIFO popped {trace.sent_bytes}; "
            f"decode warnings {trace.decode_warnings}"
        )

    #---- 6. UART framing + CTS gating --------------------------------------
    uart_ok = True
    cts_ok = True
    frame_info: List[Dict[str, Any]] = []
    covered: List[range] = []
    for fr in trace.frames:
        s = fr["start_beat"]
        if not fr.get("cell_consistent", False) or not fr.get("stop_ok", False):
            uart_ok = False
            violations.append(f"UART frame@{s} malformed: {fr}")
        # A genuine frame start is the idle-high -> start-low transition.
        if s < 1 or tx[s - 1] != 1 or tx[s] != 0:
            uart_ok = False
            violations.append(f"frame@{s} does not begin with an idle->start falling edge")
        # CTS is sampled on the same beat that launches the start bit.
        if s >= n or cts[s] != 1:
            cts_ok = False
            violations.append(
                f"UART frame start@{s} launched without same-beat cts=1 "
                f"(cts={cts[s] if s < n else 'oob'})"
            )
        # Explicit 2-beat cell checks against the waveform.
        if s + 19 < n:
            if tx[s] != 0 or tx[s + 1] != 0:
                uart_ok = False
                violations.append(f"frame@{s}: start cell not two low beats")
            for k in range(8):
                a = s + 2 + 2 * k
                if tx[a] != tx[a + 1]:
                    uart_ok = False
                    violations.append(f"frame@{s}: data bit {k} cell width != 2")
            if tx[s + 18] != 1 or tx[s + 19] != 1:
                uart_ok = False
                violations.append(f"frame@{s}: stop cell not two high beats")
        covered.append(range(s, s + 20))
        frame_info.append(fr)

    # Wire-decoded complete starts must match the FSM's frame-completion
    # bookkeeping (both exclude frames aborted by a mid-stream reset).
    decoded_starts = [fr["start_beat"] for fr in trace.frames]
    if decoded_starts != done_starts:
        uart_ok = False
        violations.append(
            f"UART decoded starts {decoded_starts} vs frame-done starts {done_starts}"
        )

    # Every launch (including one later aborted by reset) required cts=1 on
    # its launch beat; cts is otherwise ignored inside a frame.
    launch_beats = [int(u["beat"]) for u in trace.uart_starts]
    for b in launch_beats:
        if b < n and cts[b] != 1:
            cts_ok = False
            violations.append(f"model UART start@{b} has cts[{b}]={cts[b]}")

    # Cover the nominal 20-beat cell of every launched frame (including
    # reset-aborted ones) so data/start levels are not mistaken for idle.
    for b in launch_beats:
        covered.append(range(b, min(n, b + 20)))

    # Outside all frame cells tx must be idle high.  (Data-bit edges inside
    # a frame are expected and are covered by the 20-beat ranges.)
    for i in range(n):
        if any(i in r for r in covered):
            continue
        if tx[i] != 1:
            uart_ok = False
            violations.append(
                f"tx[{i}]={tx[i]} outside any frame cell but idle must be 1"
            )
            break
    checks["uart_2beat_frames_lsb_first_stop"] = uart_ok
    checks["cts_gates_start_only"] = cts_ok

    #---- 7. engine health -----------------------------------------------------
    mismatch_events = [e for e in trace.events if e.get("type") == "engine_mismatch"]
    checks["verilog_python_traces_agree"] = not mismatch_events
    if mismatch_events:
        violations.append("; ".join(e.get("detail", "mismatch") for e in mismatch_events))

    overall = all(checks.values())
    counts = {
        "accepted_lines": len(trace.lines),
        "completed_lines": len(lines_completed),
        "shift_rising_edges": len(shift_rises),
        "line_done_beats": done_beats,
        "uart_frames": len(trace.frames),
        "tx_bytes": list(trace.tx_bytes),
        "tx_byte_count": len(trace.tx_bytes),
        "peak_buffer_occupancy": trace.peak_occupancy,
        "ready_low_beats": sum(1 for v in ready if v == 0),
        "reset_beats": reset_beats,
        "frame_starts": [fr["start_beat"] for fr in trace.frames],
    }
    return {
        "ok": overall and not violations,
        "checks": checks,
        "violations": violations,
        "counts": counts,
        "lines": [
            {
                "index": ln.index,
                "accept_beat": ln.accept_beat,
                "done_beat": ln.done_beat,
                "shift_rise_beats": ln.shift_rise_beats,
                "sources": ln.sources,
                "pixels": ln.pixels,
                "invalid_255": ln.invalid_255,
                "mask": ln.mask,
                "mask_hex": (f"0x{ln.mask:02x}" if ln.mask is not None else None),
                "qualifying": ln.qualifying,
                "message": ln.message,
                "main_stop_beat": ln.main_stop_beat,
                "switch_beat": ln.switch_beat,
            }
            for ln in trace.lines
        ],
        "frames": frame_info,
        "pulse_detail": pulse_detail,
        "decode_warnings": trace.decode_warnings,
    }
