# -*- coding: utf-8 -*-
"""R935：两段式 shadow v2 的零膨胀、率/量分解与护栏测试。"""
import copy
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
for p in (ROOT, SCRIPTS):
    if p not in sys.path:
        sys.path.insert(0, p)

import build_token_engagement_aligned_v2 as v2


def _prereg():
    with open(os.path.join(SCRIPTS, "token_engagement_aligned_v2_prereg.json"),
              encoding="utf-8") as f:
        return json.load(f)


def _rec(token, views, cid, bucket="00-02", lang="en"):
    return {"content_id": cid, "token": token, "bucket": bucket, "lang": lang,
            "views": views, "published_at": "2026-12-20T00:00:00+00:00",
            "observed_at": "2026-12-22T00:00:00+00:00", "age_hours": 48.0}


class TestR935TwoPartShadow(unittest.TestCase):
    def test_zero_heavy_layer_can_still_be_stable(self):
        prereg = _prereg()
        recs = []
        for t in ("A", "B", "C", "D", "E"):
            for i in range(4):
                recs.append(_rec(t, 100 if i == 0 else 0, "%s-%d" % (t, i)))
        out = v2.build_shadow_v2(recs, prereg, generated_at="fixed", prereg_sha256="x")
        self.assertEqual(out["sample"]["reference_levels"].get("layer"), 20)
        self.assertAlmostEqual(out["tokens"]["A"]["aligned_score"], 1.0)
        self.assertAlmostEqual(out["guards"]["values"]["coverage"], 1.0)

    def test_positive_rate_and_positive_magnitude_are_separate(self):
        prereg = _prereg()
        recs = []
        for i in range(4):
            recs.append(_rec("A", 100, "a%d" % i))
        for t in ("B", "C", "D", "E"):
            for i in range(4):
                recs.append(_rec(t, 100 if i == 0 else 0, "%s-%d" % (t, i)))
        out = v2.build_shadow_v2(recs, prereg, generated_at="fixed", prereg_sha256="x")
        self.assertGreater(out["tokens"]["A"]["rate_ratio"],
                           out["tokens"]["B"]["rate_ratio"])
        self.assertGreater(out["tokens"]["A"]["aligned_score"],
                           out["tokens"]["B"]["aligned_score"])

    def test_all_zero_token_is_shrunk_but_not_erased(self):
        prereg = _prereg()
        recs = []
        for i in range(4):
            recs.append(_rec("Z", 0, "z%d" % i))
        for t in ("A", "B", "C", "D"):
            for i in range(4):
                recs.append(_rec(t, 100, "%s-%d" % (t, i)))
        out = v2.build_shadow_v2(recs, prereg, generated_at="fixed", prereg_sha256="x")
        self.assertEqual(out["tokens"]["Z"]["positive_n"], 0)
        self.assertAlmostEqual(out["tokens"]["Z"]["aligned_score"], 0.5)

    def test_sparse_layer_falls_back_and_coverage_guard_fails(self):
        prereg = _prereg()
        recs = [_rec("A", 10, "a"), _rec("B", 0, "b")]
        out = v2.build_shadow_v2(recs, prereg, generated_at="fixed", prereg_sha256="x")
        self.assertEqual(out["sample"]["reference_levels"].get("unavailable"), 2)
        self.assertFalse(out["guards"]["checks"]["coverage"])
        self.assertFalse(out["guards"]["pass"])

    def test_build_is_deterministic_and_shadow_only(self):
        prereg = _prereg()
        recs = [_rec("A", 10, "a"), _rec("B", 20, "b")]
        a = v2.build_shadow_v2(recs, prereg, generated_at="fixed",
                               input_meta={"x": 1}, prereg_sha256="abc")
        b = v2.build_shadow_v2(copy.deepcopy(recs), copy.deepcopy(prereg),
                               generated_at="fixed", input_meta={"x": 1},
                               prereg_sha256="abc")
        self.assertEqual(a, b)
        self.assertEqual(a["prereg_sha256"], "abc")
        self.assertFalse(a["production_consumed"])

    def test_prereg_requires_future_confirmation(self):
        p = _prereg()
        self.assertEqual(p["algorithm"], "R935-v1")
        self.assertGreaterEqual(p["confirmation_from_date"], "2026-12-14")
        self.assertFalse(p["production_consumed"])


if __name__ == "__main__":
    unittest.main()
