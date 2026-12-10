"""Cycle-accurate Python twin of ``rtl/defect_uart.v``.

The defect-UART controller continuously scans lines of 8 pixels and ships
bright-spot reports over a 2-beats-per-bit UART.  Every call to
:func:`simulate_defect` walks the submitted beat sequences exactly like the
single ``posedge clk`` always block in the Verilog module.  Index ``i`` of
every returned array is the register output *after* the monitoring-clock
rising edge that samples input beat ``i`` — the same alignment the
file-driven testbench records.

Contract summary (see README, section ``POST /defect-uart``):

* A non-reset beat where ``line_req[i]`` and the *previous* registered
  ``ready`` are both high accepts a new line (the request beat itself never
  shifts, exactly like ``read_line``).
* ``ready`` is low while a line is being acquired and whenever the 18-byte
  buffer has fewer than 9 free bytes (a line report is at most 1 mask +
  8 pixels = 9 bytes).  Bytes are enqueued atomically on the 8th shift
  pulse's falling (``line_done``) beat; the UART drains the FIFO in
  parallel with the next line acquisition.
* The read/shift/stop/clock-switch timing is identical to ``read_line``;
  once the main clock is judged stopped the backup selector is sticky
  across lines until synchronous reset.
* Pixel ``pixel[i]`` is captured on the same beat as a shift rising edge.
  If any of the 8 pixels is ``255`` the whole line is discarded and a
  single ``0x00`` is enqueued; if every pixel is below ``threshold`` no
  byte is enqueued; otherwise the report is ``[mask] + qualifying pixels``
  with mask bit ``k`` = column ``k`` (bit 0 = first column), comparison
  ``pixel >= threshold``.
* UART: idle ``tx=1``; frame is start ``0``, 8 data bits LSB-first, stop
  ``1``; every bit cell is exactly 2 monitor beats (20 beats/frame).  A
  start bit is launched only on a beat where ``cts==1`` while the sender is
  idle and a byte is buffered; ``cts`` is ignored for the rest of a frame.
* Reset clears the in-flight line and the buffer, restores the main clock
  selector and drives ``tx=1`` / ``ready=1``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Acquisition FSM (same timing roles as service.reference).
ACQ_IDLE = 0
ACQ_RUN = 1
# Shift pulse generator.
P_IDLE = 0
P_HIGH = 1
# UART sender FSM.
U_IDLE = 0
U_SEND = 1

PIXELS_PER_LINE = 8
STOP_BEATS = 6
HIGH_BEATS = 2
BUF_DEPTH = 18
MIN_FREE = 9          # worst-case report length: 1 mask + 8 pixels
INVALID_PIXEL = 255


@dataclass
class DefectLine:
    """Bookkeeping for one accepted 8-pixel line."""

    index: int
    accept_beat: int
    done_beat: Optional[int] = None
    shift_rise_beats: List[int] = field(default_factory=list)
    sources: List[str] = field(default_factory=list)
    pixels: List[int] = field(default_factory=list)
    main_stop_beat: Optional[int] = None
    switch_beat: Optional[int] = None
    invalid_255: bool = False
    mask: Optional[int] = None
    qualifying: List[int] = field(default_factory=list)
    message: List[int] = field(default_factory=list)


@dataclass
class DefectTrace:
    # Beat-aligned register outputs (authoritative arrays in Verilog mode
    # are replaced by the real simulation output before the response is built).
    ready: List[int]
    shift_clk: List[int]
    line_done: List[int]
    tx: List[int]
    buffer_count: List[int]
    acq_state: List[int]
    tx_bytes: List[int] = field(default_factory=list)
    frames: List[Dict[str, Any]] = field(default_factory=list)
    decode_warnings: List[str] = field(default_factory=list)
    lines: List[DefectLine] = field(default_factory=list)
    events: List[Dict[str, Any]] = field(default_factory=list)
    peak_occupancy: int = 0
    sent_bytes: List[int] = field(default_factory=list)
    uart_starts: List[Dict[str, Any]] = field(default_factory=list)


def build_line_message(
    pixels: Sequence[int], threshold: int
) -> Tuple[List[int], Dict[str, Any]]:
    """Build the byte report for one captured 8-pixel line.

    Returns ``(message, info)`` where ``message`` is the ordered byte list
    to enqueue (empty = send nothing).
    """
    cap = [int(v) & 0xFF for v in pixels]
    thr = int(threshold) & 0xFF

    if any(v == INVALID_PIXEL for v in cap):
        return [0x00], {
            "invalid_255": True,
            "mask": None,
            "qualifying": [],
        }

    mask = 0
    qualifying: List[int] = []
    for column, value in enumerate(cap):
        if value >= thr:  # 达标：达到阈值（threshold <= 254，255 已作作废标记）
            mask |= 1 << column  # 低位 = 首列
            qualifying.append(value)

    if not qualifying:
        return [], {
            "invalid_255": False,
            "mask": 0,
            "qualifying": [],
        }

    return [mask & 0xFF] + qualifying, {
        "invalid_255": False,
        "mask": mask & 0xFF,
        "qualifying": list(qualifying),
    }


def uart_level_at_beat(frame_beat: int, data: int) -> int:
    """Level driven on ``tx`` for frame beat ``frame_beat`` (0..19).

    Bits occupy two beats each: bit 0 (start=0) at beats 0,1; data bit
    ``k`` (LSB first) at beats ``2+2k`` and ``3+2k``; stop (1) at 18,19.
    """
    if frame_beat <= 1:
        return 0  # start bit
    if frame_beat >= 18:
        return 1  # stop bit
    data_bit = frame_beat // 2 - 1
    return (int(data) >> data_bit) & 1


def decode_uart(
    tx: Sequence[int],
    reset: Optional[Sequence[int]] = None,
) -> Tuple[List[int], List[Dict[str, Any]], List[str]]:
    """Decode complete 2-beat/bit UART frames from a beat-level ``tx`` trace.

    A frame starts at row ``s`` where ``tx[s-1]==1`` and ``tx[s]==0``
    (the start bit's first beat).  Only frames whose full 20-beat cell is
    present in the array are returned as complete bytes; truncated tails
    are reported as warnings.  A frame whose 20-beat window contains an
    active reset beat is aborted by the DUT (reset forces ``tx=1`` and
    clears the sender) and is discarded with a warning.
    """
    n = len(tx)
    reset_col = [int(v) & 1 for v in reset] if reset is not None else [0] * n
    bytes_out: List[int] = []
    frames: List[Dict[str, Any]] = []
    warnings: List[str] = []

    def reset_inside(s: int) -> Optional[int]:
        for j in range(s, min(n, s + 20)):
            if reset_col[j]:
                return j
        return None

    s = 1
    while s < n:
        if not (tx[s - 1] == 1 and tx[s] == 0):
            s += 1
            continue

        if s + 19 >= n:
            warnings.append(
                f"UART frame starting at beat {s} is truncated by the trace "
                f"end ({n} beats); no complete byte emitted"
            )
            break

        rst_beat = reset_inside(s)
        if rst_beat is not None:
            warnings.append(
                f"UART frame starting at beat {s} was aborted by reset at "
                f"beat {rst_beat}; byte not counted as sent"
            )
            s += 1  # keep scanning; post-reset frames may follow
            continue

        cell_ok = bool(tx[s] == 0 and tx[s + 1] == 0)  # start cell
        value = 0
        for k in range(8):
            first = s + 2 + 2 * k
            second = first + 1
            if tx[first] != tx[second]:
                cell_ok = False
            if tx[first] == 1:
                value |= 1 << k
        stop_ok = tx[s + 18] == 1 and tx[s + 19] == 1
        if not stop_ok:
            cell_ok = False

        frames.append({
            "start_beat": s,
            "byte": value,
            "byte_hex": f"{value:02x}",
            "cell_consistent": cell_ok,
            "stop_ok": stop_ok,
        })
        bytes_out.append(value)
        s += 20  # next frame can only start after the 20-beat frame cell

    return bytes_out, frames, warnings


def simulate_defect(
    threshold: int,
    main_clk: Sequence[int],
    backup_clk: Sequence[int],
    line_req: Sequence[int],
    pixels: Sequence[int],
    cts: Sequence[int],
    rst: Optional[Sequence[int]] = None,
    *,
    pixels_per_line: int = PIXELS_PER_LINE,
    stop_beats: int = STOP_BEATS,
    high_beats: int = HIGH_BEATS,
    buf_depth: int = BUF_DEPTH,
    min_free: int = MIN_FREE,
) -> DefectTrace:
    """Cycle-accurate simulation of :module:`rtl/defect_uart.v`."""
    n = len(main_clk)
    for name, seq in (
        ("backup_clk", backup_clk),
        ("line_req", line_req),
        ("pixels", pixels),
        ("cts", cts),
    ):
        if len(seq) != n:
            raise ValueError(f"{name} length {len(seq)} != main_clk length {n}")
    if rst is None:
        rst = [1 if i == 0 else 0 for i in range(n)]
    elif len(rst) != n:
        raise ValueError("rst length must match the beat sequences")

    thr = int(threshold) & 0xFF

    # --- acquisition / shift state (mirrors read_line + continuous framing) ---
    acq = ACQ_IDLE
    ps = P_IDLE
    main_d = 0
    bak_d = 0
    stall_cnt = 0
    main_stopped = False   # sticky until reset
    use_backup = False     # sticky until reset
    pix = 0
    hi_cnt = 0
    cap = [0] * pixels_per_line

    # --- 18-byte circular buffer ---
    mem = [0] * buf_depth
    wr_ptr = 0
    rd_ptr = 0
    buf_cnt = 0

    # --- UART sender ---
    ustate = U_IDLE
    bcnt = 0          # in U_SEND: frame-beat index driven on the current row
    udata = 0
    tx_reg = 1

    # --- registered outputs ---
    ready_reg = 1
    shift_reg = 0
    done_reg = 0

    out_ready: List[int] = []
    out_shift: List[int] = []
    out_done: List[int] = []
    out_tx: List[int] = []
    out_cnt: List[int] = []
    out_acq: List[int] = []

    events: List[Dict[str, Any]] = []
    lines: List[DefectLine] = []
    current: Optional[DefectLine] = None
    sent_bytes: List[int] = []
    uart_starts: List[Dict[str, Any]] = []
    peak = 0

    for i in range(n):
        r = int(rst[i]) & 1
        req = int(line_req[i]) & 1
        m = int(main_clk[i]) & 1
        b = int(backup_clk[i]) & 1
        px = int(pixels[i]) & 0xFF
        c = int(cts[i]) & 1

        # Combinational edge detects from the previous-beat history.
        main_rise = 1 if (m == 1 and main_d == 0) else 0
        main_fall = 1 if (m == 0 and main_d == 1) else 0
        bak_rise = 1 if (b == 1 and bak_d == 0) else 0

        stop_now = (
            acq == ACQ_RUN
            and not main_rise
            and not main_fall
            and stall_cnt >= stop_beats - 1
        )

        main_trig = (
            acq == ACQ_RUN and ps == P_IDLE and main_rise
            and not main_stopped and not use_backup
        )
        bak_trig = (
            acq == ACQ_RUN and ps == P_IDLE and bak_rise and use_backup
        )
        trigger = bool(main_trig or bak_trig)
        trig_source = "main" if main_trig else ("backup" if bak_trig else None)

        done_pulse = (
            acq == ACQ_RUN and ps == P_HIGH
            and hi_cnt == 1 and pix == pixels_per_line
        )

        # UART wants to launch a frame this beat only when idle, buffered
        # data exists and cts is high on this same beat.
        pop_now = (ustate == U_IDLE and buf_cnt > 0 and c == 1)
        pop_byte = mem[rd_ptr] if pop_now else None

        push_bytes: List[int] = []
        done_out = 1 if done_pulse else 0

        #============================== reset ==============================
        if r:
            acq = ACQ_IDLE
            ps = P_IDLE
            main_d = 0
            bak_d = 0
            stall_cnt = 0
            main_stopped = False
            use_backup = False
            pix = 0
            hi_cnt = 0
            cap = [0] * pixels_per_line
            mem = [0] * buf_depth
            wr_ptr = rd_ptr = buf_cnt = 0
            ustate = U_IDLE
            bcnt = 0
            udata = 0
            tx_reg = 1
            ready_reg = 1
            shift_reg = 0
            done_reg = 0
            current = None
            events.append({"beat": i, "type": "reset"})
            out_ready.append(1)
            out_shift.append(0)
            out_done.append(0)
            out_tx.append(1)
            out_cnt.append(0)
            out_acq.append(ACQ_IDLE)
            continue

        # Edge-history registers update every non-reset beat.
        main_d = m
        bak_d = b

        #========================= acquisition FSM =========================
        acq_next = acq
        if acq == ACQ_IDLE:
            shift_reg = 0
            ps = P_IDLE
            hi_cnt = 0
            stall_cnt = 0
            pix = 0
            # NOTE: main_stopped/use_backup are sticky across lines and are
            # deliberately NOT cleared here (only reset restores main).
            if req and ready_reg:
                # Handshake uses the ready register as it was before this edge
                # (== ready output recorded at beat i-1; reset value at i=0).
                acq = ACQ_RUN
                acq_next = ACQ_RUN
                current = DefectLine(index=len(lines), accept_beat=i)
                lines.append(current)
                events.append({
                    "beat": i, "type": "line_start", "line": current.index,
                })

        elif acq == ACQ_RUN:
            # Main-clock stop detector (identical geometry to read_line).
            if main_rise or main_fall:
                stall_cnt = 0
            elif stall_cnt < stop_beats + 1:
                stall_cnt += 1

            # One-time sticky switch; persists for all later lines.
            if stop_now and pix < pixels_per_line and not main_stopped:
                main_stopped = True
                use_backup = True
                if current is not None:
                    current.main_stop_beat = i
                    current.switch_beat = i
                events.append({
                    "beat": i, "type": "main_stop",
                    "line": current.index if current else None,
                    "stall_beats": stop_beats,
                })
                events.append({
                    "beat": i, "type": "switch_to_backup",
                    "line": current.index if current else None,
                    "note": "selector sticky until reset; first backup rise triggers",
                })

            if trigger:
                # Shift rise is same-beat aligned to the source clock rise;
                # the 8-bit pixel bus is sampled on this exact beat.
                shift_reg = 1
                ps = P_HIGH
                hi_cnt = high_beats
                pix += 1
                cap[pix - 1] = px
                if current is not None:
                    current.shift_rise_beats.append(i)
                    current.sources.append(trig_source or "?")
                    current.pixels.append(px)
                events.append({
                    "beat": i, "type": "shift_rise",
                    "line": current.index if current else None,
                    "source": trig_source,
                    "pixel_index": pix,
                    "pixel": px,
                })

            elif ps == P_HIGH:
                if hi_cnt <= 1:
                    # Falling beat of the current shift pulse.
                    shift_reg = 0
                    ps = P_IDLE
                    if pix == pixels_per_line:
                        # Eighth pulse falls: line_done is one beat here and
                        # the complete report is atomically enqueued.
                        done_out = 1
                        message, info = build_line_message(cap, thr)
                        push_bytes = message
                        if current is not None:
                            current.done_beat = i
                            current.invalid_255 = bool(info["invalid_255"])
                            current.mask = info["mask"]
                            current.qualifying = list(info["qualifying"])
                            current.message = list(message)
                        events.append({
                            "beat": i, "type": "line_done",
                            "line": current.index if current else None,
                            "pixel": pixels_per_line,
                        })
                        events.append({
                            "beat": i, "type": "line_message",
                            "line": current.index if current else None,
                            "bytes": list(message),
                            "invalid_255": bool(info["invalid_255"]),
                            "mask": info["mask"],
                            "qualifying": list(info["qualifying"]),
                        })
                        acq = ACQ_IDLE
                        acq_next = ACQ_IDLE
                        current = None
                else:
                    shift_reg = 1
                    hi_cnt -= 1
            else:
                shift_reg = 0

        #============================ UART sender ==========================
        # Frame cell beats 0..19 (10 bits x 2 beats).  At the start edge
        # beat 0 is driven and bcnt is primed to 1 (the index driven on the
        # next row); in U_SEND the current bcnt is exactly this row's cell
        # index, so the 20 rows are contiguous and a new frame may launch on
        # the very next beat after the stop cell.
        if ustate == U_IDLE:
            tx_reg = 1
            bcnt = 0
            if pop_now:
                udata = pop_byte & 0xFF
                ustate = U_SEND
                bcnt = 1
                tx_reg = uart_level_at_beat(0, udata)  # start bit = 0
                sent_bytes.append(udata)
                uart_starts.append({"beat": i, "byte": udata})
                events.append({
                    "beat": i, "type": "uart_start",
                    "byte": udata, "byte_hex": f"{udata:02x}",
                    "cts": c,
                })
        else:  # U_SEND: bcnt is this row's frame-beat index (1..19)
            fb = bcnt
            tx_reg = uart_level_at_beat(fb, udata)
            if fb == 19:
                # Last beat of the stop cell: frame complete, back to idle.
                ustate = U_IDLE
                bcnt = 0
                events.append({
                    "beat": i, "type": "uart_frame_done",
                    "byte": udata, "byte_hex": f"{udata:02x}",
                    "start_beat": i - 19,
                })
            else:
                bcnt = fb + 1

        #===================== 18-byte FIFO commit =========================
        push_len = len(push_bytes)
        if push_len:
            for k, byte in enumerate(push_bytes):
                mem[(wr_ptr + k) % buf_depth] = byte & 0xFF
            wr_ptr = (wr_ptr + push_len) % buf_depth
        if pop_now:
            rd_ptr = (rd_ptr + 1) % buf_depth
        buf_cnt = buf_cnt + push_len - (1 if pop_now else 0)
        if not (0 <= buf_cnt <= buf_depth):
            raise RuntimeError(
                f"defect_uart buffer occupancy invariant violated at beat {i}: "
                f"cnt={buf_cnt} push={push_len} pop={pop_now}"
            )
        peak = max(peak, buf_cnt)

        #===================== ready register (post-edge) ==================
        # ready reflects the state after this edge: acquisition idle and at
        # least MIN_FREE bytes free.  The handshake above consumed the OLD
        # ready value, matching a registered ready output.
        ready_reg = 1 if (
            acq_next == ACQ_IDLE and buf_cnt <= buf_depth - min_free
        ) else 0

        out_ready.append(ready_reg)
        out_shift.append(shift_reg)
        out_done.append(done_out)
        out_tx.append(tx_reg)
        out_cnt.append(buf_cnt)
        out_acq.append(acq_next)

    tx_bytes, frames, decode_warnings = decode_uart(out_tx, rst)

    return DefectTrace(
        ready=out_ready,
        shift_clk=out_shift,
        line_done=out_done,
        tx=out_tx,
        buffer_count=out_cnt,
        acq_state=out_acq,
        tx_bytes=tx_bytes,
        frames=frames,
        decode_warnings=decode_warnings,
        lines=lines,
        events=events,
        peak_occupancy=peak,
        sent_bytes=sent_bytes,
        uart_starts=uart_starts,
    )
