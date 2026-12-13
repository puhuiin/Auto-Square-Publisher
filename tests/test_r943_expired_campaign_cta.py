# -*- coding: utf-8 -*-
"""R943：最终文案过期活动 CTA 清理测试。"""
import datetime as dt
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

NOW = dt.datetime(2026, 12, 13, 2, 0, tzinfo=dt.timezone.utc)


class TestR943ExpiredCampaignCta(unittest.TestCase):
    def test_removes_expired_sentence_but_keeps_valid_campaign_sentence(self):
        text = ("手上有仓位的,可以顺手去 Futures Treats 和 Spot Trading Tournament Season 16 "
                "用实盘验证下自己的判断框架,上场比一场就知道。"
                "另提醒一句,12-12 截止的 USDC/KGST 灵活理财记得核对官方条款,别错过时间。"
                "参与官方活动拿奖励,不构成任何收益承诺。")
        out = m._strip_expired_campaign_cta(text, NOW)
        self.assertNotIn("12-12 截止", out)
        self.assertNotIn("别错过", out)
        self.assertIn("Futures Treats", out)
        self.assertIn("参与官方活动拿奖励", out)

    def test_future_deadline_is_kept(self):
        text = "12-14 截止的 USDC/KGST 灵活理财记得核对官方条款,别错过时间。"
        self.assertEqual(m._strip_expired_campaign_cta(text, NOW), text)

    def test_today_deadline_is_kept(self):
        text = "12-13 截止的 USDC/KGST 灵活理财记得核对官方条款,别错过时间。"
        self.assertEqual(m._strip_expired_campaign_cta(text, NOW), text)

    def test_historical_news_without_promotional_action_is_kept(self):
        text = "该活动已于 12-12 截止,项目方随后公布了审计报告。"
        self.assertEqual(m._strip_expired_campaign_cta(text, NOW), text)

    def test_multiple_date_formats_are_detected(self):
        for token in ("12-12", "12/12", "12月12日", "2026-12-12"):
            text = "%s 截止的 USDC/KGST 灵活理财记得核对官方条款,别错过时间。" % token
            self.assertNotIn(token, m._strip_expired_campaign_cta(text, NOW), token)

    def test_production_spaced_rihao_sentence_is_detected(self):
        # 02:04Z 生产长文原句：带空格且用“号”
        text = "与其在二级乱撞,不如去盯着 12 月 12 号截止的 USDC/KGST 灵活理财,赚点稳的。"
        out = m._strip_expired_campaign_cta(text, NOW)
        self.assertNotIn("12 月 12 号", out)
        self.assertNotIn("灵活理财", out)

    def test_spaced_ri_sentence_is_detected(self):
        text = "12 月 12 日截止的 USDC/KGST 灵活理财记得核对官方条款。"
        self.assertNotIn("12 月 12 日", m._strip_expired_campaign_cta(text, NOW))

    def test_spaced_traditional_hao_is_detected(self):
        text = "USDC/KGST 理財 12 月 12 號截止,盈虧自負。"
        self.assertNotIn("12 月 12 號", m._strip_expired_campaign_cta(text, NOW))

    def test_no_deadline_means_no_change(self):
        text = "Futures Treats 和 Spot Trading Tournament Season 16 用实盘验证判断框架。"
        self.assertEqual(m._strip_expired_campaign_cta(text, NOW), text)

    def test_both_publish_paths_sanitize_before_campaign_injection(self):
        import inspect
        src = inspect.getsource(m.SquarePublisher)
        self.assertEqual(src.count("content = _strip_expired_campaign_cta(content)"), 2)
        self.assertLess(src.index("_strip_expired_campaign_cta(content)"),
                        src.index("self._inject_campaign_tag(content, campaign_intel)"))


if __name__ == "__main__":
    unittest.main()
