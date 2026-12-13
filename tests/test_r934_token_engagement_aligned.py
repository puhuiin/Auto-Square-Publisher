# -*- coding: utf-8 -*-
"""R934：时段对齐 shadow 的算法、回退与护栏测试（不触碰生产基线）。"""
import copy
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
for p in (ROOT, SCRIPTS):
    if p not in sys.path:
        sys.path.insert(0, p)

import build_token_engagement_aligned as aligned


def _prereg():
    with open(os.path.join(SCRIPTS, "token_engagement_aligned_prereg.json"),
              encoding="utf-8") as f:
        return json.load(f)


def _rec(token, bucket, lang, views, cid=None, day="2026-12-20"):
    return {"content_id": cid or "%s-%s-%s-%s" % (token, bucket, lang, views),
            "token": token, "bucket": bucket, "lang": lang, "views": views,
            "published_at": day + "T00:00:00+00:00",
            "observed_at": day + "T02:00:00+00:00", "age_hours": 48.0}


class TestR934AlignedAlgorithm(unittest.TestCase):
    def test_rank_one_is_highest_score(self):
        ranks = aligned._average_ranks({"low": 1, "high": 9, "mid": 5})
        self.assertEqual(ranks, {"high": 1.0, "mid": 2.0, "low": 3.0})

    def test_bucket_effect_is_removed(self):
        prereg = _prereg()
        recs = []
        # 高窗：A + 4 个陪衬币；低窗：B + 同组陪衬币。每层 5 币各 20%，无主导。
        for i in range(4):
            recs.append(_rec("A", "00-02", "en", 100, "a%d" % i))
            recs.append(_rec("B", "14-17", "en", 10, "b%d" % i))
            for t in ("C", "D", "E", "F"):
                recs.append(_rec(t, "00-02", "en", 100, "%s-h%d" % (t, i)))
                recs.append(_rec(t, "14-17", "en", 10, "%s-l%d" % (t, i)))
        out = aligned.build_shadow(recs, prereg, generated_at="fixed")
        self.assertGreater(out["tokens"]["A"]["old_median_views"],
                           out["tokens"]["B"]["old_median_views"])
        self.assertAlmostEqual(out["tokens"]["A"]["aligned_score"], 1.0)
        self.assertAlmostEqual(out["tokens"]["B"]["aligned_score"], 1.0)

    def test_within_layer_order_is_preserved(self):
        prereg = _prereg()
        recs = []
        for i in range(4):
            recs.append(_rec("A", "00-02", "en", 150 if i < 2 else 250, "a%d" % i))
            recs.append(_rec("B", "00-02", "en", 80 if i < 2 else 120, "b%d" % i))
            for t in ("C", "D", "E"):
                recs.append(_rec(t, "00-02", "en", 100, "%s-%d" % (t, i)))
        out = aligned.build_shadow(recs, prereg, generated_at="fixed")
        self.assertGreater(out["tokens"]["A"]["aligned_score"],
                           out["tokens"]["B"]["aligned_score"])

    def test_sparse_token_is_shrunk_toward_one(self):
        prereg = _prereg()
        recs = [_rec("S", "00-02", "en", 200, "s")]
        for t in ("A", "B", "C", "D", "E", "F"):
            for i in range(4):
                recs.append(_rec(t, "00-02", "en", 100, "%s-%d" % (t, i)))
        out = aligned.build_shadow(recs, prereg, generated_at="fixed")
        # median ratio=2, n=1, prior=4 ⇒ (2+4)/5=1.2
        self.assertAlmostEqual(out["tokens"]["S"]["aligned_score"], 1.2)

    def test_zero_median_layer_falls_back_to_global(self):
        prereg = _prereg()
        recs = []
        for t in ("A", "B", "C", "D", "E"):
            for i in range(4):
                recs.append(_rec(t, "00-02", "en", 0, "%s-z%d" % (t, i)))
                recs.append(_rec(t, "14-17", "en", 50, "%s-g%d" % (t, i)))
        out = aligned.build_shadow(recs, prereg, generated_at="fixed")
        self.assertEqual(out["tokens"]["A"]["reference_levels"].get("global"), 4)
        self.assertEqual(out["tokens"]["A"]["reference_levels"].get("unavailable", 0), 0)

    def test_dominant_token_layer_is_not_used_as_reference(self):
        prereg = _prereg()
        recs = []
        # 00-02：A 占 50% ⇒ 层/桶都不可用；全局加入另一桶后 A 占比 <20%。
        for i in range(20):
            recs.append(_rec("A", "00-02", "en", 100, "a%d" % i))
        for t in ("B", "C", "D", "E"):
            for i in range(5):
                recs.append(_rec(t, "00-02", "en", 100, "%s-h%d" % (t, i)))
        for t in ("F", "G", "H", "I", "J"):
            for i in range(16):
                recs.append(_rec(t, "14-17", "en", 50, "%s-l%d" % (t, i)))
        out = aligned.build_shadow(recs, prereg, generated_at="fixed")
        self.assertEqual(out["tokens"]["A"]["reference_levels"].get("layer", 0), 0)
        self.assertEqual(out["tokens"]["A"]["reference_levels"].get("bucket", 0), 0)
        self.assertGreater(out["tokens"]["A"]["reference_levels"].get("global", 0), 0)

    def test_build_is_deterministic_and_pure(self):
        prereg = _prereg()
        recs = [_rec("A", "00-02", "en", 10, "a"),
                _rec("B", "00-02", "en", 20, "b")]
        a = aligned.build_shadow(recs, prereg, generated_at="fixed", input_meta={"x": 1},
                                 prereg_sha256="abc")
        b = aligned.build_shadow(copy.deepcopy(recs), copy.deepcopy(prereg),
                                 generated_at="fixed", input_meta={"x": 1},
                                 prereg_sha256="abc")
        self.assertEqual(a, b)
        self.assertEqual(a["prereg_sha256"], "abc")
        self.assertFalse(a["production_consumed"])

    def test_prereg_is_shadow_and_future_confirmation(self):
        p = _prereg()
        self.assertEqual(p["mode"], "shadow_only")
        self.assertFalse(p["production_consumed"])
        self.assertGreaterEqual(p["confirmation_from_date"], "2026-12-14")


class TestR934InputHygiene(unittest.TestCase):
    def test_duplicate_content_id_keeps_max_views(self):
        rows = [{"content_id": "x", "views": 10, "ts": "2026-12-20T00:00:00Z"},
                {"content_id": "x", "views": 20, "ts": "2026-12-20T01:00:00Z"},
                {"content_id": "x", "views": 15, "ts": "2026-12-20T02:00:00Z"},
                {"content_id": "y", "views": 5, "ts": "2026-12-20T00:00:00Z"}]
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False,
                                         encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
            path = f.name
        try:
            dedup, diag = aligned._load_stats_dedup(path)
        finally:
            os.unlink(path)
        self.assertEqual(dedup["x"]["views"], 20)
        self.assertEqual(dedup["x"]["ts"], "2026-12-20T02:00:00Z")
        self.assertEqual(diag["duplicates"], 2)

    def test_age_boundaries_and_unknown_language(self):
        prereg = _prereg()
        stats = [
            {"content_id": "young", "views": 1, "ts": "2026-12-20T23:59:59Z"},
            {"content_id": "lo", "views": 2, "ts": "2026-12-21T00:00:00Z"},
            {"content_id": "hi", "views": 3, "ts": "2026-12-23T00:00:00Z"},
            {"content_id": "old", "views": 4, "ts": "2026-12-23T00:00:01Z"},
            {"content_id": "lang", "views": 5, "ts": "2026-12-21T00:00:00Z"},
        ]
        metrics = []
        for cid in ("young", "lo", "hi", "old", "lang"):
            metrics.append({"content_id": cid, "ts": "2026-12-20T00:00:00Z",
                            "stage": "summarize", "outcome": "binance_published",
                            "tokens": ["BTC"], "lang": "xx" if cid == "lang" else "en"})
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False,
                                         encoding="utf-8") as sf, \
             tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False,
                                         encoding="utf-8") as mf:
            for r in stats:
                sf.write(json.dumps(r) + "\n")
            for r in metrics:
                mf.write(json.dumps(r) + "\n")
            sp, mp = sf.name, mf.name
        try:
            recs, diag = aligned.load_records(sp, mp, prereg)
        finally:
            os.unlink(sp)
            os.unlink(mp)
        self.assertEqual({r["content_id"] for r in recs}, {"lo", "hi"})
        self.assertEqual(diag["excluded"]["age_outside"], 2)
        self.assertEqual(diag["excluded"]["unknown_language"], 1)


if __name__ == "__main__":
    unittest.main()
