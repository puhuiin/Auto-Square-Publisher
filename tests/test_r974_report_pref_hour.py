# -*- coding: utf-8 -*-
"""R974：报表侧「高浏览窗」计算统一到北京 08–10（与 main.py `_in_low_hour_pref_window` 同口径）。

R973 把主代码的高浏览窗 09–12 改成 08–10 并收成单点函数；但 `metrics_report.py`
里还残留 **4 处** 旧的 `6 <= h < 12` 字面量（`by_hour_sel`、`quota_window_occupancy`
的 pref/other、last_slot_pref、slot_release_pref_share）⇒ 报表文字写 08-10/09-12、
算的是 06-12（R731 家族：文字与计算打架）。

本测试锁两件事：
  1. `metrics_report._PREF_HOUR_LO/_HI` 必须与 main.py 源码里的窗口一致；
  2. 行为上 06 点不再算高窗、08-09 才算。
"""
import io
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import metrics_report as mr


class TestR974ReportPrefHour(unittest.TestCase):
    def test_constants_match_main_window(self):
        src = io.open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        m = re.search(r"return\s+(\d+)\s*<=\s*_bj_hour_now\(now\)\s*<\s*(\d+)", src)
        self.assertIsNotNone(m, "main.py 里找不到高浏览窗单一实现")
        self.assertEqual((int(m.group(1)), int(m.group(2))),
                         (mr._PREF_HOUR_LO, mr._PREF_HOUR_HI),
                         "报表侧的窗口常量必须与 main.py 一致")

    def test_in_pref_hour_boundaries(self):
        self.assertTrue(mr._in_pref_hour(8))
        self.assertTrue(mr._in_pref_hour(9))
        self.assertFalse(mr._in_pref_hour(7))
        self.assertFalse(mr._in_pref_hour(10))
        self.assertFalse(mr._in_pref_hour(6))
        self.assertFalse(mr._in_pref_hour(22))
        self.assertFalse(mr._in_pref_hour(None))
        self.assertFalse(mr._in_pref_hour("8"))
        self.assertFalse(mr._in_pref_hour(True), "bool 是 int 子类，不能算 1 点")

    def test_occupancy_does_not_count_6am_as_pref(self):
        """旧口径 6-12 会把 6 点算高窗；R974 起 6 点属「其他时段」"""
        rows = [{"outcome": "binance_published",
                 "ts": "2026-12-01T00:00:00+00:00",
                 "hour_bj": 6, "max_daily_posts": 60}]
        occ = mr.summarize(rows)["quota_window_occupancy"]
        self.assertIsNone(occ["pref_window_median"], "6 点不该再算高浏览窗")
        self.assertIsNotNone(occ["other_median"])

    def test_occupancy_counts_8am_as_pref(self):
        rows = [{"outcome": "binance_published",
                 "ts": "2026-12-01T00:00:00+00:00",
                 "hour_bj": 8, "max_daily_posts": 60}]
        occ = mr.summarize(rows)["quota_window_occupancy"]
        self.assertIsNotNone(occ["pref_window_median"], "8 点必须算高浏览窗")


if __name__ == "__main__":
    unittest.main()
