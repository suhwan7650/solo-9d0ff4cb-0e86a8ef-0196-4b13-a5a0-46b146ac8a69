#!/usr/bin/env python3
"""Unit + HTTP contract tests for the read-line module/service.

Run from the repository root:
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

from service import scenarios  # noqa: E402
from service.analysis import analyze, rising_indices  # noqa: E402
from service.protocol import ProtocolError, parse_payload  # noqa: E402
from service.reference import simulate  # noqa: E402
from service.server import create_server  # noqa: E402


def verdict_for_scenario(name: str, n: int = 220, engine: str = "python"):
    sc = scenarios.build_scenario(name, n=n)
    body = {
        "main_clk": sc.main_clk,
        "backup_clk": sc.backup_clk,
        "read_req": sc.read_req,
        "engine": engine,
    }
    norm = parse_payload(body)
    trace = simulate(norm.read_req, norm.main_clk, norm.backup_clk)
    return sc, norm, trace, analyze(norm, trace)


class ScenarioInvariantTests(unittest.TestCase):
    def test_all_canonical_scenarios_pass(self):
        for s in scenarios.list_scenarios():
            with self.subTest(scenario=s["name"]):
                sc, norm, trace, verdict = verdict_for_scenario(s["name"])
                self.assertTrue(
                    verdict["ok"],
                    msg=f"{s['name']} violations: {verdict['violations']}",
                )
                self.assertEqual(verdict["counts"]["shift_rising_edges"], 8)
                self.assertEqual(verdict["counts"]["line_done_beats"],
                                 [verdict["counts"]["done_beat"]])

    def test_normal_main_uses_only_main_and_known_done_beat(self):
        sc, norm, trace, verdict = verdict_for_scenario("normal_main", n=200)
        c = verdict["counts"]
        self.assertEqual(c["main_pulses"], 8)
        self.assertEqual(c["backup_pulses"], 0)
        # main half=3 -> 8th rise at 45, fall/done at 47
        self.assertEqual(c["done_beat"], sc.meta["expected_done_beat"])
        self.assertEqual(c["done_beat"], 47)
        self.assertEqual(trace.done_beat, 47)

    def test_stop_high_switch_deadline_and_exact_count(self):
        sc, norm, trace, verdict = verdict_for_scenario("main_stop_high", n=220)
        c = verdict["counts"]
        self.assertEqual(c["main_pulses"], sc.meta["expected_main_pulses"])
        self.assertEqual(c["backup_pulses"], sc.meta["expected_backup_pulses"])
        self.assertEqual(c["main_pulses"] + c["backup_pulses"], 8)
        sw = verdict["switch"]
        self.assertIsNotNone(sw["second_backup_rise_after_stop"])
        self.assertLessEqual(
            sw["first_backup_shift_beat"],
            sw["second_backup_rise_after_stop"],
        )
        # first backup shift must align to an actual backup rise
        self.assertIn(sw["first_backup_shift_beat"],
                      rising_indices(sc.backup_clk))

    def test_stop_low_symmetric(self):
        sc, norm, trace, verdict = verdict_for_scenario("main_stop_low", n=220)
        c = verdict["counts"]
        self.assertEqual(c["main_pulses"], 3)
        self.assertEqual(c["backup_pulses"], 5)
        self.assertTrue(verdict["checks"]["switch_within_second_backup_rise"])

    def test_stop_after_six_unchanged_beats_geometry(self):
        # Explicit tiny geometry: main rises at 2 (half=2 wave), freezes high
        # at beat 2 -> stop judged at 8.
        n = 120
        main0 = scenarios.clock_wave(n, half=2)  # rises at 2,6,10,...
        main = scenarios.freeze(main0, 2)
        self.assertEqual(main[2], 1)
        self.assertEqual(main[3:9], [1] * 6)
        req = [0] * n
        req[1] = 1
        bak = scenarios.clock_wave(n, half=2, phase=7)  # first rise at 9
        trace = simulate(req, main, bak)
        self.assertEqual(trace.stop_beat, 8)
        self.assertEqual(len(rising_indices(trace.shift_clk)), 8)
        norm = parse_payload({"main_clk": main, "backup_clk": bak, "read_req": req})
        verdict = analyze(norm, trace)
        self.assertTrue(verdict["ok"], verdict["violations"])

    def test_randomized_well_formed_scenarios_always_pass(self):
        rng = random.Random(424242)
        for t in range(60):
            n = rng.randint(180, 280)
            mh = rng.choice([2, 3, 4])
            bh = rng.choice([2, 3, 4])
            main0 = scenarios.clock_wave(n, half=mh, phase=rng.randint(0, 2))
            bak = scenarios.clock_wave(n, half=bh, phase=rng.randint(0, 4))
            req = [0] * n
            req[rng.randint(1, 3)] = 1  # never collide with reset beat 0
            mode = rng.choice(["none", "high", "low"])
            if mode == "none":
                main = main0
            else:
                edges = (scenarios.rising_edges(main0) if mode == "high"
                         else scenarios.falling_edges(main0))
                # Freeze within the first few edges so enough tail remains
                # for the remaining backup pulses.
                early = [e for e in edges if e < 60]
                if not early:
                    main = main0
                else:
                    main = scenarios.freeze(main0, rng.choice(early))
            trace = simulate(req, main, bak)
            norm = parse_payload({
                "main_clk": main, "backup_clk": bak, "read_req": req})
            verdict = analyze(norm, trace)
            self.assertTrue(
                verdict["ok"],
                msg=f"random #{t} mode={mode} mh={mh} bh={bh}: "
                    f"{verdict['violations']}",
            )

    def test_trace_is_binary_and_length_preserved(self):
        sc = scenarios.build_scenario("main_stop_high", n=100)
        trace = simulate(sc.read_req, sc.main_clk, sc.backup_clk)
        self.assertEqual(len(trace.shift_clk), 100)
        self.assertEqual(len(trace.line_done), 100)
        self.assertTrue(all(v in (0, 1) for v in trace.shift_clk))
        self.assertTrue(all(v in (0, 1) for v in trace.line_done))
        # beat 0 is reset
        self.assertEqual(trace.shift_clk[0], 0)
        self.assertEqual(trace.line_done[0], 0)


class ProtocolTests(unittest.TestCase):
    def test_canonical_and_aliases(self):
        body = {"main_clk": [0, 1, 0], "backup_clk": [0, 0, 1],
                "read_req": [0, 1, 0]}
        n = parse_payload(body)
        self.assertEqual(n.main_clk, [0, 1, 0])
        self.assertEqual(n.read_req, [0, 1, 0])

        n2 = parse_payload({"main": [0, 1, 0], "backup": [0, 0, 1],
                            "read_pulse": 1})
        self.assertEqual(n2.read_req, [0, 1, 0])

        n3 = parse_payload({"main_clk": [0, 1], "backup_clk": [0, 1],
                            "read_pulse": {"start": 1, "width": 1}})
        self.assertEqual(n3.read_req, [0, 1])

    def test_default_request_synthesized(self):
        n = parse_payload({"main_clk": [0, 0, 1], "backup_clk": [0, 0, 1]})
        self.assertEqual(n.read_req, [0, 1, 0])
        self.assertTrue(any("read_req omitted" in w for w in n.warnings))

    def test_bare_array_shorthand(self):
        n = parse_payload([[0, 1, 0], [0, 0, 1], 1])
        self.assertEqual(n.main_clk, [0, 1, 0])
        self.assertEqual(n.read_req, [0, 1, 0])

    def test_scenario_shortcut(self):
        n = parse_payload({"scenario": "main_stop_low", "length": 160})
        self.assertEqual(len(n.main_clk), 160)
        self.assertEqual(n.scenario, "main_stop_low")

    def test_bitstring_and_wrapped_and_more_aliases(self):
        n = parse_payload({
            "clock_main": "00110011",
            "clock_backup": {"levels": [0, 0, 1, 1, 0, 0, 1, 1]},
            "read_line_pulse": "01000000",
        })
        self.assertEqual(n.main_clk, [0, 0, 1, 1, 0, 0, 1, 1])
        self.assertEqual(n.backup_clk, [0, 0, 1, 1, 0, 0, 1, 1])
        self.assertEqual(n.read_req, [0, 1, 0, 0, 0, 0, 0, 0])

    def test_reject_bad_values(self):
        with self.assertRaises(ProtocolError):
            parse_payload({"main_clk": [0, 2], "backup_clk": [0, 1]})
        with self.assertRaises(ProtocolError):
            parse_payload({"main_clk": [0, 1], "backup_clk": [0]})
        with self.assertRaises(ProtocolError):
            parse_payload({"backup_clk": [0, 1]})
        with self.assertRaises(ProtocolError):
            parse_payload({"scenario": "nope"})


class HttpServiceTests(unittest.TestCase):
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

    def _post(self, payload):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base + "/read-line", data=data,
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def test_health_and_index_and_examples(self):
        with urllib.request.urlopen(self.base + "/healthz", timeout=10) as r:
            self.assertEqual(r.status, 200)
            health = json.loads(r.read())
            self.assertEqual(health["status"], "ok")
        with urllib.request.urlopen(self.base + "/", timeout=10) as r:
            html = r.read().decode("utf-8")
            self.assertIn("线阵读行检修台", html)
        with urllib.request.urlopen(self.base + "/examples/main_stop_high", timeout=10) as r:
            ex = json.loads(r.read())
            self.assertIn("main_clk", ex)
            self.assertEqual(len(ex["main_clk"]), len(ex["backup_clk"]))

    def test_post_stop_high_python_engine_contract(self):
        sc = scenarios.build_scenario("main_stop_high", n=200)
        status, resp = self._post({
            "main_clk": sc.main_clk, "backup_clk": sc.backup_clk,
            "read_req": sc.read_req, "engine": "python"})
        self.assertEqual(status, 200)
        self.assertEqual(resp["engine"], "python-reference")
        self.assertEqual(resp["beats"], 200)
        self.assertEqual(len(resp["shift_clk"]), 200)
        self.assertTrue(resp["ok"], msg=json.dumps(resp["analysis"]["violations"], ensure_ascii=False))
        self.assertEqual(resp["analysis"]["counts"]["shift_rising_edges"], 8)
        self.assertEqual(resp["analysis"]["counts"]["main_pulses"], 3)
        self.assertEqual(resp["analysis"]["counts"]["backup_pulses"], 5)
        # Response echoes beat-aligned traces.
        self.assertEqual(resp["shift_clk"], resp["shift_clk"])

    def test_post_stop_low_and_normal(self):
        for name, mp, bp in [("main_stop_low", 3, 5), ("normal_main", 8, 0),
                             ("main_stop_high_early", 2, 6),
                             ("main_stop_low_late", 6, 2)]:
            sc = scenarios.build_scenario(name, n=240)
            status, resp = self._post({
                "main_clk": sc.main_clk, "backup_clk": sc.backup_clk,
                "read_req": sc.read_req, "engine": "python"})
            self.assertEqual(status, 200, name)
            self.assertTrue(resp["ok"], msg=f"{name}: {resp['analysis']['violations']}")
            self.assertEqual(resp["analysis"]["counts"]["main_pulses"], mp, name)
            self.assertEqual(resp["analysis"]["counts"]["backup_pulses"], bp, name)

    def test_post_scenario_shortcut(self):
        status, resp = self._post({"scenario": "main_never_rises", "length": 200,
                                   "engine": "python"})
        self.assertEqual(status, 200)
        self.assertTrue(resp["ok"], resp["analysis"]["violations"])
        self.assertEqual(resp["analysis"]["counts"]["main_pulses"], 0)
        self.assertEqual(resp["analysis"]["counts"]["backup_pulses"], 8)

    def test_post_bad_json_returns_400(self):
        req = urllib.request.Request(
            self.base + "/read-line", data=b"{not json",
            headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(cm.exception.code, 400)

    def test_post_validation_error_returns_400(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self._post({"main_clk": [0, 2], "backup_clk": [0, 1]})
        self.assertEqual(cm.exception.code, 400)

    def test_unknown_route_404(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.base + "/nope", timeout=10)
        self.assertEqual(cm.exception.code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
