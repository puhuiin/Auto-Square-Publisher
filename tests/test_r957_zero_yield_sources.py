# -*- coding: utf-8 -*-
"""R957：零产出源要点名 —— 别让"设置正确但从不产出"的源隐形。

12-13 人工翻原始 metrics.jsonl 才发现的两个死源：
· DailyHodl：1323 轮 / 11701 条候选 / `kept` 2992（25.6%，入选率面板看着很健康）、
  旧闻 71.4%、最终**只发过 1 篇**（11-25，距今 18 天）；
· 99Bitcoins：R931 加的"CoinDesk 替代源"，54 轮 1080 条、旧闻 90.3%、**发布 0 篇**。

两个都 0 硬故障 ⇒ 不是坏了，是料进来永远赢不了。而报表里：
入选率面板只看 `kept`（把 DailyHodl 当健康）、`by_source` 只列有发布的源
（0 篇的源直接不出现）⇒ 静默。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m
import importlib.util

# 与 test_metrics_report.py 同一装载方式（scripts/ 不是包）
_spec = importlib.util.spec_from_file_location(
    "metrics_report", os.path.join(ROOT, "scripts", "metrics_report.py"))
mr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mr)


def _sum_row(i, feed_yield):
    return {"ts": f"2026-12-13T0{i % 10}:00:00+00:00", "outcome": "run_summary",
            "per_feed_yield": feed_yield}


def _pub(i, source):
    # platforms 非空才被 _is_delivered 认作投递成功，by_source 才累加（生产行恒带）
    return {"ts": f"2026-12-13T0{i % 10}:30:00+00:00", "outcome": "binance_published",
            "source": source, "platforms": ["binance"]}


class TestR957ZeroYieldSources(unittest.TestCase):
    def test_dead_sources_removed_from_feed_list(self):
        names = [f["name"] for f in m.RSS_FEEDS]
        self.assertFalse(any(n.startswith("DailyHodl") for n in names),
                         "DailyHodl 11 天 11701 条只发 1 篇，应已撤掉")
        self.assertFalse(any(n.startswith("99Bitcoins") for n in names),
                         "99Bitcoins 54 轮 1080 条 0 篇，应已撤掉")
        # R931 同批补的另一个源没被牵连
        self.assertTrue(any(n.startswith("Bitcoin.com") for n in names),
                        "同批的 Bitcoin.com（3 篇/旧闻 0%）必须保留")

    def test_zero_yield_flagged_and_live_source_not_flagged(self):
        rows = []
        # DailyHodl 型：4000 条→1 篇（0.25‰）；99Bitcoins 型：1000 条→0 篇
        for i in range(12):
            rows.append(_sum_row(i, {"DeadFeed": {"entries": 334, "kept": 83,
                                                  "discarded_stale": 239},
                                     "FreshFeed": {"entries": 334, "kept": 251,
                                                   "discarded_stale": 0},
                                     "TinyFeed": {"entries": 9, "kept": 9,
                                                  "discarded_stale": 0}}))
            rows.append(_pub(i, "FreshFeed (山寨异动)"))
        out = mr.render_text(mr.summarize(rows))
        line = next((l for l in out.split("\n") if "零产出/近零产出源" in l), None)
        self.assertIsNotNone(line, "4000 条→1 篇的死源必须被点名")
        self.assertIn("DeadFeed", line)
        self.assertNotIn("FreshFeed", line, "4000 条→12 篇（3‰）是活源，不该上榜")

    def test_below_volume_threshold_not_flagged(self):
        rows = []
        for i in range(12):
            # 108 条 < 300 ⇒ 新加源第一天必然 0 篇，不该报
            rows.append(_sum_row(i, {"NewFeed": {"entries": 9, "kept": 9,
                                                 "discarded_stale": 0}}))
        out = mr.render_text(mr.summarize(rows))
        self.assertNotIn("零产出/近零产出源", out)

    def test_no_line_when_every_source_publishes(self):
        rows = []
        for i in range(12):
            rows.append(_sum_row(i, {"LiveFeed": {"entries": 334, "kept": 251,
                                                  "discarded_stale": 0}}))
            rows.append(_pub(i, "LiveFeed (深度)"))
        out = mr.render_text(mr.summarize(rows))
        self.assertNotIn("零产出/近零产出源", out)

    def test_old_first_word_key_join_still_works(self):
        # R791 之前的历史行用"首词"作键（"The"/"Bitcoin"）⇒ 与发布侧完整名 join 不上；
        # 这类短名不得被当成"另一个死源"重复报（发布侧永远命中不了它）。
        rows = []
        for i in range(12):
            rows.append(_sum_row(i, {"OldKey": {"entries": 334, "kept": 251,
                                                "discarded_stale": 0}}))
            rows.append(_pub(i, "OldKey Full Name (中文/繁体)"))
        out = mr.render_text(mr.summarize(rows))
        self.assertNotIn("OldKey Full Name", out.split("零产出")[0])
        line = next((l for l in out.split("\n") if "零产出/近零产出源" in l), "")
        self.assertNotIn("OldKey Full Name", line,
                         "发布侧是完整名、遥测侧是去括号段 ⇒ join 后应视为有产出")


if __name__ == "__main__":
    unittest.main()