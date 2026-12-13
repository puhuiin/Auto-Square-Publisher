# -*- coding: utf-8 -*-
"""R960：浏览加权基线换版 + 「重建时刻 ≠ 观测时刻」分离。

背景（详见主轮次说明）：12-12 那次导入**故意没推** token_engagement.json，
理由是"翻档由发布时段混淆驱动"。当时只有翻转率（48~65%）做证据，而翻转率
本身分不出对错。本轮改用**样本外可预测性**（训练段建表、测试段真实浏览中位
算 Spearman，5 个切点）：

  现行 12-03 快照  −0.52 / −0.48 / −0.42 / −0.39 / −0.28   ← 全负
  裸重建           −0.02 / +0.29 / +0.32 / +0.41 / +0.27
  时段归一         −0.06 / +0.14 / +0.19 / +0.30 / +0.35   ← 输给裸重建
  只用高触达窗建表  −0.16 / +0.02 / +0.06 / +0.18 / +0.25   ← 输
  ⇒ 现行基线在样本外是负预测 ⇒ 换版是修正，不是代价；两种"纠时段"都被证伪。

顺带发现的结构缺陷：`as_of` 写的是**重建时刻**，任何一次重跑都会把十天前的
数据标成"刚刚"（12-03→12-13 就是靠人翻 commit 才发现的）。故另落 `data_as_of`
（观测最晚时刻），读侧优先用它判龄期，超 7 天升 WARNING。
"""
import importlib.util
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _ics():
    spec = importlib.util.spec_from_file_location(
        "ics_r960", os.path.join(ROOT, "scripts", "import_content_stats.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _dr():
    spec = importlib.util.spec_from_file_location(
        "dr_r960", os.path.join(ROOT, "scripts", "daily_report.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _iso(hours_ago):
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)
            ).isoformat().replace("+00:00", "Z")


class TestR960DataAsOf(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.pub = os.path.join(self.tmp, "metrics.jsonl")
        self.cs = os.path.join(self.tmp, "content_stats.jsonl")
        self.eng = os.path.join(self.tmp, "token_engagement.json")
        # 3 篇已发布、能被联表命中；观测时刻各不相同
        with open(self.pub, "w", encoding="utf-8") as f:
            for i in range(3):
                f.write(json.dumps({"outcome": "binance_published",
                                    "content_id": "c%d" % i, "tokens": ["XYZ"]}) + "\n")
        with open(self.cs, "w", encoding="utf-8") as f:
            for i, ago in enumerate((90, 30, 5)):
                f.write(json.dumps({"content_id": "c%d" % i, "views": i,
                                    "ts": _iso(ago)}) + "\n")

    def _rebuild(self):
        mod = _ics()
        mod.OUT_PATH, mod.METRICS_PATH, mod.TOKEN_ENG_PATH = self.cs, self.pub, self.eng
        return mod.rebuild_token_engagement()

    def test_data_as_of_is_newest_observation_not_now(self):
        self.assertGreater(self._rebuild(), 0)
        d = json.load(open(self.eng, encoding="utf-8"))
        age_h = (datetime.now(timezone.utc)
                 - datetime.fromisoformat(d["data_as_of"].replace("Z", "+00:00"))
                 ).total_seconds() / 3600.0
        self.assertAlmostEqual(age_h, 5, delta=0.2,
                               msg="data_as_of 必须是**观测**最晚时刻，不是重建时刻")
        age_asof = (datetime.now(timezone.utc)
                    - datetime.fromisoformat(d["as_of"].replace("Z", "+00:00"))
                    ).total_seconds() / 3600.0
        self.assertLess(age_asof, 0.2, "as_of 仍是重建时刻，两者必须分开")

    def test_rebuild_twice_does_not_refresh_data_as_of(self):
        # 这条是本次修复的要害：重跑不得把旧数据伪装成新鲜
        self._rebuild()
        first = json.load(open(self.eng, encoding="utf-8"))["data_as_of"]
        self._rebuild()
        self.assertEqual(json.load(open(self.eng, encoding="utf-8"))["data_as_of"], first)

    def test_reader_prefers_data_as_of(self):
        import main as m
        self._rebuild()
        blob = json.load(open(self.eng, encoding="utf-8"))
        blob["as_of"] = _iso(0)          # 重建时刻很新
        blob["data_as_of"] = _iso(240)   # 观测已 10 天
        json.dump(blob, open(self.eng, "w", encoding="utf-8"))
        ts, age = m.NewsFetcher._load_token_engagement_meta(self.eng)
        self.assertEqual(ts, blob["data_as_of"])
        self.assertGreater(age, 239)

    def test_reader_falls_back_to_as_of_for_old_files(self):
        import main as m
        old = _iso(12)
        json.dump({"as_of": old, "tokens": {}},
                  open(self.eng, "w", encoding="utf-8"))
        ts, age = m.NewsFetcher._load_token_engagement_meta(self.eng)
        self.assertEqual(ts, old)
        self.assertAlmostEqual(age, 12, delta=0.2)

    def test_reader_null_data_as_of_falls_back(self):
        import main as m
        old = _iso(9)
        json.dump({"as_of": old, "data_as_of": None, "tokens": {}},
                  open(self.eng, "w", encoding="utf-8"))
        ts, _ = m.NewsFetcher._load_token_engagement_meta(self.eng)
        self.assertEqual(ts, old)


class TestR960StaleWarning(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.eng = os.path.join(self.tmp, "token_engagement.json")

    def _write(self, hours_ago):
        json.dump({"as_of": _iso(0), "data_as_of": _iso(hours_ago), "tokens": {}},
                  open(self.eng, "w", encoding="utf-8"))

    def test_threshold_is_seven_days(self):
        import main as m
        self.assertEqual(m.ENGAGEMENT_STALE_DAYS, 7)

    def test_daily_report_marks_beyond_threshold(self):
        mod = _dr()
        mod._ENGAGEMENT_FILE = self.eng
        self._write(7 * 24 + 1)
        line = [ln for ln in mod.build_report([], 24).splitlines()
                if "浏览加权数据" in ln][0]
        self.assertIn("观测截止", line)
        self.assertIn("导出可能停更", line)

    def test_daily_report_no_mark_under_threshold(self):
        mod = _dr()
        mod._ENGAGEMENT_FILE = self.eng
        self._write(6 * 24)
        line = [ln for ln in mod.build_report([], 24).splitlines()
                if "浏览加权数据" in ln][0]
        self.assertNotIn("导出可能停更", line)


class TestR960BacktestDocumented(unittest.TestCase):
    def test_docstring_records_rejected_variants(self):
        src = open(os.path.join(ROOT, "scripts", "import_content_stats.py"),
                   encoding="utf-8").read()
        self.assertIn("R960", src)
        # 四个被否的变体必须留给后人，否则会再被重提一遍
        for word in ("时段归一", "伪计数收缩", "min_n=8", "裸重建"):
            self.assertIn(word, src)
        self.assertIn("data_as_of", src)

    def test_backtest_script_in_repo(self):
        # ⚠️ 首发踩到：脚本先放在 .tmp_analysis/（不进仓库）⇒ CI 红、本地绿
        p = os.path.join(ROOT, "scripts", "baseline_backtest.py")
        self.assertTrue(os.path.exists(p))


class TestR960BaselineSanity(unittest.TestCase):
    def test_production_baseline_has_data_as_of(self):
        d = json.load(open(os.path.join(ROOT, "token_engagement.json"),
                           encoding="utf-8"))
        self.assertTrue(d.get("data_as_of"), "落盘基线必须带观测时刻")
        self.assertGreaterEqual(len(d.get("tokens") or {}), 20)


if __name__ == "__main__":
    unittest.main()
