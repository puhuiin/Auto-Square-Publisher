# -*- coding: utf-8 -*-
"""R944：情报刷新 finish=length 的预算封顶必须高于思考链消耗。

生产实锤 12-13 05:31Z–05:40Z：4500 封顶被 deepseek-v4.1-flash / openrouter/free
连续吃满（usage 5685/5668，completion 打满 4500），3 通道 6 次调用 510.9s 后失败，
随后 2h 退避、活动标签降级。这里锁：推理通道封顶 12000、非推理 6000，
且每通道最多 2 次调用（不因扩容变成无限重试）。
"""
import os
import sys
import unittest
from unittest.mock import MagicMock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

VALID = ('{"active_tags": ["#Write2Earn", "#BinanceSquare"], '
         '"incentivized_tokens": ["$BNB", "$BTC"], "strategy_guidance": "追活动热度"}')


def _resp(content="", finish="length"):
    return MagicMock(choices=[MagicMock(message=MagicMock(content=content), finish_reason=finish)])


class _RecordingClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.chat = MagicMock()
        self.chat.completions.create.side_effect = self._create

    def _create(self, **kwargs):
        self.calls.append(kwargs.get("max_tokens"))
        return self.responses.pop(0)


def _engine(name, model, responses):
    cfg = m.LLMProviderConfig(name, "https://x", "k", model)
    client = _RecordingClient(responses)
    eng = MagicMock()
    eng._ordered_providers.return_value = [cfg]
    eng._get_client.return_value = client
    return eng, client


class TestR944IntelBudget(unittest.TestCase):
    def test_reasoning_channel_escalates_to_12000(self):
        eng, client = _engine("Preset-opencsg", "deepseek-v4.1-flash-1017",
                              [_resp(), _resp(VALID, "stop")])
        intel = m.CampaignScanner.analyze_with_ai(eng, ["t1"])
        self.assertIsNotNone(intel)
        self.assertEqual(client.calls, [1600, 12000])

    def test_non_reasoning_channel_escalates_to_6000(self):
        eng, client = _engine("stub", "gpt-4o",
                              [_resp(), _resp(VALID, "stop")])
        self.assertIsNotNone(m.CampaignScanner.analyze_with_ai(eng, ["t1"]))
        self.assertEqual(client.calls, [900, 6000])

    def test_persistent_length_stops_after_two_calls(self):
        eng, client = _engine("Preset-opencsg", "deepseek-v4.1-flash-1017",
                              [_resp(), _resp(), _resp()])
        self.assertIsNone(m.CampaignScanner.analyze_with_ai(eng, ["t1"]))
        self.assertEqual(client.calls, [1600, 12000])

    def test_cap_is_not_lowered_by_second_channel(self):
        """前一个通道失败后，下一通道仍从自己的起点开始、封顶不缩短。"""
        a_cfg = m.LLMProviderConfig("Preset-opencsg", "https://x", "k", "deepseek-v4.1-flash-1017")
        b_cfg = m.LLMProviderConfig("stub", "https://x", "k", "gpt-4o")
        a_cli = _RecordingClient([_resp(), _resp()])
        b_cli = _RecordingClient([_resp(VALID, "stop")])
        eng = MagicMock()
        eng._ordered_providers.return_value = [a_cfg, b_cfg]
        eng._get_client.side_effect = [a_cli, b_cli]
        self.assertIsNotNone(m.CampaignScanner.analyze_with_ai(eng, ["t1"]))
        self.assertEqual(a_cli.calls, [1600, 12000])
        self.assertEqual(b_cli.calls, [900])


if __name__ == "__main__":
    unittest.main()
