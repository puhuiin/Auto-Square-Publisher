# -*- coding: utf-8 -*-
"""R969：S1 预注册脚本的两处「假阴性」修复。

① **分母为 0 的比值不是 None，是 ∞**。
   预注册原文：`量级：合并「窗内中位」≥「窗外中位」×2.0`。
   窗外中位恰为 0.00 时右边是 0，左边 3.70 ≥ 0 恒成立 —— 效应无穷大。
   旧实现 `ratio = win/out if out else None` 把 None 喂给 `ratio is not None
   and ratio >= ZW_MIN_RATIO` ⇒ 判 ✗。当前生产数据的 out 中位正是 **0.00**，
   再攒 1 个有效日（6/6）就会直接输出「未通过（关闸，不改其他时段）」——
   把一条 5/5 全胜、p=0.0312 的闸门误关。
② **基线臂数据缺失不是未通过**。
   metrics.jsonl 被 `rotate_metrics_if_needed` 裁到 5000 行后，基线臂
   2026-11-17~11-28 全部掉出窗口 ⇒ `en_tvd` None ⇒ 护栏判 ✗ ⇒ 同上假阴性。
   依据缺失 ≠ 判据失败：应输出「数据不足（基线臂已被轮转裁掉）」。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import zh_window_prereg as zw


def _pub(day, hh, mm=0, lang="zh-CN", n=1):
    return [{"outcome": "binance_published",
             "ts": "%sT%02d:%02d:00+00:00" % (day, hh, mm),
             "lang": lang, "article": False, "tokens": ["BTC"]}
            for _ in range(n)]


def _joined(day, hh, vpd, mm=0, lang="zh-CN"):
    return {"meta": {"ts": "%sT%02d:%02d:00+00:00" % (day, hh, mm),
                     "lang": lang, "article": False, "tokens": ["BTC"]},
            "vpd": vpd, "age_days": 1.5}


def _make_days(days, win_vpd=4.0, out_vpd=0.0, win_posts=12, total=52):
    joined, pub = [], []
    for d in days:
        for i in range(3):
            joined.append(_joined(d, 0, win_vpd, mm=i * 5))
            joined.append(_joined(d, 5, out_vpd, mm=i * 5))
        pub += _pub(d, 0, 0, n=win_posts)
        pub += _pub(d, 5, 0, n=total - win_posts)
    return joined, pub


DAYS = ["2026-12-01", "2026-12-02", "2026-12-03",
        "2026-12-04", "2026-12-05", "2026-12-06"]


class TestR969ZeroDenominator(unittest.TestCase):
    def test_zero_outside_median_gives_inf_ratio_and_passes(self):
        joined, pub = _make_days(DAYS)
        res = zw.evaluate(joined, pub)
        self.assertEqual(res["out_med_pool"], 0.0)
        self.assertEqual(res["ratio"], float("inf"))
        self.assertTrue(res["checks"]["量级·≥%.1f×" % zw.ZW_MIN_RATIO],
                        "分母 0 ⇒ 比值应为 ∞ 并通过量级判据")
        self.assertFalse(res["rollback"])

    def test_normal_ratio_still_computed(self):
        joined, pub = _make_days(DAYS, win_vpd=4.0, out_vpd=1.0)
        res = zw.evaluate(joined, pub)
        self.assertAlmostEqual(res["ratio"], 4.0)
        self.assertTrue(res["checks"]["量级·≥%.1f×" % zw.ZW_MIN_RATIO])

    def test_below_threshold_ratio_fails(self):
        joined, pub = _make_days(DAYS, win_vpd=1.5, out_vpd=1.0)
        res = zw.evaluate(joined, pub)
        self.assertAlmostEqual(res["ratio"], 1.5)
        self.assertFalse(res["checks"]["量级·≥%.1f×" % zw.ZW_MIN_RATIO])

    def test_missing_baseline_is_data_insufficient_not_fail(self):
        """6 个有效日、全胜、量级 ∞，但基线臂缺失 ⇒ 绝不能判「未通过」"""
        joined, pub = _make_days(DAYS)
        res = zw.evaluate(joined, pub)
        self.assertEqual(res["valid"], 6)
        self.assertTrue(res["verdict"].startswith("数据不足"),
                        res["verdict"])
        self.assertNotIn("未通过", res["verdict"])

    def test_render_shows_inf_symbol(self):
        joined, pub = _make_days(DAYS)
        text = zw.render(zw.evaluate(joined, pub))
        self.assertIn("∞", text)


if __name__ == "__main__":
    unittest.main()
