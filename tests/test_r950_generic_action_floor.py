# -*- coding: utf-8 -*-
"""R950：泛化动作（升级/跌破/突破）要文字支持，否则「升级」单独就会误拦。

12-11 实录：「Lighter 完成证明系统升级,BN254替换为BLS12-381」被
「以太坊抗量子新提案…共识升级」吃掉——两篇都含 ETH + 升级，CJK 只有 0.05，主角不同。
反过来 Hylo「白帽赏金」vs「被盗金额」CJK 才 0.06，却是同一件事 ⇒ 具体动作不设闸。
实测误拦 0.05/0.06、真进展 0.13~0.19，闸门取 0.10。
"""
import datetime
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

LIGHTER = "Lighter完成证明系统升级,BN254替换为BLS12-381并更换紧急提款"
ETH_PQC = "以太坊抗量子新提案:为在 2027 年一季度完成共识升级,需要付出什么代价"
ZEC_A = "Zcash测试网NU8升级已激活,启用后量子透明地址Bonsai和V7交易"
ZEC_B = "Zcash测试网NU8升级将于区块高度4,726,000激活"
HYLO_A = "Hylo向攻击者提供10%白帽赏金,48小时内归还90%被盗资金将不再采取进一步行动"
HYLO_B = "攻击者净获利约519万美元,Hylo遭攻击致Earn Pool损失90%"


class TestR950GenericActionFloor(unittest.TestCase):
    def setUp(self):
        m.SymbolValidator._valid_symbols_cache = {"BTC", "ETH", "ZEC", "HYLO", "CFX"}
        m._S2T_DEDUP_TRIED = True
        m._S2T_DEDUP_CONV = None

    @staticmethod
    def _ago(hours):
        return (datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(hours=hours)).isoformat()

    def _idx(self, title, tokens):
        c = m.CacheManager.__new__(m.CacheManager)
        c.cached_items = [{"title": title, "tokens": tokens, "sent_at": self._ago(1)}]
        return c.recent_story_keys(8)

    def test_generic_action_low_overlap_released(self):
        idx = self._idx(ETH_PQC, ["ETH"])
        self.assertIsNone(m.NewsFetcher()._story_repeat_hit({"title": LIGHTER}, idx))

    def test_generic_action_high_overlap_still_blocked(self):
        idx = self._idx(ZEC_B, ["ZEC"])
        self.assertEqual(m.NewsFetcher()._story_repeat_hit({"title": ZEC_A}, idx), ZEC_B)

    def test_specific_action_needs_no_overlap(self):
        idx = self._idx(HYLO_B, ["HYLO"])
        # 标题里的 Hylo 是 Title Case，不在大写闸内 ⇒ 标的从摘要的 $HYLO 取（同生产）
        self.assertEqual(
            m.NewsFetcher()._story_repeat_hit(
                {"title": HYLO_A, "summary": "Hylo ($HYLO) 公布白帽赏金"}, idx), HYLO_B)

    def test_price_break_down_high_overlap_blocked(self):
        idx = self._idx("BTC跌破 47,500 美元,日内跌幅扩大", ["BTC"])
        self.assertEqual(
            m.NewsFetcher()._story_repeat_hit({"title": "BTC跌破48000美元"}, idx),
            "BTC跌破 47,500 美元,日内跌幅扩大")

    def test_floor_default(self):
        self.assertAlmostEqual(m.STORY_GENERIC_ACTION_CJK_FLOOR, 0.10, places=3)
        self.assertIn("升级", m._STORY_GENERIC_ACTIONS)


if __name__ == "__main__":
    unittest.main()
