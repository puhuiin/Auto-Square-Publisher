# -*- coding: utf-8 -*-
"""R970：`--prior-metrics` 基线臂补偿（S1 的 en TVD 护栏曾被 metrics 轮转裁掉）。

背景：`metrics.jsonl` 被 `rotate_metrics_if_needed` 裁到 5000 行后，S1 的基线臂
2026-11-17~11-28 全部掉出当前文件 ⇒ `base_days` 为空 ⇒ `en_tvd=None` ⇒ 护栏判 ✗
（`zh_window_prereg` 需 `--prior-metrics` 读回旧快照 `git show <commit>:metrics.jsonl`）。

覆盖：
  · 不带 --prior-metrics：基线臂 0 天、en_tvd 为 None（旧行为）
  · 带 --prior-metrics：基线臂恢复、en_tvd 有值
  · 同一行在两边都出现时按整行去重（不重复计数）
"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import zh_window_prereg as zw


def _row(day, hh, lang, outcome="binance_published"):
    return {"ts": "%sT%02d:10:00+00:00" % (day, hh), "outcome": outcome,
            "lang": lang, "article": False, "tokens": ["BTC"]}


class TestR970PriorMetrics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.stats = os.path.join(self.tmp, "stats.jsonl")
        self.metrics = os.path.join(self.tmp, "metrics.jsonl")
        self.prior = os.path.join(self.tmp, "prior.jsonl")
        # 当前 metrics：只有处置期（12-01 起）
        cur = [_row("2026-12-01", 14, "en"), _row("2026-12-01", 5, "zh-CN")]
        with open(self.metrics, "w", encoding="utf-8") as f:
            for r in cur:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        # 旧快照：基线臂 11-17~11-28（每天 1 条 en）+ 与当前重叠一行
        prior = [_row("2026-11-%02d" % d, 14, "en") for d in range(17, 29)]
        with open(self.prior, "w", encoding="utf-8") as f:
            for r in prior:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        with open(self.stats, "w", encoding="utf-8") as f:
            f.write("")

    def _run(self, *extra):
        buf = io.StringIO()
        with redirect_stdout(buf):
            zw.main(["--stats", self.stats, "--metrics", self.metrics,
                     "--json", *extra])
        return json.loads(buf.getvalue())

    def test_without_prior_baseline_is_empty(self):
        res = self._run()
        self.assertEqual(len(res["baseline_days"]), 0)
        self.assertIsNone(res["en_tvd"])

    def test_with_prior_baseline_restored_and_en_tvd_computed(self):
        res = self._run("--prior-metrics", self.prior)
        self.assertEqual(len(res["baseline_days"]), 12)
        self.assertIsNotNone(res["en_tvd"])
        self.assertLessEqual(res["en_tvd"], zw.ZW_MAX_EN_TVD)

    def test_duplicate_rows_are_not_double_counted(self):
        # 把当前文件的同一行也放进 prior ⇒ 整行去重后基线臂仍 12 天
        with open(self.prior, "a", encoding="utf-8") as f:
            f.write(json.dumps(_row("2026-11-20", 14, "en"), ensure_ascii=False) + "\n")
            f.write(json.dumps(_row("2026-12-01", 14, "en"), ensure_ascii=False) + "\n")
        res = self._run("--prior-metrics", self.prior)
        self.assertEqual(len(res["baseline_days"]), 12)


if __name__ == "__main__":
    unittest.main()
