# -*- coding: utf-8 -*-
"""R971：R953/R956/R961/R963 的闸门侧计数必须上报（此前只落 metrics、报表零出口）。

R276「有数据无出口」同族：write 侧有字段、巡检面看不见 ⇒ 无法回答
「空轮保底到底放行了几次 / 节奏窗口到底拒了几次」。
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import metrics_report as mr


def _ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


class TestR971GateCountersSurfaced(unittest.TestCase):
    def _rows(self, **kw):
        row = {"outcome": "run_summary", "ts": _ago(2), "candidates": 80,
               "published": 1}
        row.update(kw)
        return [row]

    def test_empty_floor_approved_counted_and_rendered(self):
        rows = self._rows(token_limit_empty_floor=3)
        s = mr.summarize(rows)
        self.assertEqual(s["runs"]["token_limit_empty_floor"], 3)
        out = mr.render_text(s, rows)
        self.assertIn("空轮保底放行 3 次", out)

    def test_floor_denied_counted_and_rendered(self):
        rows = self._rows(token_limit_floor_denied=2)
        s = mr.summarize(rows)
        self.assertEqual(s["runs"]["token_limit_floor_denied"], 2)
        out = mr.render_text(s, rows)
        self.assertIn("空轮保底节奏窗口拒绝 2 次", out)

    def test_bypass_denied_counted_and_rendered(self):
        rows = self._rows(token_limit_bypass_denied=1)
        s = mr.summarize(rows)
        self.assertEqual(s["runs"]["token_limit_bypass_denied"], 1)
        out = mr.render_text(s, rows)
        self.assertIn("高影响放行节奏窗口拒绝 1 次", out)

    def test_absent_fields_do_not_render_lines(self):
        """历史行没有这些字段 ⇒ 不渲染假 0（缺字段 ≠ 观测到 0）"""
        rows = self._rows()
        s = mr.summarize(rows)
        self.assertEqual(s["runs"]["token_limit_empty_floor"], 0)
        out = mr.render_text(s, rows)
        self.assertNotIn("空轮保底放行", out)

    def test_sums_across_runs(self):
        rows = [
            {"outcome": "run_summary", "ts": _ago(5), "candidates": 50,
             "published": 0, "token_limit_empty_floor": 1, "token_limit_floor_denied": 1},
            {"outcome": "run_summary", "ts": _ago(4), "candidates": 60,
             "published": 0, "token_limit_empty_floor": 2, "token_limit_bypass_denied": 3},
        ]
        s = mr.summarize(rows)
        self.assertEqual(s["runs"]["token_limit_empty_floor"], 3)
        self.assertEqual(s["runs"]["token_limit_floor_denied"], 1)
        self.assertEqual(s["runs"]["token_limit_bypass_denied"], 3)


if __name__ == "__main__":
    unittest.main()
