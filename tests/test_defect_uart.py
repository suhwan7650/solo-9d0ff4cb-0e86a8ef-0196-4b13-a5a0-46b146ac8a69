#!/usr/bin/env python3
"""Unit + HTTP contract tests for the continuous-scan ``/defect-uart`` service.

Run from the repository root:
    python3 -m unittest tests.test_defect_uart -v
    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import random
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from service import defect_scenarios as ds  # noqa: E402
from service.defect_analysis import analyze_defect  # noqa: E402
from service.defect_engine import DefectVerilogEngine, find_defect_iverilog  # noqa: E402
from service.defect_protocol import ProtocolError, parse_defect_payload  # noqa: E402
from service.defect_reference import (  # noqa: E402
    decode_uart,
    simulate_defect,
)
from service.server import create_server  # noqa: E402


def payload_from_scenario(sc: ds.DefectScenario, engine: str = "python") -> dict:
    return {
        "threshold": sc.threshold,
        "main_clk": sc.main_clk,
        "backup_clk": sc.backup_clk,
        "line_req": sc.line_req,
        "pixels": sc.pixels,
        "cts": sc.cts,
        "engine": engine,
    }


class ProtocolTests(unittest.TestCase):
    def test_threshold_bounds(self):
        base = {"main_clk": [0, 0], "backup_clk": [0, 0],
                "pixels": [0, 0], "cts": [1, 1]}
        for ok in (1, 128, 254):
            n = parse_defect_payload({**base, "threshold": ok})
            self.assertEqual(n.threshold, ok)
        for bad in (0, 255, 256, -1, 1.5, True, "x", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ProtocolError):
                    parse_defect_payload({**base, "threshold": bad})

    def test_required_sequences_and_lengths(self):
        with self.assertRaises(ProtocolError):
            parse_defect_payload({"threshold": 128})  # no clocks
        with self.assertRaises(ProtocolError):
            parse_defect_payload({"threshold": 128, "main_clk": [0, 0],
                                  "backup_clk": [0, 0]})  # no pixels
        # genuine length mismatches
        with self.assertRaises(ProtocolError):
            parse_defect_payload({"threshold": 128, "main_clk": [0, 0],
                                  "backup_clk": [0, 0], "pixels": [0, 0, 0],
                                  "cts": [1, 1]})
        with self.assertRaises(ProtocolError):
            parse_defect_payload({"threshold": 128, "main_clk": [0, 0],
                                  "backup_clk": [0, 0], "pixels": [0, 0],
                                  "cts": [1]})

    def test_pixel_range_and_aliases(self):
        body = {
            "thresh": 64, "main": [0, 0, 1], "backup": [0, 0, 1],
            "req": [0, 1, 0], "pixel": [0, 128, 255],
            "clear_to_send": [1, 1, 1],
        }
        n = parse_defect_payload(body)
        self.assertEqual(n.threshold, 64)
        self.assertEqual(n.pixels, [0, 128, 255])
        self.assertEqual(n.line_req, [0, 1, 0])
        self.assertEqual(n.cts, [1, 1, 1])
        with self.assertRaises(ProtocolError):
            parse_defect_payload({**body, "pixel": [0, 256, 1]})

    def test_defaults_req_cts_reset(self):
        n = parse_defect_payload({
            "threshold": 10, "main_clk": [0, 0, 0, 0],
            "backup_clk": [0, 0, 0, 0], "pixels": [1, 2, 3, 4],
        })
        self.assertEqual(n.line_req, [0, 1, 0, 0])  # default pulse at beat 1
        self.assertEqual(n.cts, [1, 1, 1, 1])      # cts defaults high
        self.assertIsNone(n.reset)
        self.assertTrue(any("line_req omitted" in w for w in n.warnings))

    def test_scenario_shortcut(self):
        n = parse_defect_payload({"scenario": "defect_basic"})
        self.assertEqual(n.scenario, "defect_basic")
        self.assertEqual(n.threshold, 50)
        self.assertEqual(len(n.main_clk), 220)
        self.assertEqual(len(n.pixels), 220)
        n2 = parse_defect_payload({"scenario": "defect_pipeline", "length": 500})
        self.assertEqual(len(n2.main_clk), 500)  # builder extends to its needs


class GoldenSemanticsTests(unittest.TestCase):
    def _sim(self, sc: ds.DefectScenario):
        return simulate_defect(
            sc.threshold, sc.main_clk, sc.backup_clk, sc.line_req,
            sc.pixels, sc.cts,
            [1 if i == 0 else 0 for i in range(len(sc.main_clk))],
        )

    def test_basic_mask_bytes_and_exact_timing(self):
        sc = ds.defect_basic(n=220)
        tr = self._sim(sc)
        # 8 shifts on main rises 3..45, done exactly at 47.
        self.assertEqual([i for i, v in enumerate(tr.shift_clk) if v and
                          (i == 0 or not tr.shift_clk[i - 1])],
                         [3, 9, 15, 21, 27, 33, 39, 45])
        self.assertEqual([i for i, v in enumerate(tr.line_done) if v], [47])
        # threshold 50 -> columns 4..7 qualify -> mask 0xF0 + 4 pixels.
        self.assertEqual(tr.tx_bytes, [0xF0, 50, 60, 70, 80])
        self.assertEqual([f["start_beat"] for f in tr.frames],
                         [48, 68, 88, 108, 128])  # 20 beats/frame, tight
        self.assertTrue(all(f["cell_consistent"] and f["stop_ok"] for f in tr.frames))
        # ready: reset beat high; acceptance at beat 1 consumes old ready=1;
        # ready goes low during acquisition and returns at the done beat.
        self.assertEqual(tr.ready[0], 1)
        self.assertEqual(tr.ready[1], 0)
        self.assertEqual(tr.ready[47], 1)
        # tx idle high before the first start.
        self.assertTrue(all(v == 1 for v in tr.tx[:48]))
        an = analyze_defect(parse_defect_payload(payload_from_scenario(sc)), tr)
        self.assertTrue(an["ok"], an["violations"])
        self.assertTrue(all(an["checks"].values()), an["checks"])

    def test_255_invalidates_whole_line_to_zero(self):
        sc = ds.defect_invalid_255()
        tr = self._sim(sc)
        self.assertEqual(tr.tx_bytes, [0x00])
        self.assertEqual(tr.lines[0].message, [0x00])
        self.assertTrue(tr.lines[0].invalid_255)
        f = tr.frames[0]
        s = f["start_beat"]
        # 0x00 frame: start + 8 zero data cells = 18 low rows; stop high.
        self.assertEqual(tr.tx[s:s + 18], [0] * 18)
        self.assertEqual(tr.tx[s + 18:s + 20], [1, 1])
        an = analyze_defect(parse_defect_payload(payload_from_scenario(sc)), tr)
        self.assertTrue(an["ok"], an["violations"])

    def test_all_below_sends_nothing_and_tx_idle(self):
        sc = ds.defect_all_below()
        tr = self._sim(sc)
        self.assertEqual(tr.tx_bytes, [])
        self.assertEqual(tr.sent_bytes, [])
        self.assertEqual(tr.lines[0].message, [])
        self.assertTrue(all(v == 1 for v in tr.tx))
        an = analyze_defect(parse_defect_payload(payload_from_scenario(sc)), tr)
        self.assertTrue(an["ok"], an["violations"])

    def test_mask_bit_order_and_threshold_equality(self):
        # bit0 = first column: pixels [1,2,4,8,16,32,64,128], thr=1 -> 0xFF.
        sc = ds.defect_mask_all(n=260)
        tr = self._sim(sc)
        self.assertEqual(tr.tx_bytes,
                         [0xFF, 1, 2, 4, 8, 16, 32, 64, 128])
        # Equality qualifies: column value == threshold is a bright spot.
        from service.defect_reference import build_line_message
        msg, info = build_line_message([10, 20, 30, 40, 50, 60, 70, 80], 80)
        self.assertEqual(msg, [0x80, 80])
        self.assertEqual(info["mask"], 0x80)

    def test_stop_switch_reuses_readline_timing(self):
        sc = ds.defect_stop_switch()
        tr = self._sim(sc)
        ln = tr.lines[0]
        self.assertEqual(ln.sources.count("main"), 3)
        self.assertEqual(ln.sources.count("backup"), 5)
        self.assertEqual(ln.accept_beat, 1)
        self.assertEqual(ln.done_beat, 40)
        self.assertEqual(ln.main_stop_beat, 21)
        self.assertEqual(ln.shift_rise_beats[:3], [3, 9, 15])
        self.assertEqual(ln.shift_rise_beats[3:], [22, 26, 30, 34, 38])
        self.assertEqual(tr.tx_bytes, [0xF0, 50, 60, 70, 80])
        an = analyze_defect(parse_defect_payload(payload_from_scenario(sc)), tr)
        self.assertTrue(an["ok"], an["violations"])

    def test_sticky_backup_continues_for_later_lines_until_reset(self):
        # Line 1 is the main_stop_high geometry (3 main pulses then freeze
        # high, stop@21, backup rises at 22+).  Line 2 is accepted at beat 41
        # (right after line 1 done@40 and while its bytes drain) with NO
        # reset: the sticky backup selector must supply all 8 line-2 pulses.
        n = 300
        sc = ds.scenarios.build_scenario("main_stop_high", n=n)
        main, backup = sc.main_clk, sc.backup_clk
        req = [0] * n
        req[1] = 1
        req[41] = 1
        pix = [0] * n
        l1 = [3, 9, 15, 22, 26, 30, 34, 38]
        for r, v in zip(l1, [10, 20, 30, 40, 50, 60, 70, 80]):
            pix[r] = v
        l2 = [42, 46, 50, 54, 58, 62, 66, 70]
        for r, v in zip(l2, [11, 22, 33, 44, 55, 66, 77, 88]):
            pix[r] = v
        rst = [1 if i == 0 else 0 for i in range(n)]
        tr = simulate_defect(50, main, backup, req, pix, [1] * n, rst)
        self.assertEqual([ln.accept_beat for ln in tr.lines], [1, 41])
        self.assertEqual(tr.lines[0].sources,
                         ["main", "main", "main"] + ["backup"] * 5)
        self.assertEqual(tr.lines[0].done_beat, 40)
        self.assertEqual(tr.lines[1].sources, ["backup"] * 8)
        self.assertEqual(tr.lines[1].shift_rise_beats, l2)
        self.assertEqual(tr.lines[1].done_beat, 72)
        self.assertEqual(tr.tx_bytes,
                         [0xF0, 50, 60, 70, 80, 0xF0, 55, 66, 77, 88])
        norm = parse_defect_payload({
            "threshold": 50, "main_clk": main, "backup_clk": backup,
            "line_req": req, "pixels": pix, "cts": [1] * n, "reset": rst,
        })
        an = analyze_defect(norm, tr)
        self.assertTrue(an["ok"], an["violations"])

    def test_pipeline_parallel_acquisition_and_buffer_cap(self):
        sc = ds.defect_pipeline()
        tr = self._sim(sc)
        self.assertEqual(len(tr.lines), 2)
        self.assertEqual((tr.lines[0].accept_beat, tr.lines[0].done_beat), (1, 47))
        self.assertEqual((tr.lines[1].accept_beat, tr.lines[1].done_beat), (48, 95))
        # Second line is accepted while line 1's UART frames are transmitting:
        # at beat 48 the ready register from beat 47 is high (cnt == 9).
        self.assertEqual(tr.ready[47], 1)
        self.assertEqual(tr.ready[48], 0)  # now acquiring line 2
        self.assertLessEqual(tr.peak_occupancy, 18)
        self.assertEqual(tr.buffer_count[95], 15)  # 9 queued + 9 pushed - 3 drained
        self.assertEqual(tr.tx_bytes,
                         tr.lines[0].message + tr.lines[1].message)
        self.assertEqual(len(tr.tx_bytes), 18)
        an = analyze_defect(parse_defect_payload(payload_from_scenario(sc)), tr)
        self.assertTrue(an["ok"], an["violations"])

    def test_cts_gates_start_and_ignores_mid_frame_low(self):
        sc = ds.defect_cts_gated()
        tr = self._sim(sc)
        self.assertEqual(tr.frames[0]["start_beat"], 70)
        self.assertTrue(all(f["start_beat"] >= 70 for f in tr.frames))
        self.assertEqual(tr.tx_bytes, [0xF0, 50, 60, 70, 80])

        # CTS high only at the launch beat then low for the whole frame:
        # the frame must still complete with the correct byte.
        n = 200
        base = ds.defect_basic(n=n)
        cts = [0] * n
        cts[48] = 1
        for i in range(61, n):
            cts[i] = 1
        tr2 = simulate_defect(50, base.main_clk, base.backup_clk, base.line_req,
                              base.pixels, cts,
                              [1 if i == 0 else 0 for i in range(n)])
        self.assertEqual(tr2.frames[0]["start_beat"], 48)
        self.assertTrue(all(f["cell_consistent"] for f in tr2.frames))
        self.assertEqual(tr2.tx_bytes, [0xF0, 50, 60, 70, 80])

    def test_mid_stream_reset_clears_everything_and_restores_main(self):
        # One line report (5 bytes) is queued at beat 47 and UART starts at
        # 48.  Reset at beat 90 aborts the stream and clears the buffer.
        n = 320
        sc = ds.defect_basic(n=220)
        main = sc.main_clk + [0] * (n - 220)
        backup = sc.backup_clk + [0] * (n - 220)
        req = sc.line_req + [0] * (n - 220)
        pix = sc.pixels + [0] * (n - 220)
        cts = [1] * n
        rst = [0] * n
        rst[0] = 1
        rst[90] = 1
        tr = simulate_defect(50, main, backup, req, pix, cts, rst)
        # Reset beat outputs are the idle/reset state.
        self.assertEqual((tr.ready[90], tr.tx[90], tr.shift_clk[90], tr.line_done[90]),
                         (1, 1, 0, 0))
        self.assertEqual(tr.buffer_count[90], 0)
        # Frames completed before the reset survive in the decoded stream;
        # the frame in progress at beat 90 (started 88, rows 88..107) is
        # aborted by reset and is excluded by the reset-aware decoder.
        # Frame starts before 90: 48 (byte F0, done 67), 68 (byte 32, done 87),
        # 88 (byte 3C, aborted at reset beat 90).
        self.assertEqual(tr.tx_bytes, [0xF0, 0x32])
        self.assertEqual(
            [e["byte"] for e in tr.events if e.get("type") == "uart_frame_done"],
            [0xF0, 0x32],
        )
        self.assertTrue(any("aborted by reset" in w for w in tr.decode_warnings))
        # After reset, a fresh request at beat 120 starts a new line driven
        # by the main clock again (selector restored).
        n2 = 400  # 9-byte report from done@167 needs frames through beat 347
        req2 = [0] * n2
        req2[120] = 1
        main2 = ds.scenarios.clock_wave(n2, half=3)
        backup2 = ds.scenarios.clock_wave(n2, half=2, phase=1)
        # Put qualifying pixels on the post-120 main rises.
        rises = ds.scenarios.rising_edges(main2)
        post = [r for r in rises if r > 120][:8]
        self.assertEqual(post[0], 123)
        self.assertEqual(post[-1], 165)
        pix2 = [0] * n2
        vals = [100] * 8
        for r, v in zip(post, vals):
            pix2[r] = v
        rst2 = [1 if i == 0 else 0 for i in range(n2)]
        tr2 = simulate_defect(50, main2, backup2, req2, pix2, [1] * n2, rst2)
        self.assertEqual(len(tr2.lines), 1)
        self.assertEqual(tr2.lines[0].accept_beat, 120)
        self.assertEqual(tr2.lines[0].done_beat, 167)
        self.assertEqual(tr2.lines[0].sources, ["main"] * 8)
        self.assertEqual(tr2.tx_bytes, [0xFF] + [100] * 8)

    def test_decode_uart_roundtrip_and_truncation(self):
        tx = [1] * 40
        # craft a 0xA5 frame starting at 10: bits LSB-first of 0xA5=10100101
        byte = 0xA5
        cells = [0] + [(byte >> k) & 1 for k in range(8)] + [1]
        for bit, lvl in enumerate(cells):
            for half in range(2):
                tx[10 + 2 * bit + half] = lvl
        out, frames, warn = decode_uart(tx)
        self.assertEqual(out, [0xA5])
        self.assertEqual(frames[0]["start_beat"], 10)
        self.assertEqual(warn, [])
        # Truncated frame at the tail -> no byte, warning recorded.
        tx_short = [1] * 30
        tx_short[20] = 0  # start first beat but only 10 rows remain
        out2, frames2, warn2 = decode_uart(tx_short)
        self.assertEqual(out2, [])
        self.assertTrue(warn2)


class HttpDefectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server("127.0.0.1", 0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _post(self, payload, path="/defect-uart"):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data,
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def test_get_console_and_example_routes(self):
        with urllib.request.urlopen(self.base + "/defect", timeout=10) as r:
            html = r.read().decode("utf-8")
            self.assertEqual(r.status, 200)
            self.assertIn("/defect-uart", html)
            self.assertIn("defect_uart.v", html)
        with urllib.request.urlopen(self.base + "/defect-examples", timeout=10) as r:
            data = json.loads(r.read())
            names = [s["name"] for s in data["scenarios"]]
            self.assertIn("defect_pipeline", names)
        with urllib.request.urlopen(self.base + "/defect-examples/defect_basic", timeout=10) as r:
            ex = json.loads(r.read())
            self.assertEqual(ex["threshold"], 50)
            self.assertEqual(len(ex["pixels"]), len(ex["main_clk"]))

    def test_post_raw_basic_python_contract(self):
        sc = ds.defect_basic(n=200)
        status, resp = self._post(payload_from_scenario(sc, engine="python"))
        self.assertEqual(status, 200)
        self.assertEqual(resp["module"], "defect_uart")
        self.assertEqual(resp["engine"], "python-reference")
        self.assertEqual(resp["threshold"], 50)
        n = 200
        for key in ("ready", "shift_clk", "line_done", "tx"):
            self.assertEqual(len(resp[key]), n)
            self.assertTrue(all(v in (0, 1) for v in resp[key]))
        self.assertEqual(resp["tx_bytes"], [0xF0, 50, 60, 70, 80])
        self.assertEqual(resp["tx_bytes_hex"], ["f0", "32", "3c", "46", "50"])
        self.assertTrue(resp["ok"], msg=json.dumps(resp["analysis"]["violations"],
                                                  ensure_ascii=False))
        self.assertTrue(all(resp["analysis"]["checks"].values()))
        # Echoed input columns are present and aligned.
        self.assertEqual(len(resp["pixels"]), n)
        self.assertEqual(len(resp["cts"]), n)
        self.assertEqual(resp["reset"][0], 1)

    def test_post_scenario_shortcut_and_alias_route(self):
        status, resp = self._post({"scenario": "defect_invalid_255", "engine": "python"},
                                   path="/defect_uart")
        self.assertEqual(status, 200)
        self.assertEqual(resp["tx_bytes"], [0])
        self.assertTrue(resp["ok"], resp["analysis"]["violations"])

    def test_post_validation_errors_400(self):
        for bad in (
            {"threshold": 0, "main_clk": [0, 0], "backup_clk": [0, 0],
             "pixels": [0, 0], "cts": [1, 1]},
            {"threshold": 255, "main_clk": [0, 0], "backup_clk": [0, 0],
             "pixels": [0, 0], "cts": [1, 1]},
            {"threshold": 128, "main_clk": [0, 2], "backup_clk": [0, 0],
             "pixels": [0, 0], "cts": [1, 1]},
        ):
            with self.subTest(bad=bad["threshold"] if "threshold" in bad else bad):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    self._post(bad)
                self.assertEqual(cm.exception.code, 400)

    def test_read_line_endpoint_still_served_by_same_server(self):
        sc = ds.scenarios.build_scenario("normal_main", n=160)
        status, resp = self._post({
            "main_clk": sc.main_clk, "backup_clk": sc.backup_clk,
            "read_req": sc.read_req, "engine": "python",
        }, path="/read-line")
        self.assertEqual(status, 200)
        self.assertEqual(resp["module"], "read_line")
        self.assertTrue(resp["ok"], resp["analysis"]["violations"])


@unittest.skipUnless(
    find_defect_iverilog()[0] and find_defect_iverilog()[1],
    "Icarus Verilog not available; defect RTL equivalence runs in "
    "tests/verify_defect_equiv.py / Docker verify profile",
)
class VerilogBackendTests(unittest.TestCase):
    def test_verilog_engine_matches_python_on_golden_and_random(self):
        ivl = DefectVerilogEngine()
        ivl._ensure_compiled()
        sc = ds.defect_pipeline()
        norm = parse_defect_payload(payload_from_scenario(sc, engine="verilog"))
        trace = ivl.run(norm)
        self.assertFalse(
            [e for e in trace.events if e.get("type") == "engine_mismatch"],
            [e for e in trace.events if e.get("type") == "engine_mismatch"],
        )
        self.assertEqual(trace.tx_bytes, sc.meta["expected_tx_bytes"])

        rng = random.Random(777)
        from service import scenarios as scn

        def random_vec():
            n = rng.randint(120, 320)
            main = scn.clock_wave(n, half=rng.choice([2, 3, 4]), phase=rng.randint(0, 2))
            bak = scn.clock_wave(n, half=rng.choice([2, 3, 4]), phase=rng.randint(0, 3))
            if rng.random() < 0.8:
                edges = scn.rising_edges(main) + scn.falling_edges(main)
                edges = [e for e in edges if e < n - 30]
                if edges:
                    main = scn.freeze(main, rng.choice(edges))
            req = [0] * n
            for b in rng.sample(range(2, n - 40), rng.randint(1, 3)):
                req[b] = 1
            pixels = [rng.randint(0, 255) for _ in range(n)]
            cts = [1] * n
            if rng.random() < 0.5:
                for _ in range(rng.randint(1, 4)):
                    s0 = rng.randrange(n)
                    for i in range(s0, min(n, s0 + rng.randint(1, 25))):
                        cts[i] = 0
            rst = [1 if i == 0 else 0 for i in range(n)]
            if rng.random() < 0.3:
                rb = rng.randint(40, n - 40)
                for i in range(rb, min(n, rb + 2)):
                    rst[i] = 1
            return {"threshold": rng.randint(1, 254), "main_clk": main,
                    "backup_clk": bak, "line_req": req, "pixels": pixels,
                    "cts": cts, "reset": rst}

        for t in range(12):
            vec = random_vec()
            n = parse_defect_payload({**vec, "engine": "verilog"})
            tr = ivl.run(n)
            mm = [e for e in tr.events if e.get("type") == "engine_mismatch"]
            self.assertFalse(mm, msg=f"random #{t}: {mm}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
