# -*- coding: utf-8 -*-
"""R968：路由通道的"预算到顶吐空"要重抽，且首挂不立刻进断路器。

生产实录（2026-12-18：16 次、12-19：7 次，**全部** Preset-openrouter / openrouter/free）：
  `预算 9000（封顶 9000）到顶仍 finish=length 吐空（耗 14838~16701 token）`

为什么这是误判：`openrouter/free` 是聚合路由 —— 每次调用**随机抽一个免费后端**
（R264 的「随机样本独立」）。撞上"思考链吃满 9000"的重推理后端 ⇒ 是这次抽签差，
不是通道坏了。旧实现把它当 R331 的"确定性预算耗尽"处理：首挂即进断路器
（10 分钟起、指数到 4h）且不重抽 ⇒ 12-19 BJ 08:25–09:43 全链都在冷却，
六轮零发布、08 时窗口只剩 1 篇（平时 9~12 篇）。

修复：路由模型命中 `_BudgetExhaustedError` ⇒ ① 写进 `reroll_quality_ok`
（与质量门同款，链尾再抽一次）；② `enter_breaker` 走「fails>=2」那条偶发规则。
非路由模型（具体模型）行为逐条不变。
"""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m


class TestR968RouterBudgetReroll(unittest.TestCase):
    def setUp(self):
        self._orig = m.SymbolValidator._valid_symbols_cache
        m.SymbolValidator._valid_symbols_cache = {"BTC", "ETH"}
        # 全量跑时别的用例可能留下 DRY_RUN=1 ⇒ intel 状态写闸门关闭、
        # `_breaker_state()` 恒空（单跑绿、全量红）。显式清掉并在 tearDown 恢复。
        self._dry = os.environ.get("DRY_RUN")
        os.environ.pop("DRY_RUN", None)
        import tempfile
        self.intel_tmp = tempfile.mktemp(suffix=".json")
        with open(self.intel_tmp, "w", encoding="utf-8") as f:
            f.write("{}")
        self._orig_intel = m.CAMPAIGN_INTEL_FILE
        m.CAMPAIGN_INTEL_FILE = self.intel_tmp

    def tearDown(self):
        m.SymbolValidator._valid_symbols_cache = self._orig
        m.CAMPAIGN_INTEL_FILE = self._orig_intel
        if self._dry is not None:
            os.environ["DRY_RUN"] = self._dry
        if os.path.exists(self.intel_tmp):
            os.remove(self.intel_tmp)

    def _engine(self, models, names=None):
        eng = m.MultiLLMEngine.__new__(m.MultiLLMEngine)
        eng._fail_counts = {}
        eng._clients = {}
        names = names or [f"Preset-{i}" for i in range(len(models))]
        eng.providers = [
            m.LLMProviderConfig(n, "https://x", "k", model)
            for n, model in zip(names, models)
        ]
        return eng

    def _resp(self, content, finish=None):
        r = MagicMock(choices=[MagicMock(message=MagicMock(content=content))])
        r.choices[0].finish_reason = finish
        return r

    def _good_body(self):
        return ("比特币放量突破关键位，$BTC 短线情绪转多，"
                "回调就是上车机会，但别追高，等回踩确认支撑再进，"
                "仓位控制好，止损放在前低下方。")

    def _item(self):
        return {"title": "BTC news", "summary": "Bitcoin surged", "source": "U.Today"}

    def _summarize(self, eng, client):
        with patch.object(eng, "_get_client", return_value=client), \
             patch.object(eng, "_ordered_providers", return_value=eng.providers), \
             patch("time.sleep"), patch.object(m, "append_metrics"):
            out = eng.summarize(self._item(), None, market_context="", token_hints=["BTC"])
        return out

    def test_router_budget_exhaustion_rerolls_to_success(self):
        """路由通道预算到顶吐空 → 链尾重抽一次（随机后端独立）→ 成功"""
        eng = self._engine(["openrouter/free"], names=["Preset-openrouter"])
        client = MagicMock()
        # 首次直跳封顶 3000→9000 共 2 次调用吐空，然后链尾重抽成功
        client.chat.completions.create.side_effect = [
            self._resp(None, "length"),
            self._resp(None, "length"),
            self._resp(self._good_body(), "stop"),
        ]
        out = self._summarize(eng, client)
        self.assertIsNotNone(out, "路由通道预算到顶后应在链尾重抽并救回故事")
        self.assertIn("$BTC", out["content"])
        self.assertEqual(client.chat.completions.create.call_count, 3)

    def test_router_budget_reroll_fail_then_breaker_on_second(self):
        """路由首挂不计断路器；但同一故事重抽再挂 = fails 2 ⇒ 照常进断路器。

        `_breaker_record_failure` 只应在**第二次**失败时被调用一次
        （旧实现首挂即记 ⇒ 10→20→40 分钟指数冷却把整条链锁死）。"""
        eng = self._engine(["openrouter/free"], names=["Preset-openrouter"])
        client = MagicMock()
        # 两轮尝试各 2 次调用（3000→9000 封顶）后仍失败
        client.chat.completions.create.side_effect = [
            self._resp(None, "length"), self._resp(None, "length"),
            self._resp(None, "length"), self._resp(None, "length"),
        ]
        with patch.object(eng, "_breaker_record_failure",
                          wraps=eng._breaker_record_failure) as spy:
            out = self._summarize(eng, client)
        self.assertIsNone(out)
        self.assertEqual(spy.call_count, 1,
                         "首挂不得记断路器；重抽再挂（fails>=2）才记一次")
        self.assertIn("Preset-openrouter", eng._breaker_state())

    def test_concrete_model_budget_exhaustion_still_breakers(self):
        """对照：具体模型（非路由）行为逐条不变——首挂即进断路器"""
        eng = self._engine(["glm-5.3-flash"], names=["Preset-stepfun"])
        client = MagicMock()
        client.chat.completions.create.side_effect = [
            self._resp(None, "length"), self._resp(None, "length"),
        ]
        out = self._summarize(eng, client)
        self.assertIsNone(out)
        self.assertIn("Preset-stepfun", eng._breaker_state(),
                      "具体模型的预算到顶仍是确定性失败：首挂即进断路器")


if __name__ == "__main__":
    unittest.main()
