# -*- coding: utf-8 -*-
"""R948：全名别名在汉字紧邻处召回不到 + 缺 Kaspa。

生产实录（12-13 17 轮日志，199 条 no_token 跳过）：
  ① 「Hylo提供10%白帽赏金,攻击者从986万美元Solana攻击中净获利519万美元」——
     `\\bSolana\\b` 在「元Solana」处没有词边界（汉字是 word char）⇒ SOL 漏召回。
  ② 「Kaspa Ledger Exploited…」「Major Kaspa wallet emptied…」——KAS 是币安现货
     标的，但别名表没有这个全名。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

VALID = {"BTC", "ETH", "SOL", "KAS", "ZEC", "SHIB", "PEPE", "XRP"}


class TestR948AliasCjkBoundary(unittest.TestCase):
    def _extract(self, text):
        return m.NewsFetcher.extract_tokens(text, VALID)

    def test_cjk_adjacent_full_name_is_recalled(self):
        # 生产实录：中文标题里全名紧贴汉字，旧 `\b` 版本整条召回不到
        self.assertIn("SOL", self._extract(
            "Hylo提供10%白帽赏金,攻击者从986万美元Solana攻击中净获利519万美元"))

    def test_cjk_adjacent_full_name_with_verb(self):
        self.assertIn("KAS", self._extract("Kaspa钱包 emptied, on-chain message cites Ledger"))

    def test_ascii_suffix_still_blocks(self):
        # 环视替换 \b 后仍不得把 Bitcoiner / Ethereumish 当成 BTC/ETH
        self.assertEqual(self._extract("Bitcoiners pile into ETFs"), [])
        self.assertNotIn("ETH", self._extract("Ethereumish vibes"))

    def test_hyphenated_full_name_is_recalled(self):
        self.assertIn("ETH", self._extract("ethereum-killer tokens are out"))

    def test_kaspa_alias_present(self):
        self.assertEqual(m.TOKEN_NAME_ALIASES.get("kaspa"), "KAS")

    def test_kaspa_title_from_production_is_recalled(self):
        self.assertIn("KAS", self._extract(
            "Kaspa Ledger Exploited, Funds Stolen: Kaspa Blames Ledger Signing Software"))

    def test_existing_aliases_unchanged(self):
        self.assertIn("BTC", self._extract("Bitcoin hits new high"))
        self.assertIn("SOL", self._extract("Solana validator outage"))

    def test_alias_still_requires_valid_symbol(self):
        # 池外标的（HYPE）加了别名也不该凭空造挂件
        self.assertEqual(self._extract("Hyperliquid revenue is up"), [])


if __name__ == "__main__":
    unittest.main()
