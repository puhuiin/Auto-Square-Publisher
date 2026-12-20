#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Git 状态同步合并器（GPIO: 用于 GitHub Actions workflow 的 push 前预处理）。

用途：
  每次 workflow 运行结束前，把本地产出的 sent_cache.json / campaign_intel.json 与
  远端最新版本做并集合并，保证任何一方的已发记录与运行时状态都不丢。
  消融交互式 git rebase 冲突，同步流水线 100% 不会 hang。

合并规则：
  - sent_cache.json: 按 id 并集，按 sent_at 排序，截断到最新 500 条
  - campaign_intel.json: 主体键保留 last_updated 较新的一份；"_" 前缀的运行时状态键
    (断路器/源停放/报警节流/兜底图缓存) 递归深合并，标量按时间戳较大者优先
  - metrics.jsonl: 行级去重并集
  - drafts/: 快照中的新草稿按 news_id 后缀去重并回（reset --hard 后远端版已恢复）

快照契约（与 .github/workflows/auto_post.yml 的 cp 必须逐字一致，
两边曾错位导致合并读空快照、本地记录静默丢失）：
  <snapshot_dir>/sent_cache.json
  <snapshot_dir>/campaign_intel.json
  <snapshot_dir>/metrics.jsonl
  <snapshot_dir>/local_drafts/   （drafts/ 下相对结构原样拷贝，含日期子目录）

用法（在仓库根目录）：
  python scripts/git_state_merge.py [本地快照目录]   # 默认 /tmp
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

CACHE_FILE = "sent_cache.json"
INTEL_FILE = "campaign_intel.json"
METRICS_FILE = "metrics.jsonl"
MAX_CACHE_KEEP = 500
_BREAKER_KEY = "_llm_breaker"

# 连续失败/节流状态的合并侧 GC 窗口（小时）。必须与 main.py 同名常量保持一致：
# FEED_PARK_HOURS / PUBLISH_PARK_HOURS = 6（停放窗口）、Notifier._ALERT_THROTTLE_HOURS = 12。
# 语义：连续失败计数只在窗口内有效——并集合并会让本地删除被远端复活，恢复后的
# 旧计数若不被 GC，下一次单点失败就会立即停放（应为 3 次连续）；过期报警时间戳
# 复活会延长节流（生产实证：孤儿键清理后仍存在，即合并侧复活）。
_STREAK_GC_HOURS = 6
_ALERT_GC_HOURS = 12
# 已废弃状态键（与 main.py 的 _ORPHAN_STATE_KEYS 保持同步）：本地清理会被
# 远端并集无限复活，必须在合并侧同步丢弃。
_ORPHAN_STATE_KEYS = ("_last_run_heartbeat",)


def _gc_expired_breaker(state: dict, now=None) -> dict:
    """熔断过期 GC：cooldown_until 已过的条目不再有调度意义（_is_cooled 已判 False），
    合并时丢弃。否则 _llm_breaker 的键只增不减——success-clear 也会被远端旧值并集
    复活（生产实证：b.ai 成功后其过期条目仍躺在同步结果里），fails 计数无限累积。
    只清"已确定过期"：时间戳解析失败的保留（看不懂的不删）；未过期的远端条目保留
    （并发运行的冷却不能丢，安全方向）。"""
    now = now or datetime.now(timezone.utc)
    out = {}
    for name, info in (state or {}).items():
        if not isinstance(info, dict):
            out[name] = info
            continue
        # ★★ R812：**已成功解除的条目直接丢**（cleared_at 新于 last_fail）。
        #   否则并集「本地删、远端未过期 ⇒ 远端胜」会把成功清除复活——生产实证：
        #   10-20 03:31Z openrouter 成功发布，04:03Z/04:15Z 两个运行仍按 07:05Z
        #   冷却跳过它，fails 也永远停在 11。丢掉的只是"已无调度语义"的墓碑，
        #   未过期且未被清除的远端条目仍保留（并发运行的冷却不能丢）。
        cleared = str(info.get("cleared_at") or "")
        last_fail = str(info.get("last_fail") or "")
        if cleared and (not last_fail or cleared >= last_fail):
            continue
        try:
            until = datetime.fromisoformat(str(info.get("cooldown_until", "")))
        except Exception:
            out[name] = info  # 脏时间戳看不懂，保留
            continue
        if until.tzinfo is None:
            out[name] = info  # naive 时间不擅自解释时区（与主模块 _is_cooled 同策略），保留
            continue
        try:
            expired = now >= until
        except Exception:
            out[name] = info
            continue
        if not expired:
            out[name] = info
    return out


def _gc_streak_state(state, window_hours: int, now=None) -> dict:
    """连续失败型状态（_feed_health / _publish_park）合并后 GC：
    - 停放中的条目（parked_until 在未来）无条件保留——停放状态必须跨合并存活；
    - 未停放且 last_fail 超过窗口的条目丢弃："连续失败"只在窗口内有意义，
      恢复后的旧计数被并集复活会让下一次单点失败立即触发停放；
    - 时间戳解析失败的保留（与 _gc_expired_breaker 同策略：看懂才删）。"""
    now = now or datetime.now(timezone.utc)
    out = {}
    for name, info in (state or {}).items():
        if not isinstance(info, dict):
            out[name] = info
            continue
        parked = False
        try:
            until = datetime.fromisoformat(str(info.get("parked_until", "")))
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            parked = now < until
        except Exception:
            parked = False
        if parked:
            out[name] = info
            continue
        try:
            last_fail = datetime.fromisoformat(str(info.get("last_fail", "")))
            if last_fail.tzinfo is None:
                last_fail = last_fail.replace(tzinfo=timezone.utc)
            if now - last_fail > timedelta(hours=window_hours):
                continue  # 超窗旧计数：丢弃
        except Exception:
            pass  # 看不懂的时间戳：保留
        out[name] = info
    return out


def _gc_alert_state(state, window_hours: int, now=None) -> dict:
    """报警节流状态合并后 GC：时间戳超过节流窗口的条目丢弃。
    节流窗口外的记录已无冷却意义，被并集复活会让下一轮误判仍在节流。"""
    now = now or datetime.now(timezone.utc)
    out = {}
    for key, ts in (state or {}).items():
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if now - dt > timedelta(hours=window_hours):
                continue
        except Exception:
            pass
        out[key] = ts
    return out


def _gc_refresh_fail(entry, now=None) -> dict:
    """情报刷新失败退避的合并侧 GC：cooldown_until 已过的条目清零。
    并集会让成功刷新后的本地清空被远端旧值复活——未过期的冷却复活会让机器人
    明明能刷新却继续沿用陈旧情报 2 小时（生产实证：05:23Z 刷新成功后文件里
    仍躺着 05:05Z 的过期冷却值，即并集复活的实锤）。看不懂的时间戳保留。"""
    now = now or datetime.now(timezone.utc)
    if not isinstance(entry, dict):
        return entry
    try:
        until = datetime.fromisoformat(str(entry.get("cooldown_until", "")))
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        if now >= until:
            return {}  # 已过期：清零（等价于成功刷新后的状态）
    except Exception:
        pass  # 看不懂：保留
    return entry


def atomic_write_text(path, text: str) -> None:
    """崩溃安全写盘：同目录 tmp + os.replace（与 main._atomic_write_text 同语义，
    此脚本独立运行不 import 主模块，故小段重复）。
    合并写半截会把已同步的状态损坏后推上远端，比本地崩溃更严重。"""
    tmp = f"{path}.tmp"
    try:
        Path(tmp).write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise


def load_list(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("sent_ids", [])
    except Exception:
        pass
    return []


def load_obj(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _pick_scalar(va, vb):
    """标量择优：可比较取较大；异构类型（int vs str）取 str 化后较大者。

    py3 的 max() 比较异构类型直接抛 TypeError，而本脚本在 workflow 里是
    状态落盘的最后一道防线——它一崩，整轮的 sent_cache / 断路器状态全丢，
    下轮必然重复发帖。故比较必须永不抛异常且结果确定（可复现地选同一侧）。
    """
    try:
        return max(va, vb)
    except TypeError:
        return max((va, vb), key=lambda x: str(x))


def _sort_key(value) -> str:
    """排序键一律字符串化：脏数据里的 None/int 混进时间戳列会 TypeError 崩脚本"""
    return str(value or "")


def merge_state(a: dict, b: dict) -> dict:
    """递归深合并：dict 递归，None 让位给非 None，标量按"较大者优先"（ISO 时间戳字典序==时间序）"""
    out = {}
    for k in set(a) | set(b):
        va, vb = a.get(k), b.get(k)
        if isinstance(va, dict) and isinstance(vb, dict):
            out[k] = merge_state(va, vb)
        elif va is None:
            out[k] = vb
        elif vb is None:
            out[k] = va
        elif isinstance(va, list) or isinstance(vb, list):
            out[k] = va if (va is not None and (not isinstance(vb, list) or len(va) >= len(vb or []))) else vb
        else:
            out[k] = _pick_scalar(va, vb)
    return out


# ══════════════════════════════════════════════════════════════════════
# ★★ R930：连续失败型状态（`_feed_health` / `_publish_park`）的**链感知**合并
#
# 为什么通用 merge_state 不行：
#   通用合并对标量"取大"、对缺失键"让位给非 None" ⇒
#     ① `fails` 只会变大，**永远清不掉**；
#     ② 旧实现用"删掉 parked_until"表达「停放到期 ⇒ 连续链重启」，
#        而删掉的键会被远端旧值**复活** ⇒ 每轮都重新判定"到期"
#        ⇒ fails 永远停在 1、**停放永远无法重新武装**。
#   生产实证（12-05→12-12）：CoinDesk 停放到期后再未武装，每天 54 次请求、
#   连续 8 天 ⇒ R926 的"429 专用 12h 停放"从未真正生效过。
#
# 链语义（R930，与 main.py 同款判据）：
#   · `chain_at` = 当前连续链的起点（第一次失败的时刻；停放结束时置为停放终点）；
#   · 链**已死** = 没有 chain_at，或 chain_at <= parked_until（停放结束时链即止）；
#   · 链**还活着** = chain_at > parked_until（停放结束后已经开始的新链）。
#   ⇒ 合并时：先各自算"本侧计数在本侧链上还成不成立"，死链的计数一律作废，
#     再取存活链的较大值；chain_at / parked_until 取较新的时间戳。
#     这样"旧链的 3 次"不会被复活成"新链的第 3 次"，停放得以重新武装。
# ══════════════════════════════════════════════════════════════════════


def _ts_parse(v):
    """时间戳字符串 → aware datetime；解析不了返回 None（看不懂就不删）。"""
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except Exception:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def _chain_side(entry, now=None):
    """返回 (chain_at, parked_until, fails_effective)：本侧计数在本侧链上是否成立。

    判据（R930，与 main.py 同款）：
      · **从未停放**（无 parked_until）⇒ 计数有效（一条从没停过的活链；
        旧状态没有 chain_at 也归这里——否则"连续失败 2 次、尚未停放"的源
        会因为补字段而把计数清零，反而更容易被停放 ⇒ 反向劣化）。
      · **停放中**（now < parked_until）⇒ 计数有效（它就是触发这次停放的那条链）。
      · **停放已到期**（now >= parked_until）⇒ 只有 chain_at > parked_until
        才算新链；否则旧链已死在停放结束处 ⇒ 计数作废。
    """
    now = now or datetime.now(timezone.utc)
    if not isinstance(entry, dict):
        return None, None, 0
    chain_at = entry.get("chain_at")
    parked_until = entry.get("parked_until")
    cdt = _ts_parse(chain_at)
    pdt = _ts_parse(parked_until)
    if pdt is None:
        valid = True                       # 从没停放 ⇒ 计数有效
    elif now < pdt:
        valid = True                       # 停放中 ⇒ 计数有效（诊断要用）
    else:
        valid = cdt is not None and cdt > pdt   # 停放已到期 ⇒ 只有新链的计数有效
    try:
        fails = int(entry.get("fails", 0) or 0)
    except (TypeError, ValueError):
        fails = 0
    return chain_at, parked_until, (fails if valid else 0)


def _merge_chain_state(remote: dict, local: dict, now=None) -> dict:
    """连续失败型状态的链感知合并（R930）：逐条按"链"合并，而不是按标量取大。"""
    now = now or datetime.now(timezone.utc)
    out = {}
    for name in set(remote or {}) | set(local or {}):
        r = (remote or {}).get(name)
        l = (local or {}).get(name)
        r_chain, r_park, r_fails = _chain_side(r, now)
        l_chain, l_park, l_fails = _chain_side(l, now)
        # chain_at / parked_until 取较新的时间戳（max-wins 对时间戳是安全的）
        chain_at = _pick_scalar(r_chain, l_chain) if (r_chain and l_chain) else (r_chain or l_chain)
        parked_until = _pick_scalar(r_park, l_park) if (r_park and l_park) else (r_park or l_park)
        # 计数：只认"本侧链上还成立"的那一侧；若两侧都成立，取较大（同一链内计数单调）。
        # ★ 这里**不再**另加一条"合并后链死就归零"的终局规则：它与上面的
        #   逐侧判定完全冗余（变异演练实测：删掉它 10 个用例仍全绿 ⇒ 它从没承重），
        #   而且在"两侧分别有效、合并后组合成死链"时会误清合法计数。
        #   链死后的归零由 main.py 侧在真正发生失败时完成（那里有 now 的实时判断）。
        fails = max(r_fails, l_fails)
        entry = {}
        if isinstance(r, dict):
            entry.update(r)
        if isinstance(l, dict):
            entry.update(l)
        entry["fails"] = fails
        if chain_at:
            entry["chain_at"] = chain_at
        if parked_until:
            entry["parked_until"] = parked_until
        else:
            entry.pop("parked_until", None)
        out[name] = entry
    return out


# ★★ R975：时间戳列表型状态键（`main.py` 的 `_FLOOR_HITS_KEY` / `_BYPASS_HITS_KEY`）
#   合并必须用**并集**，不能用 merge_state 的"取较长 list"规则（见 merge_intel 注释）。
_HIT_STAMP_KEYS = ("_floor_hits", "_bypass_hits")


def _merge_hit_stamps(a, b) -> dict:
    """`{token: [iso 时间戳...]}` 并集合并：去重 + 升序 + 每币留最新 8 条（纯函数）。

    ⚠️ 不能用 merge_state 的 list 规则（取较长者）：main 写前按窗口 prune ⇒
    本地列表通常比远端旧列表短 ⇒ 旧值胜出、新戳丢失（R975 生产实录）。"""
    out = {}
    for src in (a, b):
        if not isinstance(src, dict):
            continue
        for tok, stamps in src.items():
            if not isinstance(stamps, list):
                continue
            key = str(tok).upper()
            cur = out.setdefault(key, [])
            for s in stamps:
                if isinstance(s, str) and s and s not in cur:
                    cur.append(s)
    return {k: sorted(v)[-8:] for k, v in out.items() if v}


def merge_sent_cache(local_snapshot_path: str, remote_path: str) -> int:
    """并集远端+本地 sent_cache，返回合并后总条数。

    R9：同一 id 出现两条时取 `sent_at` **较新**的那条。旧实现 `union[id] = item`
    按遍历顺序（远端在前、本地在后）覆盖，等于"本地快照必胜"——本地若是较早的
    序列化版本，就会把远端更新的记录顶掉，`count_since` / `token_posts_since`
    的 24h 窗口随之回退（配额与单币限流都会算错）。
    """
    union = {}
    for item in load_list(remote_path) + load_list(local_snapshot_path):
        if not (isinstance(item, dict) and item.get("id")):
            continue
        prev = union.get(item["id"])
        if prev is None or _sort_key(item.get("sent_at")) >= _sort_key(prev.get("sent_at")):
            union[item["id"]] = item
    merged = sorted(union.values(), key=lambda x: _sort_key(x.get("sent_at")))[-MAX_CACHE_KEEP:]
    atomic_write_text(remote_path, json.dumps(merged, ensure_ascii=False, indent=2))
    return len(merged)


def merge_intel(local_snapshot_path: str, remote_path: str) -> bool:
    """主体取较新，状态键深合并。返回是否有内容。"""
    versions = [v for v in (load_obj(remote_path), load_obj(local_snapshot_path)) if v]
    if not versions:
        return False
    best = dict(max(versions, key=lambda d: _sort_key(d.get("last_updated"))))
    states = [{k: v for k, v in ver.items() if k.startswith("_")} for ver in versions]
    merged_state = merge_state(states[0], states[1] if len(states) > 1 else {})
    # ★★ R930：连续失败型状态**不能**用通用 merge_state（标量取大 ⇒ fails 永不清零、
    #   删除的 parked_until 被远端复活 ⇒ 停放永不重新武装）。这两个键改用链感知合并。
    for chain_key in ("_feed_health", "_publish_park"):
        r_chain = states[0].get(chain_key) if isinstance(states[0].get(chain_key), dict) else {}
        l_chain = states[1].get(chain_key) if len(states) > 1 and isinstance(states[1].get(chain_key), dict) else {}
        if r_chain or l_chain:
            merged_state[chain_key] = _merge_chain_state(r_chain, l_chain)
    # ★★ R975：时间戳列表型状态（`_floor_hits` / `_bypass_hits`）**不能**用通用
    #   `merge_state` 的 list 规则（取较长者）。main 写前按窗口 prune 会让本地列表
    #   比远端旧列表**短** ⇒ 合并时远端旧值胜出 ⇒ **新时间戳永远写不进去**。
    #   生产实证（12-20 origin campaign_intel.json）：`_floor_hits` 里 BTC 还是 12-13
    #   的两条、SOL 12-14、USDC 12-17；而 12-20 当天有 11 次保底放行，state 里一条
    #   12-20 的都没有 ⇒ `_floor_hits_recent` 恒 0 ⇒ R961/R963 的节奏窗口**从未生效**
    #   （`token_limit_floor_denied` / `token_limit_bypass_denied` 至今全 0）。
    #   ⇒ 这两键改为**并集去重 + 每币留最新 8 条**（与 main `_floor_hits_prune`
    #     的 `kept[-8:]` 同界）；旧值仍留在并集里但 main 读时按窗口 prune 会滤掉。
    for _hk in _HIT_STAMP_KEYS:
        _r = states[0].get(_hk) if isinstance(states[0].get(_hk), dict) else {}
        _l = (states[1].get(_hk)
              if len(states) > 1 and isinstance(states[1].get(_hk), dict) else {})
        if _r or _l:
            merged_state[_hk] = _merge_hit_stamps(_r, _l)
    if isinstance(merged_state.get(_BREAKER_KEY), dict):
        merged_state[_BREAKER_KEY] = _gc_expired_breaker(merged_state[_BREAKER_KEY])
    # R86：并集语义会让本地删除被远端复活（孤儿键清理后仍存在的根因）。
    # 断路器此前已有 _gc_expired_breaker 同款教训，这里补齐其余状态通道：
    # 废弃键直接丢弃；连续失败/节流状态按窗口 GC（停放中的条目无条件保留）。
    for orphan in _ORPHAN_STATE_KEYS:
        merged_state.pop(orphan, None)
    for key in ("_feed_health", "_publish_park"):
        if isinstance(merged_state.get(key), dict):
            merged_state[key] = _gc_streak_state(merged_state[key], _STREAK_GC_HOURS)
    if isinstance(merged_state.get("_alert_state"), dict):
        merged_state["_alert_state"] = _gc_alert_state(merged_state["_alert_state"], _ALERT_GC_HOURS)
    # R93：情报刷新失败退避是最后一个未 GC 的冷却型 _ 键——过期的冷却值被
    # 并集复活虽不改变"已过期"的判定结果，但会永久滞留文件误导排障；
    # 未过期的复活则会让机器人明明能刷新却沿用陈旧情报 2 小时。
    if "_intel_refresh_fail" in merged_state:
        merged_state["_intel_refresh_fail"] = _gc_refresh_fail(
            merged_state["_intel_refresh_fail"])
    best.update(merged_state)
    # R87：孤儿键必须同时从 best 移除——best 是较新版本的完整拷贝，update()
    # 只能覆盖不能删除，仅 pop merged_state 挡不住 best 自带的键（生产实证
    # 08:23Z：同一次合并里 _feed_health 被 GC 整值替换生效，心跳键却经 best
    # 存活）。
    for orphan in _ORPHAN_STATE_KEYS:
        best.pop(orphan, None)
    atomic_write_text(remote_path, json.dumps(best, ensure_ascii=False, indent=2))
    return True


# 与 main.rotate_metrics_if_needed 的默认 keep 必须一致（有同步测试锁定）。
# 单侧定义会漂移，所以两边都显式声明 + 一条断言两者相等的测试。
METRICS_MAX_LINES = 5000


def merge_metrics(local_snapshot_path: str, remote_path: str) -> int:
    """JSONL 行级去重并集（追加型遥测，重复行只保留一份），返回合并后行数。

    R7：纯并集会把 `main.rotate_metrics_if_needed` 刚裁掉的历史行从**远端复活**
    ——轮转形同虚设，CI 下文件仍无界增长（实测：本地裁到 3 行，合并后回到 5000 行）。
    故合并后统一按 METRICS_MAX_LINES 收敛：排序后只保留最新的 N 行。
    这样"上限"由合并侧兜底保证，不依赖某一侧是否跑过轮转。
    """
    lines = []
    seen = set()
    for path in (remote_path, local_snapshot_path):
        try:
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and line not in seen:
                    seen.add(line)
                    lines.append(line)
        except Exception:
            continue
    lines.sort()  # ts 开头的 JSON 行排序即时间序
    if METRICS_MAX_LINES > 0 and len(lines) > METRICS_MAX_LINES:
        # 排序即时间序 → 尾部是最新的 N 行
        lines = lines[-METRICS_MAX_LINES:]
    atomic_write_text(remote_path, ("\n".join(lines) + "\n") if lines else "")
    return len(lines)


DRAFTS_SNAPSHOT_SUBDIR = "local_drafts"
DRAFTS_DIR = "drafts"


def merge_drafts(snapshot_dir: str, drafts_dir: str = DRAFTS_DIR) -> int:
    """把快照中的新草稿并回 drafts/，返回新增份数。

    reset --hard 后远端版草稿已恢复，为防同故事收两份，按文件名 news_id 后缀
    （HHMMSS_<slug>.md 取 _ 后部分，与 OKXDraftExporter._draft_exists 同规则）去重。
    快照保留相对子目录结构（日期文件夹），按原结构归位。
    """
    snap = Path(snapshot_dir) / DRAFTS_SNAPSHOT_SUBDIR
    dest = Path(drafts_dir)
    if not snap.is_dir():
        return 0

    def _slug(name: str) -> str:
        return name.rsplit("_", 1)[-1] if "_" in name else name

    existing_slugs = set()
    if dest.is_dir():
        for p in dest.rglob("*.md"):
            existing_slugs.add(_slug(p.name))

    added = 0
    for src in sorted(snap.rglob("*.md")):
        if _slug(src.name) in existing_slugs:
            continue
        try:
            rel = src.relative_to(snap)
        except ValueError:
            rel = Path(src.name)
        target = dest / rel
        if target.exists():
            existing_slugs.add(_slug(src.name))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(src.read_bytes())
        existing_slugs.add(_slug(src.name))
        added += 1
    return added


def main():
    snapshot_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp")
    n = merge_sent_cache(snapshot_dir / CACHE_FILE, CACHE_FILE)
    print(f"sent_cache.json 合并完成: {n} 条")
    if merge_intel(snapshot_dir / INTEL_FILE, INTEL_FILE):
        print("campaign_intel.json 合并完成 (主体较新 + 状态键深合并)")
    m = merge_metrics(snapshot_dir / METRICS_FILE, METRICS_FILE)
    print(f"metrics.jsonl 合并完成: {m} 行")
    d = merge_drafts(snapshot_dir, DRAFTS_DIR)
    print(f"drafts/ 合并完成: 新增 {d} 份草稿")


if __name__ == "__main__":
    main()
