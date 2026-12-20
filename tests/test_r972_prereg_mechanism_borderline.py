# -*- coding: utf-8 -*-
"""R972：S1 预注册的「机制临界带」—— 机制 8~9 不是机制失效（预注册原文自述）。

预注册注记（`zh_window_prereg.py` 顶部）：「窗口容量 12 篇/天，但**供给决定的预期
≈ 9~10 篇/天**（各轮有候选率 54~90% ⇒ ≈4.5 轮）⇒ 门槛 ≥10 贴着供给上限；
若机制项落在 8~9，先看每有效轮篇数 + 空转归因，**不要**据此认定闸门没生效」。
但旧 verdict 逻辑把「机制 9<10」机械判 ✗ ⇒ 若其余判据全过，会落到
`未通过（关闸，不改其他时段）` —— 与预注册自身的注记矛盾。
R972：增设 `borderline` 判定，输出「临界」而不是「通过/未通过」。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import zh_window_prereg as zw

DAYS = ["2026-12-01", "2026-12-02", "2026-12-03",
        "2026-12-04", "2026-12-05", "2026-12-06"]
BASE_DAYS = ["2026-11-20", "2026-11-21", "2026-11-22", "2026-11-23",
             "2026-11-24", "2026-11-25"]


def _pub(day, hh, lang="zh-CN", n=1, mm=0):
    return [{"outcome": "binance_published",
             "ts": "%sT%02d:%02d:00+00:00" % (day, hh, mm),
             "lang": lang, "article": False, "tokens": ["BTC"]}
            for _ in range(n)]


def _joined(day, hh, vpd, mm=0, lang="zh-CN"):
    return {"meta": {"ts": "%sT%02d:%02d:00+00:00" % (day, hh, mm),
                     "lang": lang, "article": False, "tokens": ["BTC"]},
            "vpd": vpd, "age_days": 1.5}


def _build(win_posts=9, en_per_day=20, total=52):
    joined, pub = [], []
    for d in DAYS:
        for i in range(3):
            joined.append(_joined(d, 0, 4.0, mm=i * 5))
            joined.append(_joined(d, 5, 0.0, mm=i * 5))
        pub += _pub(d, 0, n=win_posts)
        pub += _pub(d, 5, n=max(0, total - win_posts - en_per_day))
        pub += _pub(d, 14, lang="en", n=en_per_day)
    for d in BASE_DAYS:
        pub += _pub(d, 14, lang="en", n=en_per_day)
        pub += _pub(d, 5, n=30)
    return joined, pub


class TestR972MechanismBorderline(unittest.TestCase):
    def test_mechanism_9_with_everything_else_passing_is_borderline(self):
        joined, pub = _build(win_posts=9)
        res = zw.evaluate(joined, pub)
        self.assertEqual(res["valid"], 6)
        self.assertEqual(res["win_posts_med"], 9)
        self.assertFalse(res["rollback"])
        self.assertTrue(res["borderline"])
        self.assertTrue(res["verdict"].startswith("临界"), res["verdict"])
        self.assertNotIn("未通过", res["verdict"])
        # 其余判据确实全过（否则临界没有意义）
        self.assertTrue(res["checks"]["效应·符号检验"])
        self.assertTrue(res["checks"]["量级·≥%.1f×" % zw.ZW_MIN_RATIO])

    def test_mechanism_at_threshold_passes(self):
        joined, pub = _build(win_posts=12)
        res = zw.evaluate(joined, pub)
        self.assertEqual(res["verdict"], "通过")
        self.assertFalse(res["borderline"])

    def test_mechanism_below_rollback_line_is_rollback(self):
        joined, pub = _build(win_posts=6)
        res = zw.evaluate(joined, pub)
        self.assertTrue(res["rollback"])
        self.assertFalse(res["borderline"])
        self.assertTrue(res["verdict"].startswith("回滚"), res["verdict"])

    def test_render_mentions_supply_ceiling_for_borderline(self):
        joined, pub = _build(win_posts=9)
        out = zw.render(zw.evaluate(joined, pub))
        self.assertIn("供给上限", out)


if __name__ == "__main__":
    unittest.main()
