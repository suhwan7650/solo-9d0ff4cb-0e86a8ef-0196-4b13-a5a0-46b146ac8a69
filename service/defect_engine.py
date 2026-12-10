"""Simulation engines for ``POST /defect-uart``.

* :class:`DefectVerilogEngine` compiles the delivered
  ``rtl/defect_uart.v`` together with ``sim/tb_defect_uart.v`` once (the
  testbench is plusarg-driven) and runs it per request.  The returned
  beat arrays are therefore produced by the real synthesizable Verilog
  module; the testbench's independent UART monitor log (``+BYTES``) is
  cross-checked against the decoded ``tx`` waveform.
* The Python cycle twin in :mod:`service.defect_reference` is the
  zero-dependency fallback and the equivalence oracle.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Tuple

from .defect_protocol import DefectRequest
from .defect_reference import DefectTrace, decode_uart, simulate_defect

REPO_ROOT = Path(__file__).resolve().parent.parent
RTL_DEFECT_PATH = REPO_ROOT / "rtl" / "defect_uart.v"
TB_DEFECT_PATH = REPO_ROOT / "sim" / "tb_defect_uart.v"


class DefectEngineError(RuntimeError):
    pass


@dataclass
class DefectSimResult:
    trace: DefectTrace
    engine: str
    warnings: List[str] = field(default_factory=list)


def find_defect_iverilog() -> Tuple[Optional[str], Optional[str]]:
    """Reuse the read-line engine's discovery (same toolchain)."""
    from .engine import find_iverilog

    return find_iverilog()


class DefectVerilogEngine:
    """Compile-once, run-many Icarus Verilog backend for defect_uart."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._compile_lock = threading.Lock()
        self._vvp: Optional[str] = None
        self._cache_dir: Optional[str] = None
        self._compile_error: Optional[str] = None
        self.iverilog, self.vvp = find_defect_iverilog()

    @property
    def available(self) -> bool:
        return (
            self.iverilog is not None and self.vvp is not None
            and RTL_DEFECT_PATH.exists() and TB_DEFECT_PATH.exists()
        )

    def _ensure_compiled(self) -> str:
        if self._vvp is not None:
            return self._vvp
        with self._compile_lock:
            if self._vvp is not None:
                return self._vvp
            if not self.available:
                raise DefectEngineError(
                    "iverilog/vvp not found or rtl/sim defect files missing; "
                    "set READ_LINE_IVERILOG or use engine=python"
                )
            assert self.iverilog and self.vvp
            cache_dir = tempfile.mkdtemp(prefix="defect_ivl_")
            vvp_path = str(Path(cache_dir) / "defect_uart_sim.vvp")
            cmd = [
                self.iverilog, "-g2012", "-Wall",
                "-o", vvp_path,
                str(RTL_DEFECT_PATH),
                str(TB_DEFECT_PATH),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if proc.returncode != 0 or not Path(vvp_path).exists():
                self._compile_error = (
                    f"iverilog compile failed (rc={proc.returncode})\n"
                    f"cmd: {' '.join(cmd)}\n"
                    f"stdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}"
                )
                shutil.rmtree(cache_dir, ignore_errors=True)
                raise DefectEngineError(self._compile_error)
            self._cache_dir = cache_dir
            self._vvp = vvp_path
            return vvp_path

    def run(self, norm: DefectRequest) -> DefectTrace:
        vvp_path = self._ensure_compiled()
        with self._lock:
            work = tempfile.mkdtemp(prefix="req_", dir=self._cache_dir)
            try:
                vec_path = Path(work) / "vectors.txt"
                out_path = Path(work) / "out.txt"
                bytes_path = Path(work) / "bytes.txt"
                rst_col = norm.reset if norm.reset is not None else [
                    1 if i == 0 else 0 for i in range(len(norm.main_clk))
                ]
                lines = []
                for i, (r, q, m, b, p, c) in enumerate(zip(
                    rst_col, norm.line_req, norm.main_clk, norm.backup_clk,
                    norm.pixels, norm.cts,
                )):
                    lines.append(f"{int(r)} {int(q)} {int(m)} {int(b)} "
                                f"{int(p) & 0xFF} {int(c)}")
                vec_path.write_text("\n".join(lines) + "\n", encoding="ascii")

                cmd = [
                    self.vvp, vvp_path,
                    f"+VECTORS={vec_path}",
                    f"+OUT={out_path}",
                    f"+BYTES={bytes_path}",
                    f"+THRESHOLD={int(norm.threshold)}",
                ]
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, timeout=120, cwd=work,
                )
                if proc.returncode != 0:
                    raise DefectEngineError(
                        f"vvp run failed (rc={proc.returncode})\n"
                        f"stdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}"
                    )
                if not out_path.exists():
                    raise DefectEngineError(
                        f"defect testbench produced no output file; {proc.stdout}"
                    )

                ready: List[int] = []
                shift: List[int] = []
                done: List[int] = []
                tx: List[int] = []
                for lineno, line in enumerate(out_path.read_text().splitlines()):
                    parts = line.split()
                    if len(parts) != 4:
                        raise DefectEngineError(
                            f"bad defect output line {lineno}: {line!r}"
                        )
                    rdy, s, d, t = (int(x) for x in parts)
                    for name, val in (("ready", rdy), ("shift", s),
                                      ("done", d), ("tx", t)):
                        if val not in (0, 1):
                            raise DefectEngineError(
                                f"non-binary {name} output line {lineno}: {line!r}"
                            )
                    ready.append(rdy)
                    shift.append(s)
                    done.append(d)
                    tx.append(t)

                n = len(norm.main_clk)
                if not (len(ready) == len(shift) == len(done) == len(tx) == n):
                    raise DefectEngineError(
                        f"defect trace lengths "
                        f"{len(ready)}/{len(shift)}/{len(done)}/{len(tx)} "
                        f"!= input beats {n}; sim stdout: {proc.stdout[-500:]}"
                    )

                tb_bytes: List[int] = []
                if bytes_path.exists():
                    for line in bytes_path.read_text().splitlines():
                        line = line.strip()
                        if line:
                            tb_bytes.append(int(line) & 0xFF)

                # Bookkeeping/events come from the Python twin; the four beat
                # arrays above are the authoritative Verilog output.
                twin = simulate_defect(
                    norm.threshold, norm.main_clk, norm.backup_clk,
                    norm.line_req, norm.pixels, norm.cts, rst_col,
                )
                v_bytes, v_frames, v_decode_warn = decode_uart(tx, rst_col)

                trace = DefectTrace(
                    ready=ready,
                    shift_clk=shift,
                    line_done=done,
                    tx=tx,
                    buffer_count=twin.buffer_count,
                    acq_state=twin.acq_state,
                    tx_bytes=v_bytes,  # decoded from the Verilog tx waveform
                    frames=v_frames,
                    decode_warnings=v_decode_warn + list(twin.decode_warnings),
                    lines=twin.lines,
                    events=list(twin.events),
                    peak_occupancy=twin.peak_occupancy,
                    sent_bytes=twin.sent_bytes,
                    uart_starts=twin.uart_starts,
                )

                mismatches: List[str] = []
                for name, v_arr, p_arr in (
                    ("ready", ready, twin.ready),
                    ("shift_clk", shift, twin.shift_clk),
                    ("line_done", done, twin.line_done),
                    ("tx", tx, twin.tx),
                ):
                    if v_arr != p_arr:
                        for i, (a, b) in enumerate(zip(v_arr, p_arr)):
                            if a != b:
                                mismatches.append(
                                    f"{name}@{i}: verilog={a} python={b}"
                                )
                                break
                # The TB's own monitor log and the Python decode are two
                # independent byte reconstructions of the Verilog waveform.
                if tb_bytes != v_bytes:
                    mismatches.append(
                        f"tb_bytes={tb_bytes} != decoded_verilog_tx={v_bytes}"
                    )
                if v_bytes != twin.tx_bytes:
                    mismatches.append(
                        f"verilog_decode={v_bytes} != python_tx={twin.tx_bytes}"
                    )
                if mismatches:
                    trace.events.append({
                        "beat": -1,
                        "type": "engine_mismatch",
                        "detail": "; ".join(mismatches[:4]),
                    })
                return trace
            finally:
                shutil.rmtree(work, ignore_errors=True)


# Singleton backend (compilation cached across requests).
defect_verilog_engine = DefectVerilogEngine()


def run_python(norm: DefectRequest) -> DefectSimResult:
    rst_col = norm.reset if norm.reset is not None else None
    trace = simulate_defect(
        norm.threshold, norm.main_clk, norm.backup_clk,
        norm.line_req, norm.pixels, norm.cts, rst_col,
    )
    return DefectSimResult(trace=trace, engine="python-reference")


def simulate_defect_request(norm: DefectRequest) -> DefectSimResult:
    """Run the selected engine with auto-fallback semantics."""
    pref = (norm.engine_pref or os.environ.get("READ_LINE_ENGINE", "auto")).lower()

    if pref == "python":
        return run_python(norm)

    if pref == "verilog":
        trace = defect_verilog_engine.run(norm)
        return DefectSimResult(trace=trace, engine="verilog-iverilog")

    # auto
    if defect_verilog_engine.available:
        try:
            trace = defect_verilog_engine.run(norm)
            warns = list(norm.warnings)
            if any(e.get("type") == "engine_mismatch" for e in trace.events):
                warns.append(
                    "Verilog/Python defect trace mismatch detected; response "
                    "arrays are the Verilog simulation output"
                )
            return DefectSimResult(trace=trace, engine="verilog-iverilog",
                                   warnings=warns)
        except DefectEngineError as exc:
            result = run_python(norm)
            result.warnings = list(norm.warnings) + [
                f"Verilog defect engine unavailable, fell back to Python "
                f"reference: {exc}"
            ]
            return result

    result = run_python(norm)
    result.warnings = list(norm.warnings) + [
        "iverilog not found on PATH; using Python cycle-accurate defect model"
    ]
    return result
