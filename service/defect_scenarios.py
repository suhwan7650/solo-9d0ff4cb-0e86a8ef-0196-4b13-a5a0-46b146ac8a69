"""Deterministic continuous-scan defect-UART scenarios.

Every builder returns a :class:`DefectScenario` with the six beat sequences
(threshold + main/backup clocks + line request + 8-bit pixels + cts) and
``meta`` carrying the hand-known expected report bytes / geometry used by
the unit tests, the example JSON files and the web console buttons.

The clock geometry reuses :mod:`service.scenarios` (same waves and
stop/freeze construction as the single-line ``/read-line`` service); pixel
samples are placed exactly on the shift-rise beats of the read-line twin so
the "sample on shift rising edge" rule is exercised precisely.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from . import scenarios
from .defect_reference import build_line_message
from .reference import simulate as readline_simulate


@dataclass
class DefectScenario:
    name: str
    description: str
    threshold: int
    main_clk: List[int]
    backup_clk: List[int]
    line_req: List[int]
    pixels: List[int]
    cts: List[int]
    meta: Dict[str, Any] = field(default_factory=dict)


def _req_pulse(n: int, beat: int = 1, width: int = 1) -> List[int]:
    req = [0] * n
    for k in range(width):
        if 0 <= beat + k < n:
            req[beat + k] = 1
    return req


def _pixels_on_rise_beats(n: int, rise_beats: List[int], values: List[int]) -> List[int]:
    pix = [0] * n
    for beat, value in zip(rise_beats, values):
        pix[beat] = int(value) & 0xFF
    return pix


def _readline_rise_beats(main: List[int], backup: List[int], req: List[int]) -> List[int]:
    """First-line shift rise beats under the unchanged read-line timing."""
    trace = readline_simulate(req, main, backup)
    return [p["rise_beat"] for p in trace.pulse_beats]


def _basic_line(n: int = 220):
    sc = scenarios.build_scenario("normal_main", n=n)
    req = _req_pulse(n, 1)
    rises = scenarios.rising_edges(sc.main_clk)[:8]
    return sc.main_clk, sc.backup_clk, req, rises


def _basic(n: int, threshold: int, values: List[int], name: str, desc: str,
           cts: Optional[List[int]] = None, extra_meta: Optional[Dict[str, Any]] = None
           ) -> DefectScenario:
    main, bak, req, rises = _basic_line(n)
    pix = _pixels_on_rise_beats(n, rises, values)
    message, info = build_line_message(values, threshold)
    meta = {
        "shift_rise_beats": rises,
        "done_beat": rises[7] + 2,
        "expected_message": message,
        "expected_tx_bytes": message,
        "mask": info["mask"],
        "invalid_255": info["invalid_255"],
        "qualifying": info["qualifying"],
    }
    if extra_meta:
        meta.update(extra_meta)
    return DefectScenario(
        name=name, description=desc, threshold=threshold,
        main_clk=main, backup_clk=bak, line_req=req, pixels=pix,
        cts=cts if cts is not None else [1] * n, meta=meta,
    )


def defect_basic(n: int = 220, threshold: int = 50) -> DefectScenario:
    values = [10, 20, 30, 40, 50, 60, 70, 80]
    return _basic(
        n, threshold, values, "defect_basic",
        "全程主钟读一行：阈值 50，第 5~8 列达标，掩码 0xF0，"
        "报告 5 字节 [F0 32 3C 46 50]，CTS 全程有效。",
    )


def defect_invalid_255(n: int = 200, threshold: int = 128) -> DefectScenario:
    values = [10, 20, 255, 40, 50, 60, 70, 80]
    return _basic(
        n, threshold, values, "defect_invalid_255",
        "第 3 列像素为 255：整行亮斑作废，只发 1 字节 0x00。",
    )


def defect_all_below(n: int = 200, threshold: int = 128) -> DefectScenario:
    values = [1, 2, 3, 4, 5, 6, 7, 8]
    return _basic(
        n, threshold, values, "defect_all_below",
        "8 个像素全部低于阈值 128：不产生任何字节，tx 全程空闲为 1。",
    )


def defect_mask_all(n: int = 260, threshold: int = 1) -> DefectScenario:
    values = [1, 2, 4, 8, 16, 32, 64, 128]
    return _basic(
        n, threshold, values, "defect_mask_all",
        "阈值 1 且 8 列全部达标：掩码 0xFF，先发掩码再按列序发 8 个像素（共 9 字节）。",
    )


def defect_stop_switch(n: int = 240, threshold: int = 50) -> DefectScenario:
    """Main stops high after 3 pulses; the defect line switches to backup
    exactly like /read-line; pixels are placed on the actual 8 shift rises."""
    sc = scenarios.build_scenario("main_stop_high", n=n)
    req = sc.read_req
    rises = _readline_rise_beats(sc.main_clk, sc.backup_clk, req)
    values = [10, 20, 30, 40, 50, 60, 70, 80]
    pix = _pixels_on_rise_beats(n, rises, values)
    message, info = build_line_message(values, threshold)
    return DefectScenario(
        name="defect_stop_switch",
        description=(
            "主钟读出 3 个像素后停高、判停后续用备钟补齐 5 个；"
            "像素落在真实移位沿上，报告仍为 [F0 32 3C 46 50]。"
        ),
        threshold=threshold,
        main_clk=sc.main_clk, backup_clk=sc.backup_clk, line_req=req,
        pixels=pix, cts=[1] * n,
        meta={
            "shift_rise_beats": rises,
            "done_beat": rises[7] + 2,
            "stop_beat": sc.meta["stop_beat"],
            "main_pulses": sc.meta["expected_main_pulses"],
            "backup_pulses": sc.meta["expected_backup_pulses"],
            "expected_message": message,
            "expected_tx_bytes": message,
            "mask": info["mask"],
        },
    )


def defect_cts_gated(n: int = 220, threshold: int = 50) -> DefectScenario:
    """CTS is low until beat 70; the first start bit is delayed to beat 70."""
    sc = defect_basic(n=n, threshold=threshold)
    cts = [0] * n
    for i in range(70, n):
        cts[i] = 1
    sc.cts = cts
    sc.name = "defect_cts_gated"
    sc.description = (
        "CTS 前 70 拍为低：字节虽已入队，起始位推迟到 beat 70（首个 cts=1 的"
        "空闲拍）；帧内不再检查 CTS。"
    )
    sc.meta["cts_first_high_beat"] = 70
    sc.meta["first_frame_start_beat"] = 70
    return sc


def defect_pipeline(n: int = 460, threshold: int = 1) -> DefectScenario:
    """Two worst-case (9-byte) lines: request 2 at beat 48, one beat after
    line 1's done@47 and while line 1's UART frames are still transmitting."""
    n = max(n, 460)
    main, bak, _, first_rises = _basic_line(n)
    req = [0] * n
    req[1] = 1
    req[48] = 1
    line1_values = [1, 2, 4, 8, 16, 32, 64, 128]
    line2_values = [2, 3, 5, 7, 11, 13, 17, 19]
    pix = [0] * n
    for rb, v in zip(first_rises, line1_values):
        pix[rb] = v
    all_rises = scenarios.rising_edges(main)
    line2_rises = [r for r in all_rises if r > 48][:8]
    for rb, v in zip(line2_rises, line2_values):
        pix[rb] = v
    msg1, _ = build_line_message(line1_values, threshold)
    msg2, _ = build_line_message(line2_values, threshold)
    return DefectScenario(
        name="defect_pipeline",
        description=(
            "两行各 9 字节：第 1 行 done@47 后 beat 48 即接受第 2 行"
            "（此时第 1 行正在串口发送），验证并行采新行与 18 字节缓冲上限。"
        ),
        threshold=threshold,
        main_clk=main, backup_clk=bak, line_req=req, pixels=pix,
        cts=[1] * n,
        meta={
            "line1_accept": 1, "line1_done": first_rises[7] + 2,
            "line2_accept": 48, "line2_rises": line2_rises,
            "line2_done": line2_rises[7] + 2,
            "messages": [msg1, msg2],
            "expected_tx_bytes": msg1 + msg2,
            "expected_peak_occupancy": 15,
        },
    )


def build_defect_scenario(name: str, n: int = 220,
                          threshold: Optional[int] = None) -> DefectScenario:
    key = name.lower()
    if key in ("defect_basic", "basic", "bright_basic"):
        return defect_basic(n=n, threshold=50 if threshold is None else threshold)
    if key in ("defect_invalid_255", "invalid_255", "invalid"):
        return defect_invalid_255(n=n, threshold=128 if threshold is None else threshold)
    if key in ("defect_all_below", "all_below", "no_defect", "empty"):
        return defect_all_below(n=n, threshold=128 if threshold is None else threshold)
    if key in ("defect_mask_all", "mask_all", "all_qualify"):
        return defect_mask_all(n=max(n, 260),
                              threshold=1 if threshold is None else threshold)
    if key in ("defect_stop_switch", "stop_switch", "main_stop"):
        return defect_stop_switch(n=max(n, 240),
                                 threshold=50 if threshold is None else threshold)
    if key in ("defect_cts_gated", "cts_gated", "cts"):
        return defect_cts_gated(n=max(n, 220),
                               threshold=50 if threshold is None else threshold)
    if key in ("defect_pipeline", "pipeline", "two_lines", "parallel"):
        return defect_pipeline(n=max(n, 460),
                              threshold=1 if threshold is None else threshold)
    raise KeyError(f"unknown defect scenario {name!r}")


def list_defect_scenarios() -> List[Dict[str, str]]:
    return [
        {"name": "defect_basic", "description": defect_basic().description},
        {"name": "defect_invalid_255", "description": defect_invalid_255().description},
        {"name": "defect_all_below", "description": defect_all_below().description},
        {"name": "defect_mask_all", "description": defect_mask_all().description},
        {"name": "defect_stop_switch", "description": defect_stop_switch().description},
        {"name": "defect_cts_gated", "description": defect_cts_gated().description},
        {"name": "defect_pipeline", "description": defect_pipeline().description},
    ]
