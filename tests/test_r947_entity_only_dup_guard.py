# -*- coding: utf-8 -*-
"""R947：单实体（btc/ai 这类宽泛词）不足以单独判重。

12-13 生产日志里 14 例「双方实体集都只有一个宽泛词、实体 Jaccard 恒 1.0」的跳过，
其中 9 例是异故事（价格 ticker / 影片 / 译者 vs 配置建议），5 例是同故事简繁改写。
判据用 CJK 二元组：< 0.15 视为实体通道不能单独定罪（实测 0.04~0.25 分得干净）。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

# 生产实录：异故事但共享单一宽泛实体 ⇒ 不该判重
FALSE_DUP = [
    ("BTC跌破48000美元", "13个复古比特币钱包50分54秒内移动550枚BTC,价值约2600万美元"),
    ("美國首部全 AI 院線片上映,影評罵醜又悶", "心痛!電腦因 AI 越賣越貴,美國年漲 10.5% 創紀錄"),
    ("AI 翻譯完再捏造真人譯者:韓國出版社停售道歉", "易理华:加息周期下应坚持现金策略,建议将一半资金和精力配置于AI领域"),
    ("交易所及大户迁移BTC或扰乱链上数据,分析师警告多项指标将释放错误信号",
     "13个复古比特币钱包50分54秒内移动550枚BTC,价值约2600万美元"),
]
# 生产实录：同故事（多为简繁改写），单实体但 CJK 重合够高 ⇒ 仍须判重
TRUE_DUP = [
    ("Ledger确认收到用户资产损失报告,技术修复已完成但仍在评估影响",
     "Ledger:已收到用户因近期安全事件损失资产的报告,将继续评估影响"),
    ("分析师:ETH恐慌性抛售加剧,币安日均净流入量升至两年高点",
     "分析師:ETH暴跌引發投資者拋售,幣安月均流入量升至2.7萬枚"),
    ("Bitcoin Spot Demand Hits 500,000 BTC. Why Is Price Still Bel",
     "Bitcoin Spot Demand Hits 500,000 BTC. Why Is Price Still Bel"),
]


class TestR947EntityOnlyDupGuard(unittest.TestCase):
    def setUp(self):
        m._S2T_DEDUP_TRIED = True
        m._S2T_DEDUP_CONV = None

    def test_single_broad_entity_does_not_decide_alone(self):
        for cur, hist in FALSE_DUP:
            self.assertIsNone(m.NewsFetcher._find_near_duplicate(cur, [hist]), cur[:26])

    def test_same_story_single_entity_still_duplicate(self):
        for cur, hist in TRUE_DUP:
            self.assertIsNotNone(m.NewsFetcher._find_near_duplicate(cur, [hist]), cur[:26])

    def test_two_shared_entities_not_affected(self):
        # 共享 ≥2 实体：即便 CJK 重合低也保持旧行为（护栏只针对 inter==1）
        self.assertFalse(m.NewsFetcher._entity_channel_blocked(
            {"kas", "ledger"}, {"kas", "ledger"}, 2, frozenset("破"), frozenset("涨")))

    def test_english_pair_without_cjk_not_blocked(self):
        self.assertFalse(m.NewsFetcher._entity_channel_blocked(
            {"btc"}, {"btc"}, 1, frozenset(), frozenset()))

    def test_cjk_above_floor_not_blocked(self):
        a = m.NewsFetcher._cjk_bigrams("Ledger已收到用户因近期安全事件损失资产的报告")
        b = m.NewsFetcher._cjk_bigrams("Ledger确认收到用户资产损失报告")
        self.assertFalse(m.NewsFetcher._entity_channel_blocked({"ledger"}, {"ledger"}, 1, a, b))

    def test_floor_is_env_tunable(self):
        self.assertAlmostEqual(m.DEDUP_ENTITY_ONLY_CJK_FLOOR, 0.15, places=3)

    def test_diag_string_exposes_both_channels(self):
        # ★ R962 起诊断串带 `品牌…/` 前缀（新通道命中时要能看出是哪个品牌定的罪）
        s = m.NewsFetcher._dup_diag("BTC跌破48000美元", "13个复古比特币钱包移动550枚BTC")
        self.assertRegex(s, r"^(品牌[^/]*/)?实体\d\.\d\d/CJK\d\.\d\d$")
        self.assertEqual(s, "品牌btc/实体1.00/CJK0.00")

    def test_diag_marks_empty_brand_set(self):
        s = m.NewsFetcher._dup_diag("美股開啟 23/5 交易", "加密早報:英偉達將黃仁勳年基本薪資降至 1 美元")
        self.assertRegex(s, r"^品牌∅/实体\d\.\d\d/CJK\d\.\d\d$")


if __name__ == "__main__":
    unittest.main()
