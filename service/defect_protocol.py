"""Request parsing / validation for ``POST /defect-uart``.

Canonical request::

    {
      "threshold": 128,                 # required, integer 1..254
      "main_clk":   [0,0,1,1,...],       # main clock levels per monitor beat
      "backup_clk": [0,0,1,1,...],       # backup clock levels
      "line_req":   [0,1,0,...],         # per-beat line request (optional;
                                         # default one pulse at beat 1)
      "pixels":     [0,12,255,...],     # 8-bit pixel per beat (0..255)
      "cts":        [1,1,...],           # per-beat CTS level (optional;
                                         # default all high)
      "reset":      [1,0,0,...],         # optional sync reset column
      "engine":     "auto"               # auto | verilog | python
    }

All beat sequences share one length ``N`` (array index = monitor beat).
The parser reuses the binary-sequence helpers and alias tables of
:mod:`service.protocol` so the two endpoints behave consistently.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .protocol import (
    MAX_BEATS,
    ProtocolError,
    _BACKUP_KEYS,
    _ENGINE_KEYS,
    _MAIN_KEYS,
    _REQ_KEYS,
    _RST_KEYS,
    _binary_seq,
    _find_key,
    _unwrap_sequence,
)
from . import defect_scenarios

_THRESHOLD_KEYS = (
    "threshold", "thresh", "th", "threshold_value", "threshold_level",
    "bright_threshold", "brightness_threshold", "cutoff", "bright_cutoff",
)
_PIXEL_KEYS = (
    "pixels", "pixel", "pix", "pixel_data", "px", "pixel_sequence",
    "pixel_samples", "samples_pixel", "pixel_values", "data_pixels",
)
_CTS_KEYS = (
    "cts", "cts_level", "cts_seq", "cts_sequence", "clear_to_send",
    "clear_to_send_level", "cts_line",
)
# The defect endpoint's canonical request field is ``line_req``; accept it
# first and then every /read-line alias for inspector-script compatibility.
_DEFECT_REQ_KEYS = ("line_req", "line_request", "line_request_pulse") + _REQ_KEYS

_MIN_THRESHOLD = 1
_MAX_THRESHOLD = 254


@dataclass
class DefectRequest:
    threshold: int
    main_clk: List[int]
    backup_clk: List[int]
    line_req: List[int]
    pixels: List[int]
    cts: List[int]
    reset: Optional[List[int]]
    engine_pref: str = "auto"
    warnings: List[str] = field(default_factory=list)
    scenario: Optional[str] = None


def _threshold_value(value: Any) -> int:
    if isinstance(value, bool):
        raise ProtocolError("threshold must be an integer 1..254 (boolean is not accepted)")
    if isinstance(value, int):
        t = value
    elif isinstance(value, float) and value.is_integer():
        t = int(value)
    elif isinstance(value, str):
        text = value.strip()
        try:
            t = int(text, 10)
        except ValueError:
            try:
                t = int(text, 0)
            except ValueError:
                raise ProtocolError(f"threshold {value!r} is not an integer") from None
    else:
        raise ProtocolError(f"threshold must be an integer 1..254, got {type(value).__name__}")
    if not (_MIN_THRESHOLD <= t <= _MAX_THRESHOLD):
        raise ProtocolError(
            f"threshold must be in [{_MIN_THRESHOLD}, {_MAX_THRESHOLD}] "
            f"(255 is reserved as the invalid-pixel marker); got {t}"
        )
    return t


def _pixel_seq(value: Any, name: str = "pixels") -> List[int]:
    value = _unwrap_sequence(value, name)
    if not isinstance(value, list):
        raise ProtocolError(f"field {name!r} must be a list of 0..255 pixel samples")
    out: List[int] = []
    for idx, v in enumerate(value):
        if isinstance(v, bool):
            out.append(1 if v else 0)
        elif isinstance(v, int):
            pv = v
        elif isinstance(v, float) and v.is_integer():
            pv = int(v)
        elif isinstance(v, str):
            text = v.strip()
            try:
                pv = int(text, 10)
            except ValueError:
                try:
                    pv = int(text, 0)
                except ValueError:
                    raise ProtocolError(
                        f"field {name!r}[{idx}]={v!r} is not an 8-bit integer"
                    ) from None
        else:
            raise ProtocolError(
                f"field {name!r}[{idx}]={v!r} is not an 8-bit pixel (0..255)"
            )
        if not (0 <= pv <= 255):
            raise ProtocolError(
                f"field {name!r}[{idx}]={pv} is out of range 0..255"
            )
        out.append(pv)
    if len(out) == 0:
        raise ProtocolError(f"field {name!r} is empty")
    if len(out) > MAX_BEATS:
        raise ProtocolError(f"field {name!r} has {len(out)} beats > limit {MAX_BEATS}")
    return out


def _default_req(n: int) -> List[int]:
    req = [0] * n
    if n >= 2:
        req[1] = 1
    else:
        req[0] = 1
    return req


def _default_cts(n: int) -> List[int]:
    return [1] * n


def parse_defect_payload(body: Any) -> DefectRequest:
    """Parse a decoded JSON body into a :class:`DefectRequest`."""
    warnings: List[str] = []

    # Scenario shortcut: {"scenario": "defect_basic", "threshold": 50, "length": 200}
    if isinstance(body, dict) and isinstance(body.get("scenario"), str):
        name = body["scenario"]
        length = body.get("length", 220)
        if not isinstance(length, int) or isinstance(length, bool) or length < 32:
            raise ProtocolError("scenario 'length' must be an integer >= 32")
        if length > MAX_BEATS:
            raise ProtocolError(f"length {length} > limit {MAX_BEATS}")
        _, thr_val = _find_key(body, _THRESHOLD_KEYS)
        threshold = _threshold_value(thr_val) if thr_val is not None else None
        try:
            sc = defect_scenarios.build_defect_scenario(
                name, n=length, threshold=threshold
            )
        except KeyError:
            avail = ", ".join(s["name"] for s in defect_scenarios.list_defect_scenarios())
            raise ProtocolError(
                f"unknown defect scenario {name!r}; available: {avail}"
            ) from None
        eng = "auto"
        _, ev = _find_key(body, _ENGINE_KEYS)
        if isinstance(ev, str):
            eng = ev.lower()
            if eng not in ("auto", "verilog", "python", "iverilog"):
                raise ProtocolError("engine must be one of auto|verilog|python")
            if eng == "iverilog":
                eng = "verilog"
        return DefectRequest(
            threshold=sc.threshold,
            main_clk=sc.main_clk,
            backup_clk=sc.backup_clk,
            line_req=sc.line_req,
            pixels=sc.pixels,
            cts=sc.cts,
            reset=None,
            engine_pref=eng,
            warnings=[f"generated defect scenario {sc.name!r}: {sc.description}"],
            scenario=sc.name,
        )

    if not isinstance(body, dict):
        raise ProtocolError("request body must be a JSON object")

    root = body
    for nk in ("clocks", "signals", "waves", "sequences"):
        nv = body.get(nk)
        if isinstance(nv, dict):
            root = nv
            break

    _, thr_val = _find_key(body, _THRESHOLD_KEYS)
    if thr_val is None:
        _, thr_val = _find_key(root, _THRESHOLD_KEYS)
    if thr_val is None:
        raise ProtocolError(
            "missing required field 'threshold' (integer 1..254; see README "
            "for the /defect-uart contract)"
        )
    threshold = _threshold_value(thr_val)

    _, main_val = _find_key(root, _MAIN_KEYS)
    if main_val is None:
        _, main_val = _find_key(body, _MAIN_KEYS)
    _, backup_val = _find_key(root, _BACKUP_KEYS)
    if backup_val is None:
        _, backup_val = _find_key(body, _BACKUP_KEYS)
    if main_val is None or backup_val is None:
        raise ProtocolError(
            "missing required fields 'main_clk' and/or 'backup_clk'"
        )
    main = _binary_seq(main_val, "main_clk")
    backup = _binary_seq(backup_val, "backup_clk")
    n = len(main)
    if len(backup) != n:
        raise ProtocolError(
            f"main_clk length {n} != backup_clk length {len(backup)}"
        )

    _, pix_val = _find_key(root, _PIXEL_KEYS)
    if pix_val is None:
        _, pix_val = _find_key(body, _PIXEL_KEYS)
    if pix_val is None:
        raise ProtocolError(
            "missing required field 'pixels' (one 0..255 8-bit pixel per monitor beat)"
        )
    pixels = _pixel_seq(pix_val, "pixels")
    if len(pixels) != n:
        raise ProtocolError(
            f"pixels length {len(pixels)} != clock sequence length {n}"
        )

    _, req_val = _find_key(root, _DEFECT_REQ_KEYS)
    if req_val is None:
        _, req_val = _find_key(body, _DEFECT_REQ_KEYS)
    if req_val is None:
        line_req = _default_req(n)
        warnings.append("line_req omitted; synthesized one-beat pulse at beat 1")
    else:
        line_req = _binary_seq(req_val, "line_req")
        if len(line_req) != n:
            raise ProtocolError("line_req length mismatch")

    _, cts_val = _find_key(root, _CTS_KEYS)
    if cts_val is None:
        _, cts_val = _find_key(body, _CTS_KEYS)
    if cts_val is None:
        cts = _default_cts(n)
        warnings.append("cts omitted; assumed all-high (UART may start every frame)")
    else:
        cts = _binary_seq(cts_val, "cts")
        if len(cts) != n:
            raise ProtocolError("cts length must match the beat sequences")

    reset: Optional[List[int]] = None
    _, rst_val = _find_key(body, _RST_KEYS)
    if rst_val is not None:
        reset = _binary_seq(rst_val, "reset")
        if len(reset) != n:
            raise ProtocolError("reset length must match the beat sequences")

    eng = "auto"
    _, eng_val = _find_key(body, _ENGINE_KEYS)
    if eng_val is not None:
        if not isinstance(eng_val, str) or eng_val.lower() not in (
            "auto", "verilog", "python", "iverilog"
        ):
            raise ProtocolError("engine must be one of auto|verilog|python")
        eng = "verilog" if eng_val.lower() in ("verilog", "iverilog") else eng_val.lower()

    if main[0] != 0 or backup[0] != 0:
        warnings.append(
            "beat 0 is expected to be the reset beat with both clocks low; "
            "received non-zero clock level at beat 0"
        )
    if reset is None or reset[0] != 1:
        warnings.append(
            "no synchronous reset at beat 0; the DUT's power-on register "
            "state is only defined for the default reset column"
        )
    if sum(line_req) == 0:
        warnings.append("line_req has no high beat; no line will be accepted")

    return DefectRequest(
        threshold=threshold,
        main_clk=main,
        backup_clk=backup,
        line_req=line_req,
        pixels=pixels,
        cts=cts,
        reset=reset,
        engine_pref=eng,
        warnings=warnings,
        scenario=None,
    )
