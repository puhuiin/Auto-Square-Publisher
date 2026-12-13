# -*- coding: utf-8 -*-
"""
R930 离线单测：源停放**到期后无法重新武装** ⇒ 故障源被每轮无限重试。

事故（生产实锤，12-05→12-12 连续 8 天）：
  CoinDesk 被 429 后，本地状态记了 `parked_until`（12h 限流专用停放），
  但**到期后再也没有停放过** ⇒ 每天 54 次请求（≈ 每轮一次），连续 8 天。
  ⇒ R926 的"429 专用 12h 停放"从未真正生效过。

根因（两侧配合出的死结）：
  ① main.py 侧：停放到期时用 `info.pop("parked_until")` 表达「连续链重启」；
  ② 合并侧：`scripts/git_state_merge.py` 的通用 merge_state 是**并集**
     （标量取大、缺失键让位给远端非 None 值）：
       · 远端那个**已过期的** parked_until 每轮都被复活 ⇒ 每轮都重新判定"到期"
         ⇒ fails 永远停在 1、**停放永远无法重新武装**；
       · 远端旧的 fails=3 也被"取大"复活 ⇒ 下一轮单点失败就直接停放。
  ⇒ 修法（R930）：把"链起点"显式记成时间戳 `chain_at`，
    链死没死看 chain_at 与 parked_until 的先后；合并侧对这两个键改用
    **链感知合并**（死链的计数一律作废）。

独立文件（沿用 test_metrics_report.py 的做法），CI 的
`unittest discover -s tests -p "test_*.py"` 自动纳入。
"""
import datetime as dt
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import main as m  # noqa: E402
import git_state_merge as gsm  # noqa: E402


class _FakeClock:
    """可控时钟：main.py 用 `datetime.now(timezone.utc)`，这里替换成可推进的假时钟。"""

    def __init__(self, start: dt.datetime):
        self.now_value = start

    def advance(self, hours: float):
        self.now_value = self.now_value + dt.timedelta(hours=hours)

    def __call__(self, *a, **kw):
        return self.now_value


class _FakeDatetime:
    """替代 main.datetime：now() 可控，其余（fromisoformat/strptime）转发给真类。"""

    _real = dt.datetime

    def __init__(self, clock: _FakeClock):
        self._clock = clock

    def now(self, tz=None):
        return self._clock.now_value if tz else self._clock.now_value.replace(tzinfo=None)

    def fromisoformat(self, s):
        return self._real.fromisoformat(s)

    def strptime(self, *a, **kw):
        return self._real.strptime(*a, **kw)


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat()


class _StateHarness:
    """把 main.intel_state_update 换成内存字典，并模拟"本地写 → 合并 → 远端"的循环。"""

    def __init__(self, remote_feed_health=None, remote_publish_park=None):
        self.local = {}
        self.remote = {"_feed_health": dict(remote_feed_health or {}),
                       "_publish_park": dict(remote_publish_park or {})}

    def state_update(self, key, mutate_fn, default=None):
        cur = self.local.get(key)
        if cur is None:
            cur = self.remote.get(key, default)
        new = mutate_fn(cur)
        self.local[key] = new
        return new

    def state_get(self, key, default=None):
        cur = self.local.get(key)
        if cur is None:
            cur = self.remote.get(key, default)
        return cur

    def pull_remote(self):
        """模拟新一轮开始：工作区拿到合并后的远端状态。"""
        self.local = dict(self.remote)

    def commit(self, now=None):
        """模拟一轮结束：把本地与远端合并（链感知），并写回远端。

        ★ now 必须显式传：合并侧要判断"停放是否已到期"，若用墙上时钟，
          测试结果会随当天时间漂移（本轮就撞上过一次：19:00 的停放在
          18:46 跑时还没到期，断言全反）。
        """
        for key in ("_feed_health", "_publish_park"):
            r = self.remote.get(key) or {}
            l = self.local.get(key) or {}
            self.remote[key] = gsm._merge_chain_state(r, l, now=now)
            self.local[key] = self.remote[key]


class TestR930FeedParkRearm(unittest.TestCase):
    """★★ R930：停放到期后必须能重新武装。"""

    NAME = "CoinDesk (权威宏观与机构)"

    # ---------- ① 链语义：到期 ⇒ 新链、计数归零 ----------
    def test_expired_park_starts_new_chain(self):
        h = _StateHarness()
        fetcher = m.NewsFetcher()
        clock = _FakeClock(dt.datetime(2026, 12, 10, 8, 0, tzinfo=dt.timezone.utc))
        with patch.object(m, "intel_state_update", h.state_update), \
             patch.object(m, "intel_state_get", h.state_get), \
             patch.object(m, "datetime", _FakeDatetime(clock)):
            # 连续失败 3 次 ⇒ 停放
            for _ in range(3):
                fetcher._feed_record(self.NAME, ok=False, park_hours=12)
            info = h.local["_feed_health"][self.NAME]
            self.assertEqual(info["fails"], 3)
            self.assertTrue(info.get("parked_until"))
            # 停放 12h 后到期
            clock.advance(13)
            fetcher._feed_record(self.NAME, ok=False, park_hours=12)
            info = h.local["_feed_health"][self.NAME]
            self.assertEqual(info["fails"], 1,
                             "停放到期后第一次失败必须是新链的第 1 次（旧实现会停在 1 且永不重新武装）")
            # ★ 到期后旧 parked_until **保留**（它要参与链判定；
            #   删掉它会被远端复活 ⇒ 正是本轮修的那个坑）⇒ 断言"不再处于停放中"
            self.assertFalse(fetcher._feed_is_parked(self.NAME, health=h.local["_feed_health"]),
                             "停放已到期，不该还处于停放状态")
            self.assertTrue(info.get("chain_at"))

    # ---------- ② 生产现场状态（CoinDesk 形状）必须能自愈 ----------
    def test_legacy_stale_state_recovers(self):
        """★ 生产实测形状：fails=3 + 已过期的 parked_until + 无 chain_at
        （旧实现删掉该键、被远端复活 ⇒ 永远卡在这个形状）。"""
        stale = {"fails": 3,
                 "parked_until": "2026-12-05T06:03:33.490689+00:00",
                 "last_fail": "2026-12-12T17:43:39.523175+00:00"}
        h = _StateHarness(remote_feed_health={self.NAME: stale})
        fetcher = m.NewsFetcher()
        clock = _FakeClock(dt.datetime(2026, 12, 12, 18, 0, tzinfo=dt.timezone.utc))
        with patch.object(m, "intel_state_update", h.state_update), \
             patch.object(m, "intel_state_get", h.state_get), \
             patch.object(m, "datetime", _FakeDatetime(clock)):
            h.pull_remote()
            fetcher._feed_record(self.NAME, ok=False, park_hours=12)
            h.commit(now=clock.now_value)
            info = h.remote["_feed_health"][self.NAME]
            self.assertEqual(info["fails"], 1,
                             "旧链的 3 次必须作废，不能复活成新链的计数")
            # 再失败 2 次 ⇒ 第 3 次重新停放（这才是「重新武装」）
            for _ in range(2):
                h.pull_remote()
                fetcher._feed_record(self.NAME, ok=False, park_hours=12)
                h.commit(now=clock.now_value)
            info = h.remote["_feed_health"][self.NAME]
            self.assertEqual(info["fails"], 3)
            self.assertTrue(info.get("parked_until"))
            self.assertGreater(info["parked_until"], "2026-12-12T18:00",
                               "停放必须被重新武装成新的窗口（旧实现停在 12-05 的旧值）")

    # ---------- ③ 24 小时轮询仿真：请求数必须有界 ----------
    def test_daily_request_count_is_bounded(self):
        """★ 生产症状：停放失效 ⇒ 72 轮（20 分钟一轮）里每轮都打一次。
        修复后：一个 12h 窗口内只应有"3 次宽限 + 1 次到期探测"量级的请求。"""
        h = _StateHarness()
        fetcher = m.NewsFetcher()
        clock = _FakeClock(dt.datetime(2026, 12, 10, 0, 0, tzinfo=dt.timezone.utc))
        attempts = 0
        with patch.object(m, "intel_state_update", h.state_update), \
             patch.object(m, "intel_state_get", h.state_get), \
             patch.object(m, "datetime", _FakeDatetime(clock)):
            for i in range(72):          # 72 轮 × 20 分钟 = 24 小时
                h.pull_remote()
                health = h.remote.get("_feed_health") or {}
                if not fetcher._feed_is_parked(self.NAME, health=health):
                    attempts += 1        # 这一轮真的去抓了
                    fetcher._feed_record(self.NAME, ok=False, park_hours=12)
                h.commit(now=clock.now_value)
                clock.advance(20 / 60.0)
        self.assertLessEqual(attempts, 8,
                             "24 小时内的实际请求数应被停放压到个位数（旧实现是 72）")
        self.assertGreaterEqual(attempts, 3,
                                "宽限期语义要保留：到期后仍应给 3 次机会")

    # ---------- ④ 合并侧：链感知 ----------
    def test_merge_drops_dead_chain_count(self):
        remote = {self.NAME: {"fails": 3,
                               "parked_until": "2026-12-05T06:03:33+00:00",
                               "last_fail": "2026-12-12T17:43:39+00:00"}}
        local = {self.NAME: {"fails": 1,
                              "chain_at": "2026-12-12T18:00:00+00:00",
                              "parked_until": "2026-12-05T06:03:33+00:00",
                              "last_fail": "2026-12-12T18:00:00+00:00"}}
        out = gsm._merge_chain_state(remote, local,
                                     now=dt.datetime(2026, 12, 12, 18, 30, tzinfo=dt.timezone.utc))
        e = out[self.NAME]
        self.assertEqual(e["fails"], 1,
                         "远端旧链的 3 次必须作废（通用 max-wins 会复活成 3）")
        self.assertEqual(e["chain_at"], "2026-12-12T18:00:00+00:00")

    def test_merge_keeps_alive_chain_count(self):
        """同一条链（chain_at > parked_until）内的计数照常取大。"""
        remote = {self.NAME: {"fails": 2, "chain_at": "2026-12-12T18:00:00+00:00",
                               "last_fail": "2026-12-12T18:10:00+00:00"}}
        local = {self.NAME: {"fails": 1, "chain_at": "2026-12-12T18:00:00+00:00",
                              "last_fail": "2026-12-12T18:20:00+00:00"}}
        out = gsm._merge_chain_state(remote, local,
                                     now=dt.datetime(2026, 12, 12, 18, 30, tzinfo=dt.timezone.utc))
        self.assertEqual(out[self.NAME]["fails"], 2)

    def test_merge_zeroes_count_when_chain_dead(self):
        """链已死（chain_at == parked_until，即停放期间）⇒ 计数归零，
        但**停放本身必须保留**（parked_until 不得丢）。"""
        remote = {self.NAME: {"fails": 3,
                               "chain_at": "2026-12-12T19:00:00+00:00",
                               "parked_until": "2026-12-12T19:00:00+00:00",
                               "last_fail": "2026-12-12T18:00:00+00:00"}}
        now = dt.datetime(2026, 12, 12, 20, 0, tzinfo=dt.timezone.utc)   # 停放已到期
        out = gsm._merge_chain_state(remote, {}, now=now)
        e = out[self.NAME]
        self.assertEqual(e["fails"], 0)
        self.assertEqual(e["parked_until"], "2026-12-12T19:00:00+00:00",
                         "停放记录本身不能丢（它是判据的一部分）")

    def test_merge_intel_uses_chain_merge_for_feed_health(self):
        """★ 接线守卫：merge_intel 必须对这两个键走链感知合并，
        而不是通用 merge_state（否则修了函数没接上）。"""
        import inspect
        src = inspect.getsource(gsm.merge_intel)
        self.assertIn("_merge_chain_state", src)
        self.assertIn("_feed_health", src)
        self.assertIn("_publish_park", src)

    def test_merge_intel_end_to_end_drops_stale_count(self):
        """★ 行为级接线测试（只 grep 源码不够——把接线拆了它照样全绿）：
        真的跑一遍 merge_intel：远端是"现场形状"的旧状态（fails=3 + 已过期停放、
        无 chain_at），本地是新一轮写出的新链（fails=1 + chain_at），
        合并后 fails 必须是 1（旧链的 3 次不能复活）。

        ⚠️ 时间戳必须**相对 now**：merge_intel 内部 _gc_streak_state 用墙上时钟，
        6h 窗口外且非停放中的条目会被 GC 丢弃 ⇒ 夹具写死固定时间会在窗口过期后
        KeyError（12-13 03:08 CI 实证：R930 验证时 last_fail 仅 1.7h 前，8 小时后
        9.4h ⇒ CI 从绿变红，此前一直误以为"双绿"）。"""
        import json
        import tempfile
        now = dt.datetime.now(dt.timezone.utc)
        park_old = (now - dt.timedelta(hours=30)).isoformat()    # 过期停放（仍参与链判定）
        remote_last = (now - dt.timedelta(hours=2)).isoformat()  # 远端旧链最后失败（窗口内）
        local_chain = (now - dt.timedelta(hours=1)).isoformat()  # 本地新链起点
        local_last = now.isoformat()                             # 本地新链最后失败
        remote = {"last_updated": now.isoformat(),
                  "_feed_health": {self.NAME: {"fails": 3,
                                              "parked_until": park_old,
                                              "last_fail": remote_last}}}
        local = {"last_updated": now.isoformat(),
                 "_feed_health": {self.NAME: {"fails": 1,
                                             "chain_at": local_chain,
                                             "parked_until": park_old,
                                             "last_fail": local_last}}}
        with tempfile.TemporaryDirectory() as d:
            snap = os.path.join(d, "snap")
            os.makedirs(snap)
            remote_path = os.path.join(d, "campaign_intel.json")
            local_path = os.path.join(snap, "campaign_intel.json")
            with open(remote_path, "w", encoding="utf-8") as f:
                json.dump(remote, f)
            with open(local_path, "w", encoding="utf-8") as f:
                json.dump(local, f)
            # ★ 第一个参数是**本地快照的文件路径**（CLI 传的是 `<dir>/campaign_intel.json`）
            #   —— 传目录会被 load_obj 静默吞掉（读目录抛异常→None）⇒ 本地侧整份丢失、
            #   测试变成空跑（本轮就踩过：单独跑绿、全量跑红，根因是这个）。
            self.assertTrue(gsm.merge_intel(local_path, remote_path))
            merged = json.load(open(remote_path, encoding="utf-8"))
        e = merged["_feed_health"][self.NAME]
        self.assertEqual(e["fails"], 1,
                         "merge_intel 必须走链感知合并：旧链的 3 次不能被复活")
        self.assertEqual(e["chain_at"], local_chain)
        self.assertEqual(e["last_fail"], local_last,
                         "本地侧必须真的被合并进来（否则这个测试是空跑）")

    # ---------- ⑤ 发布侧同款语义 ----------
    def test_publish_park_has_same_chain_semantics(self):
        """发布侧停放是同款结构 ⇒ 必须一起修（否则失败故事被每轮无限重投）。"""
        h = _StateHarness()
        pub = m.SquarePublisher(api_key="")
        clock = _FakeClock(dt.datetime(2026, 12, 10, 8, 0, tzinfo=dt.timezone.utc))
        nid = "news-abc-123"
        with patch.object(m, "intel_state_update", h.state_update), \
             patch.object(m, "intel_state_get", h.state_get), \
             patch.object(m, "datetime", _FakeDatetime(clock)):
            for _ in range(pub.PUBLISH_PARK_THRESHOLD):
                pub._publish_record(nid, ok=False)
            info = h.local["_publish_park"][nid]
            self.assertTrue(info.get("parked_until"))
            clock.advance(pub.PUBLISH_PARK_HOURS + 1)
            pub._publish_record(nid, ok=False)
            info = h.local["_publish_park"][nid]
            self.assertEqual(info["fails"], 1,
                             "发布侧同样必须在新链上从 1 重新计数")
            self.assertTrue(info.get("chain_at"))

    # ---------- ⑥ 回归：成功复位（R751）仍然有效 ----------
    def test_success_reset_still_clears_chain(self):
        """★ R751 的"成功复位"语义不能被 R930 破坏：
        成功一次 ⇒ 失败链被切断 ⇒ 下一轮失败是新链的第 1 次。"""
        h = _StateHarness()
        fetcher = m.NewsFetcher()
        clock = _FakeClock(dt.datetime(2026, 12, 10, 8, 0, tzinfo=dt.timezone.utc))
        with patch.object(m, "intel_state_update", h.state_update), \
             patch.object(m, "intel_state_get", h.state_get), \
             patch.object(m, "datetime", _FakeDatetime(clock)):
            fetcher._feed_record(self.NAME, ok=False)
            fetcher._feed_record(self.NAME, ok=False)
            fetcher._feed_record(self.NAME, ok=True)
            fetcher._feed_record(self.NAME, ok=False)
            info = h.local["_feed_health"][self.NAME]
            self.assertEqual(info["fails"], 1)
            self.assertGreater(info.get("reset_at", ""), "")

    # ---------- ⑦ 状态形状守卫 ----------
    def test_chain_at_is_written_on_failures(self):
        """chain_at 是这次修复的载体：失败时必须写、且是时间戳。"""
        h = _StateHarness()
        fetcher = m.NewsFetcher()
        clock = _FakeClock(dt.datetime(2026, 12, 10, 8, 0, tzinfo=dt.timezone.utc))
        with patch.object(m, "intel_state_update", h.state_update), \
             patch.object(m, "intel_state_get", h.state_get), \
             patch.object(m, "datetime", _FakeDatetime(clock)):
            fetcher._feed_record(self.NAME, ok=False)
            info = h.local["_feed_health"][self.NAME]
            self.assertIn("chain_at", info)
            self.assertTrue(_ts_parse_ok(info["chain_at"]))


def _ts_parse_ok(v):
    try:
        dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return True
    except Exception:
        return False


if __name__ == "__main__":
    unittest.main(verbosity=2)
