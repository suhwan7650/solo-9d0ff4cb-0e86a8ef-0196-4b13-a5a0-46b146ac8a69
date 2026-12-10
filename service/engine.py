"""Simulation engines for ``POST /read-line``.

* :class:`VerilogEngine` compiles the delivered ``rtl/read_line.v`` together
  with ``sim/tb_read_line.v`` once (the testbench is plusarg-driven, so the
  same ``.vvp`` serves every request) and runs it per request.  The returned
  traces are therefore produced by the actual synthesizable Verilog module.
* The Python reference model in :mod:`service.reference` is the zero-dependency
  fallback (and the oracle used by the equivalence tests).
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

from .protocol import NormalizedRequest
from .reference import Trace, simulate as python_simulate

REPO_ROOT = Path(__file__).resolve().parent.parent
RTL_PATH = REPO_ROOT / "rtl" / "read_line.v"
TB_PATH = REPO_ROOT / "sim" / "tb_read_line.v"


class EngineError(RuntimeError):
    pass


@dataclass
class SimResult:
    trace: Trace
    engine: str
    warnings: List[str] = field(default_factory=list)


def find_iverilog() -> Tuple[Optional[str], Optional[str]]:
    exe = os.environ.get("READ_LINE_IVERILOG") or shutil.which("iverilog")
    if not exe:
        return None, None
    vvp = os.environ.get("READ_LINE_VVP") or shutil.which("vvp")
    if not vvp:
        # Common layout: <prefix>/bin/iverilog -> <prefix>/bin/vvp
        candidate = Path(exe).with_name("vvp")
        if candidate.exists():
            vvp = str(candidate)
    return exe, vvp


class VerilogEngine:
    """Compile-once, run-many Icarus Verilog backend."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._compile_lock = threading.Lock()
        self._vvp: Optional[str] = None
        self._cache_dir: Optional[str] = None
        self._compile_error: Optional[str] = None
        self.iverilog, self.vvp = find_iverilog()

    @property
    def available(self) -> bool:
        return self.iverilog is not None and self.vvp is not None and RTL_PATH.exists() and TB_PATH.exists()

    def _ensure_compiled(self) -> str:
        if self._vvp is not None:
            return self._vvp
        with self._compile_lock:
            if self._vvp is not None:
                return self._vvp
            if not self.available:
                raise EngineError(
                    "iverilog/vvp not found or rtl/sim files missing; "
                    "set READ_LINE_IVERILOG or use engine=python"
                )
            assert self.iverilog and self.vvp
            cache_dir = tempfile.mkdtemp(prefix="readline_ivl_")
            vvp_path = str(Path(cache_dir) / "read_line_sim.vvp")
            cmd = [
                self.iverilog, "-g2012",
                "-o", vvp_path,
                str(RTL_PATH),
                str(TB_PATH),
            ]
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=120,
            )
            if proc.returncode != 0 or not Path(vvp_path).exists():
                self._compile_error = (
                    f"iverilog compile failed (rc={proc.returncode})\n"
                    f"cmd: {' '.join(cmd)}\n"
                    f"stdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}"
                )
                shutil.rmtree(cache_dir, ignore_errors=True)
                raise EngineError(self._compile_error)
            self._cache_dir = cache_dir
            self._vvp = vvp_path
            return vvp_path

    def run(self, norm: NormalizedRequest) -> Trace:
        vvp_path = self._ensure_compiled()
        with self._lock:
            work = tempfile.mkdtemp(prefix="req_", dir=self._cache_dir)
            try:
                vec_path = Path(work) / "vectors.txt"
                out_path = Path(work) / "out.txt"
                rst_col = norm.reset if norm.reset is not None else [
                    1 if i == 0 else 0 for i in range(len(norm.main_clk))
                ]
                lines = []
                for i, (r, q, m, b) in enumerate(
                    zip(rst_col, norm.read_req, norm.main_clk, norm.backup_clk)
                ):
                    lines.append(f"{int(r)} {int(q)} {int(m)} {int(b)}")
                vec_path.write_text("\n".join(lines) + "\n", encoding="ascii")

                cmd = [
                    self.vvp, vvp_path,
                    f"+VECTORS={vec_path}",
                    f"+OUT={out_path}",
                ]
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, timeout=60, cwd=work,
                )
                if proc.returncode != 0:
                    raise EngineError(
                        f"vvp run failed (rc={proc.returncode})\n"
                        f"stdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}"
                    )
                if not out_path.exists():
                    raise EngineError(f"testbench produced no output file; {proc.stdout}")

                shift: List[int] = []
                done: List[int] = []
                for lineno, line in enumerate(out_path.read_text().splitlines()):
                    parts = line.split()
                    if len(parts) != 2:
                        raise EngineError(f"bad output line {lineno}: {line!r}")
                    s, d = int(parts[0]), int(parts[1])
                    if s not in (0, 1) or d not in (0, 1):
                        raise EngineError(f"non-binary output line {lineno}: {line!r}")
                    shift.append(s)
                    done.append(d)

                n = len(norm.main_clk)
                if len(shift) != n or len(done) != n:
                    raise EngineError(
                        f"trace length {len(shift)}/{len(done)} != input beats {n}; "
                        f"sim stdout: {proc.stdout[-500:]}"
                    )

                # Events/bookkeeping come from the Python twin; the arrays
                # above are the authoritative Verilog output.  The equivalence
                # suite guarantees the two agree beat-for-beat.
                twin = python_simulate(
                    norm.read_req, norm.main_clk, norm.backup_clk, rst_col
                )
                trace = Trace(
                    shift_clk=shift,
                    line_done=done,
                    events=twin.events,
                    stop_beat=twin.stop_beat,
                    switch_beat=twin.switch_beat,
                    done_beat=twin.done_beat,
                    pulse_beats=twin.pulse_beats,
                )
                if (shift != twin.shift_clk or done != twin.line_done):
                    trace.events.append({
                        "beat": -1,
                        "type": "engine_mismatch",
                        "detail": "Verilog and Python reference traces differ",
                    })
                return trace
            finally:
                shutil.rmtree(work, ignore_errors=True)


# Singleton backend (compilation cached across requests).
verilog_engine = VerilogEngine()


def run_python(norm: NormalizedRequest) -> SimResult:
    rst_col = norm.reset if norm.reset is not None else None
    trace = python_simulate(
        norm.read_req, norm.main_clk, norm.backup_clk, rst_col
    )
    return SimResult(trace=trace, engine="python-reference")


def simulate_request(norm: NormalizedRequest) -> SimResult:
    """Run the selected engine with auto-fallback semantics."""
    pref = (norm.engine_pref or os.environ.get("READ_LINE_ENGINE", "auto")).lower()

    if pref == "python":
        return run_python(norm)

    if pref == "verilog":
        trace = verilog_engine.run(norm)
        return SimResult(trace=trace, engine="verilog-iverilog")

    # auto
    if verilog_engine.available:
        try:
            trace = verilog_engine.run(norm)
            warns = list(norm.warnings)
            if any(e.get("type") == "engine_mismatch" for e in trace.events):
                warns.append(
                    "Verilog/Python trace mismatch detected; response arrays "
                    "are the Verilog simulation output"
                )
            return SimResult(trace=trace, engine="verilog-iverilog", warnings=warns)
        except EngineError as exc:
            result = run_python(norm)
            result.warnings = list(norm.warnings) + [
                f"Verilog engine unavailable, fell back to Python reference: {exc}"
            ]
            return result

    result = run_python(norm)
    result.warnings = list(norm.warnings) + [
        "iverilog not found on PATH; using Python cycle-accurate reference model"
    ]
    return result
