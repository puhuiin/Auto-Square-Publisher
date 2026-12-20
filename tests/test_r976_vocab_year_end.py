# -*- coding: utf-8 -*-
"""R976：`campaign_vocab` 第 15 次词表补漏 —— 当期活动名「年末入金 / USDC 瓜分 /
Year-End Exclusive / BALLER SQUAD / Binance Treats / 圣诞奖励」。

取证：12-18~12-19 已发帖里 43 篇 `campaign_mention=False`，**21 篇正文真写着活动**，
全被旧词表漏掉（12-18 提及率被压到 13/36=36%，不是模型真漏）。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import campaign_vocab as cv


class TestR976VocabYearEnd(unittest.TestCase):
    def test_positives_from_production(self):
        lines = [
            "年末那档充值或买币瓜分 20,000 USDC 代币券的活动还在跑",
            "年終瓜分 2 萬 USDC 憑證那檔",
            "年末入金領 USDC 券那檔還在跑",
            "順手解個 Binance Treats 合約任務",
            "去 BALLER SQUAD 预测下走势,顺便拿点圣诞奖励",
            "順手拿幣安年終零費活動獎勵",
            "Year-End Exclusive is live",
            "join Binance Exclusive checklist",
            "币安年末充值或买币分 2 万 USDC 的活动，规则可以自己看",
        ]
        for s in lines:
            self.assertTrue(cv.mention_in_text(s), "真提及被漏: %s" % s)

    def test_negatives_do_not_false_hit(self):
        lines = [
            "年底这种行情，仓位别重",
            "3000 亿枚 USDC 增发",
            "圣诞节美股休市",
            "年底前可能降息",
            "binance 的 USDC 储备",
        ]
        for s in lines:
            self.assertFalse(cv.mention_in_text(s), "泛化词误命中: %s" % s)

    def test_tags_still_stripped(self):
        # 只有标签行不算（保底标签替正文背提及率是旧事故）
        self.assertFalse(cv.mention_in_text("今天行情不错\n\n#Write2Earn #BinanceSquare #BTC #TradingTournament"))


if __name__ == "__main__":
    unittest.main()
