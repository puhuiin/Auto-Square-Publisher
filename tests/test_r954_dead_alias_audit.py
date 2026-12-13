# -*- coding: utf-8 -*-
"""R954：别名指向的代码不在交易标的里 = 死条，必须点名。

生产实例：R948 为 Kaspa 补了 `kaspa → KAS`，可币安现货 542 个标的里**没有 KAS**
（实测 universe 的 K 段只有 KAIA/KAITO/KAT/KAVA…），别名从上线起一次没生效；
测试当时注入了含 KAS 的假标的池，所以全绿。别名表只增不减，下架会让死条悄悄变多。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m


class TestR954DeadAliasAudit(unittest.TestCase):
    def setUp(self):
        self._orig = list(m.SymbolValidator.last_dead_aliases)
        self._orig_deg = m.SymbolValidator.last_degraded_reason

    def tearDown(self):
        m.SymbolValidator.last_dead_aliases = self._orig
        m.SymbolValidator.last_degraded_reason = self._orig_deg

    def test_kaspa_reported_when_kas_absent(self):
        m.SymbolValidator._audit_dead_aliases({"BTC", "ETH"}, None)
        self.assertIn("kaspa→KAS", m.SymbolValidator.last_dead_aliases)

    def test_silent_when_all_targets_present(self):
        universe = set(m.TOKEN_NAME_ALIASES.values()) | {"BTC"}
        m.SymbolValidator._audit_dead_aliases(universe, None)
        self.assertEqual(m.SymbolValidator.last_dead_aliases, [])

    def test_degraded_still_records(self):
        # 降级池必然少一大片，仍要留痕（只是不 WARNING）
        m.SymbolValidator._audit_dead_aliases({"BTC"}, "exchange_info_unreachable")
        self.assertTrue(m.SymbolValidator.last_dead_aliases)

    def test_live_universe_has_only_known_dead(self):
        # 对真实币安标的表跑一遍：目前应只有 kaspa→KAS 一条（新增死条会因为这条红）
        # 网络抖动导致标的表降级时，死别名必然一片 ⇒ 只要求包含 KAS 这一条。
        universe = m.SymbolValidator.get_valid_symbols()
        m.SymbolValidator._audit_dead_aliases(
            universe, m.SymbolValidator.last_degraded_reason)
        if m.SymbolValidator.last_degraded_reason:
            self.assertIn("kaspa→KAS", m.SymbolValidator.last_dead_aliases)
        else:
            self.assertEqual(m.SymbolValidator.last_dead_aliases, ["kaspa→KAS"])


if __name__ == "__main__":
    unittest.main()
