"""Numerical regression tests for the short-line screening model."""
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fluxscope"))
import coupling


class CouplingTests(unittest.TestCase):
    def setUp(self):
        self.a = dict(points=[(0, 0), (50, 0)], width=1)
        self.b = dict(points=[(0, 1.3), (50, 1.3)], width=1)

    def estimate(self, frequency=100_000, victim=None):
        return coupling.estimate_pair(self.a, victim or self.b, 1.6, 3, frequency, .01, 1, 50)

    def test_parallel_reference(self):
        r = self.estimate()
        self.assertAlmostEqual(r["mutual_l"]*1e9, 9.351074932, places=5)
        self.assertAlmostEqual(r["mutual_c"]*1e12, 1.47061734, places=5)
        self.assertAlmostEqual(r["magnetic"]*1e6, 58.75454, places=4)
        self.assertAlmostEqual(r["electric"]*1e6, 46.20081, places=4)

    def test_reversal_and_frequency(self):
        a = self.estimate()
        b = self.estimate(1_000_000)
        c = self.estimate(victim=dict(self.b, points=list(reversed(self.b["points"]))))
        self.assertAlmostEqual(a["mutual_l"], -c["mutual_l"], places=15)
        self.assertAlmostEqual(a["mutual_c"], c["mutual_c"], places=20)
        self.assertAlmostEqual(b["magnetic"]/a["magnetic"], 10)
        self.assertEqual(self.estimate(0)["magnetic"], 0)
        self.assertEqual(self.estimate(0)["electric"], 0)

    def test_narrow_spacing_and_segmentation(self):
        b = dict(points=[(0, .25), (50, .25)], width=.1)
        a = dict(self.a, width=.1)
        r = coupling.estimate_pair(a, b, 1.6, 3, 100_000, .01, 1, 50)
        split = dict(b, points=[(0, .25), (25, .25), (50, .25)])
        s = coupling.estimate_pair(a, split, 1.6, 3, 100_000, .01, 1, 50)
        self.assertAlmostEqual(r["mutual_l"]*1e9, 24.94316, places=3)
        self.assertAlmostEqual(r["mutual_l"], s["mutual_l"], places=14)
        self.assertAlmostEqual(r["mutual_c"], s["mutual_c"], places=18)

    def test_disconnected_chains_and_reference_exclusion(self):
        def track(net, points):
            return dict(kind="track", net=net, layer="B.Cu", width=.5, points=points)
        selection = dict(net="SRC", context=[
            track("SRC", [(0, 0), (1, 0)]), track("GND", [(0, 1), (1, 1)]),
            track("V", [(0, 2), (1, 2)]), track("V", [(1, 2), (2, 2)]),
            track("V", [(5, 2), (6, 2)])])
        routes = coupling.victim_routes(selection)
        self.assertEqual(len(routes), 2)
        self.assertEqual(sorted(len(r["points"]) for r in routes), [2, 3])


if __name__ == "__main__":
    unittest.main()
