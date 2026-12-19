# -*- coding: utf-8 -*-
"""R967：中文目标窗从 2h 收窄到 1h（BJ 08:00–09:00）。

依据（2026-12-19 创作者中心导出，已按曝光天数匹配，n=754 联表）：
    BJ 08 时 篇均浏览 39.0（中位 35，n=66）
    BJ 09 时 篇均浏览 10.2（中位  5，n=61）  ⇒ 3.8×
    逐日符号检验：08 时优于 09 时 **11/11 天**，单侧 p=0.0005

⚠️ 已排除两个混淆，否则只是"时段效应"的错觉：
    ① 故事质量：09 时 base_impact 中位 20.0 / 均值 32.3，**高于** 08 时的 19.0 / 24.2，
       浏览却低 7 倍（低分档 35 vs 5、高分档 33 vs 4）⇒ 分层后效应仍在。
    ② 曝光偏倚：按曝光 1/2/3/4 天分层，08 时中位 33/32/32/28 vs 09 时 2/5/5/8
       ⇒ 差距随曝光拉长**扩大**，不是"老帖浏览多"。

配套：每轮硬顶 `ZH_WINDOW_MAX_PER_RUN` 改为仓库变量可调 —— 窗口从 6 轮/天收窄到
3 轮/天，若每轮仍封顶 2 篇，窗内日产量从 ~12 掉到 ~6 ⇒ "搬家"变"减量"。
"""
import os
import sys
import unittest
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m


class TestR967NarrowWindow(unittest.TestCase):
    def test_window_end_is_env_driven_and_defaults_to_two(self):
        # 默认 2 = 行为逐条不变（R724 纪律：改线上行为必须走仓库变量）
        self.assertEqual(m._env_int("ZH_WINDOW_UTC_END", 2), 2)
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        self.assertIn('_env_int("ZH_WINDOW_UTC_END", 2)', src)
        self.assertIn("ZH_WINDOW_UTC = (0, ZH_WINDOW_UTC_END)", src)

    def test_window_is_utc_hour_range(self):
        lo, hi = m.ZH_WINDOW_UTC
        self.assertEqual(lo, 0)
        self.assertGreaterEqual(hi, 1)
        self.assertLessEqual(hi, 2)

    def test_target_window_predicate_follows_the_constant(self):
        # UTC 00 点 = 北京 08 点 ⇒ 在窗内；UTC 01 点（北京 09 点）默认仍在窗内
        self.assertTrue(m._in_zh_target_window(datetime(2026, 12, 19, 0, 30, tzinfo=timezone.utc)))
        self.assertTrue(m._in_zh_target_window(datetime(2026, 12, 19, 1, 30, tzinfo=timezone.utc)))
        self.assertFalse(m._in_zh_target_window(datetime(2026, 12, 19, 2, 30, tzinfo=timezone.utc)))
        self.assertFalse(m._in_zh_target_window(datetime(2026, 12, 19, 23, 30, tzinfo=timezone.utc)))

    def test_narrowed_window_excludes_utc_01(self):
        # 收窄到 END=1 后，北京 09 时（UTC 01）必须**落到窗外**（否则改动是假的）
        orig = m.ZH_WINDOW_UTC
        try:
            m.ZH_WINDOW_UTC = (0, 1)
            self.assertTrue(m._in_zh_target_window(datetime(2026, 12, 19, 0, 30, tzinfo=timezone.utc)))
            self.assertFalse(m._in_zh_target_window(datetime(2026, 12, 19, 1, 30, tzinfo=timezone.utc)))
        finally:
            m.ZH_WINDOW_UTC = orig

    def test_per_run_cap_is_env_driven(self):
        self.assertEqual(m._env_int("ZH_WINDOW_MAX_PER_RUN", 2), 2)
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        self.assertIn('_env_int("ZH_WINDOW_MAX_PER_RUN", 2)', src)

    def test_offwindow_counter_uses_the_same_window(self):
        # 闸门与判定必须用**同一个**窗口常量，否则会"以为在窗内其实在窗外"
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        idx = src.index("zh_window_sent = cache_mgr.count_lang_outside_window(")
        self.assertIn("ZH_WINDOW_UTC", src[idx:idx + 140])
        # 判定函数本身也必须读同一个常量
        fn = src[src.index("def _in_zh_target_window"):]
        fn = fn[:fn.index("\n\n\n")]
        self.assertIn("ZH_WINDOW_UTC[0]", fn)
        self.assertIn("ZH_WINDOW_UTC[1]", fn)


if __name__ == "__main__":
    unittest.main()
