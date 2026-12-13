# -*- coding: utf-8 -*-
"""R938：源标题先后关系 vs 正文协同关系的事实一致性门。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m


class TestR938SourceRelationGate(unittest.TestCase):
    def test_sequential_source_rejects_coordination_wording(self):
        src = "继Upbit和Bithumb后,Coinone也暂停CFX充提"
        for word in ("聯手", "联手", "同時", "同时", "合谋"):
            hit = m.MultiLLMEngine._source_relation_conflict(
                "三家韓國交易所%s掐了 $CFX 充提，價格反倒上漲。" % word, src)
            self.assertIsNotNone(hit, word)
            self.assertIn(word, hit)

    def test_english_sequential_source_rejects_coordinated(self):
        hit = m.MultiLLMEngine._source_relation_conflict(
            "Exchange A and Exchange B coordinated to halt $CFX transfers after the outage.",
            "Exchange C also halts CFX deposits after Exchange A and Exchange B")
        self.assertIsNotNone(hit)

    def test_summary_sequence_rejects_simultaneous_wording(self):
        """R941：标题中立，但摘要明确“此前”顺序时，也不能写成“同时”。"""
        summary = "此前，Upbit、Bithumb 和 Coinone 已因 Conflux 网络出块延迟暂停 CFX 充提。"
        hit = m.MultiLLMEngine._source_relation_conflict(
            "三家韓國交易所同時掐掉 $CFX 充提，價格居然還漲。",
            "Conflux确认主网出块异常,将发布紧急hardfork修复", summary)
        self.assertIsNotNone(hit)
        self.assertIn("同時", hit)

    def test_true_simultaneous_source_is_allowed(self):
        self.assertIsNone(m.MultiLLMEngine._source_relation_conflict(
            "Upbit and Bithumb 同時暂停 $CYBER 充提，交易仍正常。",
            "Upbit and Bithumb suspend CYBER deposits and withdrawals"))

    def test_true_collaboration_source_is_allowed(self):
        self.assertIsNone(m.MultiLLMEngine._source_relation_conflict(
            "Cboe 與 Ondo 聯手探索美國代幣化股票交易場。",
            "Cboe and Ondo Explore US Venue for Tokenized Stocks"))

    def test_sequential_source_without_coordination_is_allowed(self):
        self.assertIsNone(m.MultiLLMEngine._source_relation_conflict(
            "Coinone 也暂停了 $CFX 充提，此前 Upbit 和 Bithumb 已采取相同措施。",
            "继Upbit和Bithumb后,Coinone也暂停CFX充提"))

    def test_quality_gate_uses_source_summary(self):
        content = ("三家韓國交易所同時掐掉 $CFX 充提，價格反倒上漲，"
                   "交易照跑，關的只是充提那道門。官方說沒增發也沒攻擊，"
                   "先盯修復公告和恢復時間。")
        summary = "此前，Upbit、Bithumb 和 Coinone 已因 Conflux 网络出块延迟暂停 CFX 充提。"
        ok, reason = m.MultiLLMEngine._passes_quality_gate(
            content, source_title="Conflux确认主网出块异常", source_summary=summary)
        self.assertFalse(ok)
        self.assertIn("关系夸大", reason)

    def test_quality_gate_uses_source_title(self):
        content = ("Coinone 也暂停了 $CFX 充提，三家韓國交易所聯手掐了充提，"
                   "價格反倒上漲，交易照跑，關的只是充提那道門。"
                   "官方說沒增發也沒攻擊，先盯修復公告和恢復時間。")
        src = "继Upbit和Bithumb后,Coinone也暂停CFX充提"
        ok, reason = m.MultiLLMEngine._passes_quality_gate(content, source_title=src)
        self.assertFalse(ok)
        self.assertIn("关系夸大", reason)
        ok2, _ = m.MultiLLMEngine._passes_quality_gate(content)
        self.assertTrue(ok2, "不传源标题时保持旧行为，避免既有调用回归")


if __name__ == "__main__":
    unittest.main()
