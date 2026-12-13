# -*- coding: utf-8 -*-
"""R936：小时桶留一币参考（LOO）shadow v3 测试。"""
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

import build_token_engagement_aligned_v3 as v3


def _prereg():
    with open(os.path.join(SCRIPTS, "token_engagement_aligned_v3_prereg.json"),
              encoding="utf-8") as f:
        return json.load(f)


def _rec(token, views, cid, bucket="00-02", lang="en"):
    return {"content_id": cid, "token": token, "bucket": bucket, "lang": lang,
            "views": views, "published_at": "2026-12-20T00:00:00+00:00",
            "observed_at": "2026-12-22T00:00:00+00:00", "age_hours": 48.0}


class TestR936LooShadow(unittest.TestCase):
    def test_loo_excludes_the_token_itself(self):
        group = [_rec("A", 100, "a%d" % i) for i in range(10)]
        group += [_rec("B", 20, "b%d" % i) for i in range(10)]
        stats = v3._loo_stats(group, "A", 10, 2, 0.35)
        self.assertEqual(stats["n"], 10)
        self.assertAlmostEqual(stats["positive_rate"], 1.0)
        self.assertAlmostEqual(stats["positive_median"], 20.0)

    def test_dominant_token_can_use_loo_reference(self):
        prereg = _prereg()
        recs = []
        # A 在桶内占 50%，但计算 A 时排除自身；其余币足够形成稳定参考。
        for i in range(20):
            recs.append(_rec("A", 100, "a%d" % i))
        for t in ("B", "C", "D", "E"):
            for i in range(5):
                recs.append(_rec(t, 20, "%s-%d" % (t, i)))
        out = v3.build_shadow_v3(recs, prereg, generated_at="fixed", prereg_sha256="x")
        self.assertGreater(out["tokens"]["A"]["reference_levels"].get("bucket_loo", 0), 0)
        self.assertAlmostEqual(out["tokens"]["A"]["coverage"], 1.0)

    def test_other_token_dominance_falls_back_to_global_loo(self):
        prereg = _prereg()
        recs = []
        for i in range(20):
            recs.append(_rec("A", 100, "a%d" % i))
        for i in range(20):
            recs.append(_rec("B", 20, "b%d" % i))
        # 另一个桶把 A 的全局占比压到 35% 以下，B 在 00-02 的桶参考被 A 主导。
        for t in ("C", "D", "E", "F"):
            for i in range(10):
                recs.append(_rec(t, 50, "%s-%d" % (t, i), bucket="14-17"))
        out = v3.build_shadow_v3(recs, prereg, generated_at="fixed", prereg_sha256="x")
        self.assertGreater(out["tokens"]["B"]["reference_levels"].get("global_loo", 0), 0)

    def test_build_is_deterministic_and_shadow_only(self):
        prereg = _prereg()
        recs = [_rec("A", 10, "a"), _rec("B", 20, "b")]
        a = v3.build_shadow_v3(recs, prereg, generated_at="fixed",
                               input_meta={"x": 1}, prereg_sha256="abc")
        b = v3.build_shadow_v3(copy.deepcopy(recs), copy.deepcopy(prereg),
                               generated_at="fixed", input_meta={"x": 1},
                               prereg_sha256="abc")
        self.assertEqual(a, b)
        self.assertFalse(a["production_consumed"])

    def test_prereg_is_future_and_shadow(self):
        p = _prereg()
        self.assertEqual(p["reference"], "utc_bucket_leave_one_token_out")
        self.assertGreaterEqual(p["confirmation_from_date"], "2026-12-14")
        self.assertFalse(p["production_consumed"])


if __name__ == "__main__":
    unittest.main()
