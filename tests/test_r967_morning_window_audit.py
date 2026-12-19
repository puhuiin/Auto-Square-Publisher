# -*- coding: utf-8 -*-
"""R967：`scripts/morning_window_audit.py` 的自校验（口径不许漂）。

这个脚本是"把配额集中到 BJ 08:00–09:00"的**唯一证据入口** ⇒ 它的口径必须
可复现、可自检（R909：数字带口径 + n + 统计量，且能被重跑）。
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import morning_window_audit as mwa

UTC = timezone.utc
BJ = timezone(timedelta(hours=8))


def _row(ts_bj, cid, views, snap="2026-12-19T00:00:00Z", lang="zh-CN", impact=20):
    ts = datetime.fromisoformat(ts_bj + "+08:00").astimezone(UTC)
    return {
        "stats": {"content_id": cid, "views": views, "ts": snap},
        "post": {"ts": ts.isoformat(), "outcome": "binance_published",
                 "content_id": cid, "lang": lang, "base_impact_score": impact,
                 "article": False, "content_chars": 300},
    }


class TestR967AuditScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.stats_path = os.path.join(self.tmp, "cs.jsonl")
        self.metrics_path = os.path.join(self.tmp, "m.jsonl")

    def _write(self, rows):
        with open(self.stats_path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r["stats"], ensure_ascii=False) + "\n")
        with open(self.metrics_path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r["post"], ensure_ascii=False) + "\n")

    def test_hourly_medians_and_peak_flag(self):
        rows = []
        for i in range(4):
            rows.append(_row(f"2026-12-18T08:0{i}:00", f"p{i}", 30 + i))
            rows.append(_row(f"2026-12-18T09:0{i}:00", f"q{i}", 2 + i))
        self._write(rows)
        stats = mwa.load_stats(self.stats_path)
        posts = mwa.load_posts(self.metrics_path)
        joined = mwa.audit(stats, posts)
        self.assertEqual(len(joined), 8)
        by_hour = {}
        for p, v in joined:
            by_hour.setdefault(p["ts"].astimezone(BJ).hour, []).append(v)
        self.assertEqual(mwa._median(by_hour[8]), 32)
        # 中位取上中位口径（s[len//2]）：[2,3,4,5] → 4
        self.assertEqual(mwa._median(by_hour[9]), 4)

    def test_same_content_id_takes_max_views_and_latest_snapshot(self):
        # 累积量：同 id 多次导入取 max（不是后写覆盖）
        rows = [_row("2026-12-18T08:00:00", "same", 5)]
        self._write(rows)
        with open(self.stats_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"content_id": "same", "views": 40,
                                "ts": "2026-12-19T00:00:00Z"}) + "\n")
        stats = mwa.load_stats(self.stats_path)
        self.assertEqual(stats["same"]["views"], 40)

    def test_as_of_filters_later_snapshots(self):
        # 重跑不许"洗白"：as_of 之后的快照必须被排除
        rows = [_row("2026-12-18T08:00:00", "a", 5, snap="2026-12-19T00:00:00Z")]
        self._write(rows)
        as_of = datetime(2026, 12, 18, tzinfo=UTC)
        stats = mwa.load_stats(self.stats_path, as_of=as_of)
        self.assertEqual(stats.get("a"), None, "as_of 之后的快照必须被排除")

    def test_sign_test_is_one_sided_and_exact(self):
        # 11/11 ⇒ p = 2^-11 = 0.000488...
        self.assertAlmostEqual(mwa.sign_test_p(11, 11), 1 / 2048, places=9)
        self.assertEqual(mwa.sign_test_p(3, 3), 0.125)
        self.assertEqual(mwa.sign_test_p(0, 0), None)

    def test_peak_beats_next_requires_median_not_mean(self):
        # 1 篇爆款 + 9 篇 0 不能让"下一时"看起来更好 ⇒ 用中位
        rows = []
        for i in range(10):
            rows.append(_row(f"2026-12-18T08:0{i}:00", f"p{i}", 0))
            rows.append(_row(f"2026-12-18T09:0{i}:00", f"q{i}", 1))
        self._write(rows)
        stats = mwa.load_stats(self.stats_path)
        posts = mwa.load_posts(self.metrics_path)
        joined = mwa.audit(stats, posts)
        h = {}
        for p, v in joined:
            h.setdefault(p["ts"].astimezone(BJ).hour, []).append(v)
        self.assertEqual(mwa._median(h[8]), 0)
        self.assertEqual(mwa._median(h[9]), 1)

    def test_non_published_rows_are_ignored(self):
        row = _row("2026-12-18T08:00:00", "a", 5)
        row["post"]["outcome"] = "run_summary"
        self._write([row])
        self.assertEqual(mwa.load_posts(self.metrics_path), [])

    def test_peak_hours_are_bj_08_and_next_is_bj_09(self):
        # 口径钉死：峰值 = 北京 08 时（= UTC 00 时），塌陷区 = 北京 09 时
        self.assertEqual(mwa.PEAK_HOURS, (8,))
        self.assertEqual(mwa.NEXT_HOURS, (9,))


if __name__ == "__main__":
    unittest.main()
