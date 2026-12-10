"""Request parsing / normalization for ``POST /read-line``.

The canonical contract (documented in README.md) is::

    {
      "main_clk":   [0, 0, 1, 1, ...],   # main clock levels per monitor beat
      "backup_clk": [0, 0, 1, 1, ...],   # backup clock levels per monitor beat
      "read_req":   [0, 1, 0, ...],       # one read-line pulse (optional)
      "reset":      [1, 0, 0, ...],       # optional synchronous reset column
      "engine":     "auto"                # auto | verilog | python
    }

The parser also accepts common aliases and shorthand pulse encodings so the
service is robust to how an inspector script constructs the request.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import scenarios

MAX_BEATS = 20000

_MAIN_KEYS = (
    "main_clk", "main_clock", "clock_main", "main", "mclk", "main_levels",
    "main_level", "main_sequence", "main_samples", "main_wave",
    "main_clock_seq", "main_signal",
)
_BACKUP_KEYS = (
    "backup_clk", "backup_clock", "clock_backup", "backup", "bclk",
    "backup_levels", "backup_level", "backup_sequence", "backup_samples",
    "backup_wave", "backup_clock_seq", "backup_signal",
)
_REQ_KEYS = (
    "read_req", "read_request", "read_line", "read_pulse", "req",
    "request", "read", "readline", "read_line_pulse",
    "line_req", "line_request", "line_request_pulse",
)
_RST_KEYS = ("reset", "rst", "reset_n", "rst_n")
_ENGINE_KEYS = ("engine", "simulator", "backend")

_SEQ_WRAP_KEYS = ("levels", "samples", "data", "sequence", "wave", "values", "seq")


class ProtocolError(ValueError):
    """Raised when the request body does not satisfy the protocol."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class NormalizedRequest:
    main_clk: List[int]
    backup_clk: List[int]
    read_req: List[int]
    reset: Optional[List[int]]
    engine_pref: str = "auto"  # auto | verilog | python
    warnings: List[str] = field(default_factory=list)
    scenario: Optional[str] = None


def _unwrap_sequence(value: Any, name: str) -> Any:
    """Accept wrapped encodings: ``{"levels": [...]}`` or a ``"0101"`` bitstring."""
    if isinstance(value, dict):
        for k in _SEQ_WRAP_KEYS:
            if k in value and isinstance(value[k], list):
                return value[k]
        raise ProtocolError(
            f"field {name!r} is an object without a sequence key "
            f"(expected one of {_SEQ_WRAP_KEYS})"
        )
    if isinstance(value, str):
        cleaned = value.replace(" ", "").replace(",", "").replace("_", "")
        if any(ch not in "01" for ch in cleaned):
            raise ProtocolError(
                f"field {name!r} bitstring must contain only '0'/'1' "
                f"(got {value[:40]!r})"
            )
        return [int(ch) for ch in cleaned]
    return value


def _binary_seq(value: Any, name: str) -> List[int]:
    value = _unwrap_sequence(value, name)
    if not isinstance(value, list):
        raise ProtocolError(f"field {name!r} must be a list of 0/1 beat samples")
    out: List[int] = []
    for idx, v in enumerate(value):
        if isinstance(v, bool):
            out.append(1 if v else 0)
        elif isinstance(v, int) and v in (0, 1):
            out.append(v)
        elif isinstance(v, float) and v.is_integer() and int(v) in (0, 1):
            out.append(int(v))
        elif isinstance(v, str) and v in ("0", "1"):
            out.append(int(v))
        else:
            raise ProtocolError(
                f"field {name!r}[{idx}]={v!r} is not a binary level (0 or 1)"
            )
    if len(out) == 0:
        raise ProtocolError(f"field {name!r} is empty")
    if len(out) > MAX_BEATS:
        raise ProtocolError(f"field {name!r} has {len(out)} beats > limit {MAX_BEATS}")
    return out


def _find_key(obj: Dict[str, Any], keys: Sequence[str]) -> Tuple[Optional[str], Any]:
    for k in keys:
        if k in obj and obj[k] is not None:
            return k, obj[k]
    # case-insensitive fallback
    lower = {str(k).lower(): v for k, v in obj.items()}
    for k in keys:
        if k in lower and lower[k] is not None:
            return k, lower[k]
    return None, None


def _expand_pulse(value: Any, n: int) -> Optional[List[int]]:
    """Expand a read pulse encoding into a length-``n`` binary sequence."""
    if value is None:
        return None
    if isinstance(value, (list, str)):
        return _binary_seq(value, "read_req")
    if isinstance(value, bool):
        seq = [0] * n
        if value:
            seq[1] = 1 if n > 1 else 0
        return seq
    if isinstance(value, int) and not isinstance(value, bool):
        beat = value
        if not (0 <= beat < n):
            raise ProtocolError(f"read pulse beat {beat} outside [0,{n - 1}]")
        seq = [0] * n
        seq[beat] = 1
        return seq
    if isinstance(value, dict):
        beat = None
        width = 1
        for bk in ("beat", "start", "index", "at", "pos", "position"):
            if bk in value:
                beat = value[bk]
                break
        for wk in ("width", "length", "duration", "cycles", "beats"):
            if wk in value:
                width = value[wk]
                break
        if beat is None:
            raise ProtocolError("read_pulse object needs one of beat/start/index")
        if not isinstance(beat, int) or isinstance(beat, bool):
            raise ProtocolError("read_pulse beat must be an integer")
        if not isinstance(width, int) or isinstance(width, bool) or width < 1:
            raise ProtocolError("read_pulse width must be a positive integer")
        if not (0 <= beat < n):
            raise ProtocolError(f"read pulse beat {beat} outside [0,{n - 1}]")
        seq = [0] * n
        for k in range(width):
            if beat + k < n:
                seq[beat + k] = 1
        return seq
    raise ProtocolError(f"unsupported read_req encoding: {type(value).__name__}")


def parse_payload(body: Any) -> NormalizedRequest:
    """Parse a decoded JSON body into a :class:`NormalizedRequest`."""
    warnings: List[str] = []

    # Scenario shortcut: {"scenario": "main_stop_high", "length": 180}
    if isinstance(body, dict) and "scenario" in body and isinstance(body["scenario"], str):
        name = body["scenario"]
        length = body.get("length", 180)
        if not isinstance(length, int) or isinstance(length, bool) or length < 32:
            raise ProtocolError("scenario 'length' must be an integer >= 32")
        if length > MAX_BEATS:
            raise ProtocolError(f"length {length} > limit {MAX_BEATS}")
        try:
            sc = scenarios.build_scenario(name, n=length)
        except KeyError:
            avail = ", ".join(s["name"] for s in scenarios.list_scenarios())
            raise ProtocolError(
                f"unknown scenario {name!r}; available: {avail}"
            ) from None
        eng = "auto"
        if isinstance(body, dict):
            _, ev = _find_key(body, _ENGINE_KEYS)
            if isinstance(ev, str):
                eng = ev.lower()
        return NormalizedRequest(
            main_clk=sc.main_clk,
            backup_clk=sc.backup_clk,
            read_req=sc.read_req,
            reset=None,
            engine_pref=eng,
            warnings=[f"generated scenario {sc.name!r}: {sc.description}"],
            scenario=sc.name,
        )

    # Bare array shorthand: [main, backup] or [main, backup, read_req]
    if isinstance(body, list):
        if len(body) < 2:
            raise ProtocolError(
                "array shorthand must be [main_clk, backup_clk] or "
                "[main_clk, backup_clk, read_req]"
            )
        main = _binary_seq(body[0], "main_clk")
        backup = _binary_seq(body[1], "backup_clk")
        req_val = body[2] if len(body) > 2 else None
        req = _expand_pulse(req_val, len(main))
        if req is None:
            req = _default_req(len(main))
            warnings.append("read_req omitted; synthesized one-beat pulse at beat 1")
        return _assemble(main, backup, req, None, "auto", warnings)

    if not isinstance(body, dict):
        raise ProtocolError("request body must be a JSON object")

    # Nested clocks object: {"clocks": {"main": [...], "backup": [...]}}
    root = body
    for nk in ("clocks", "signals", "waves", "sequences"):
        nv = body.get(nk)
        if isinstance(nv, dict):
            root = nv
            break

    _, main_val = _find_key(root, _MAIN_KEYS)
    _, backup_val = _find_key(root, _BACKUP_KEYS)
    if main_val is None:
        _, main_val = _find_key(body, _MAIN_KEYS)
    if backup_val is None:
        _, backup_val = _find_key(body, _BACKUP_KEYS)
    if main_val is None or backup_val is None:
        raise ProtocolError(
            "missing required fields 'main_clk' and/or 'backup_clk' "
            "(see README for the /read-line contract)"
        )

    main = _binary_seq(main_val, "main_clk")
    backup = _binary_seq(backup_val, "backup_clk")
    n = len(main)
    if len(backup) != n:
        raise ProtocolError(
            f"main_clk length {n} != backup_clk length {len(backup)} "
            "(both must be sampled on the same monitoring clock)"
        )

    _, req_val = _find_key(root, _REQ_KEYS)
    if req_val is None:
        _, req_val = _find_key(body, _REQ_KEYS)
    req = _expand_pulse(req_val, n)
    if req is None:
        req = _default_req(n)
        warnings.append("read_req omitted; synthesized one-beat pulse at beat 1")
    elif len(req) != n:
        raise ProtocolError("read_req length mismatch")

    reset: Optional[List[int]] = None
    _, rst_val = _find_key(body, _RST_KEYS)
    if rst_val is not None:
        reset = _binary_seq(rst_val, "reset")
        if len(reset) != n:
            raise ProtocolError("reset length must match clock sequences")

    eng = "auto"
    _, eng_val = _find_key(body, _ENGINE_KEYS)
    if eng_val is not None:
        if not isinstance(eng_val, str) or eng_val.lower() not in ("auto", "verilog", "python", "iverilog"):
            raise ProtocolError("engine must be one of auto|verilog|python")
        eng = "verilog" if eng_val.lower() in ("verilog", "iverilog") else eng_val.lower()

    return _assemble(main, backup, req, reset, eng, warnings)


def _default_req(n: int) -> List[int]:
    req = [0] * n
    if n >= 2:
        req[1] = 1
    else:
        req[0] = 1
    return req


def _assemble(
    main: List[int],
    backup: List[int],
    req: List[int],
    reset: Optional[List[int]],
    eng: str,
    warnings: List[str],
) -> NormalizedRequest:
    # Basic protocol sanity: per spec both clocks are low at reset beat 0.
    if main[0] != 0 or backup[0] != 0:
        warnings.append(
            "beat 0 is expected to be the reset beat with both clocks low; "
            "received non-zero level at beat 0"
        )
    if sum(req) == 0:
        warnings.append("read_req has no high beat; the line FSM will stay IDLE")
    return NormalizedRequest(
        main_clk=main,
        backup_clk=backup,
        read_req=req,
        reset=reset,
        engine_pref=eng,
        warnings=warnings,
    )
