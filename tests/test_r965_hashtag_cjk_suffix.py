# -*- coding: utf-8 -*-
"""R965：英文 Hashtag 粘连中文/全角标点清洗。

生产实录（2026-12-19 14:44 / 2026-12-15 20:03）：
  `#Write2Earn #BinanceSquare #ETH #Security故障 #Futures`
  `#Write2Earn #BinanceSquare #SOL #Security保护数据安全性很重要。 #TradingTournament`
英文 Hashtag 后紧跟中文或全角标点，导致标签索引失效且观感受损。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

S = m.SquarePublisher._sanitize_content


class TestR965HashtagSanitize(unittest.TestCase):
    def test_strips_cjk_suffix_on_english_hashtag(self):
        out = S("$ETH 走势 #Write2Earn #BinanceSquare #ETH #Security故障 #Futures")
        self.assertIn("#Security ", out)
        self.assertNotIn("#Security故障", out)

    def test_strips_cjk_and_fullwidth_punct_suffix(self):
        out = S("$SOL 走势 #Write2Earn #BinanceSquare #SOL #Security保护数据安全性很重要。 #TradingTournament")
        self.assertIn("#Security ", out)
        self.assertNotIn("保护数据安全性很重要", out)

    def test_preserves_pure_cjk_hashtag(self):
        out = S("$BTC 行情 #Write2Earn #BinanceSquare #以太坊暴涨")
        self.assertIn("#以太坊暴涨", out)


if __name__ == "__main__":
    unittest.main()
