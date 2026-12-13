#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R933：运维告警的 GitHub Issue 兜底通道。

外部 webhook / 钉钉全部失效时，报警不能只写进 Actions 日志。这里用仓库
内置 ``GITHUB_TOKEN``  upsert 一个稳定 Issue：首次失败创建，持续失败更新，
恢复成功关闭。**不新增 secret，也不镜像完整日报**——正文只允许时间、告警
类型、脱敏摘要和运行链接，完整内容仍留在 Actions 日志 / Step Summary。

调用方负责决定"什么时候算失败"；本模块只负责 GitHub REST API 的幂等更新。
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Optional

_API = "https://api.github.com"
_TITLE_PREFIX = "[ops-alert] "
_MARKER_PREFIX = "<!-- zcode-ops-alert:"
_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
_URL_RE = re.compile(r"https?://[^\s]+", re.I)


def _clean_detail(detail: str, limit: int = 500) -> str:
    """Issue 不是日志：去掉可能带 token 的 URL，并限制长度。"""
    text = _URL_RE.sub("[url]", str(detail or "").strip())
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    return text[:limit]


def _marker(alert_key: str) -> str:
    if not _KEY_RE.match(alert_key):
        raise ValueError("alert_key 只能含字母/数字/点/下划线/冒号/连字符，且不超过 80 字")
    return f"{_MARKER_PREFIX}{alert_key} -->"


def _title(title: str) -> str:
    clean = re.sub(r"[\x00-\x1f\x7f]+", " ", str(title or "")).strip()
    return (_TITLE_PREFIX + clean)[:256]


def _request(method: str, path: str, token: str, payload: Optional[Dict[str, Any]] = None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        _API + path,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "zcode-ops-alert",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read()
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8", "replace"))


def _search_open(token: str, repo: str, alert_key: str, title: str):
    full_title = _title(title)
    # 搜索语法里的双引号必须转义；标题可含引号，不能因此让查询失效。
    query_title = full_title.replace('"', ' ')
    query = f'repo:{repo} is:issue is:open in:title "{query_title}"'
    path = "/search/issues?" + urllib.parse.urlencode({"q": query, "per_page": 20})
    result = _request("GET", path, token)
    marker = _marker(alert_key)
    for item in result.get("items", []):
        if marker in (item.get("body") or ""):
            return item
    return None


def _run_url() -> str:
    server = os.getenv("GITHUB_SERVER_URL", "").strip()
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    run_id = os.getenv("GITHUB_RUN_ID", "").strip()
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return ""


def _body(alert_key: str, detail: str = "") -> str:
    lines = [
        _marker(alert_key),
        "",
        "## 运维告警（自动更新）",
        f"- 时间：{datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"- 类型：`{alert_key}`",
    ]
    run_url = _run_url()
    if run_url:
        lines.append(f"- 运行日志：{run_url}")
    safe_detail = _clean_detail(detail)
    if safe_detail:
        lines.append(f"- 摘要：{safe_detail}")
    lines.extend([
        "",
        "> 完整内容保留在 Actions 日志 / Step Summary；本 Issue 只通报告警通道状态。",
        "> 通道恢复后会自动关闭。",
    ])
    return "\n".join(lines)


def upsert_alert_issue(token: str, repo: str, alert_key: str, title: str,
                       detail: str = "") -> Dict[str, Any]:
    """创建或更新一个稳定 Issue；返回 GitHub API 响应。"""
    marker = _marker(alert_key)  # 先校验，避免发请求后才失败
    existing = _search_open(token, repo, alert_key, title)
    if existing:
        return _request(
            "PATCH",
            f"/repos/{repo}/issues/{existing['number']}",
            token,
            {"body": _body(alert_key, detail)},
        )
    return _request(
        "POST",
        f"/repos/{repo}/issues",
        token,
        {"title": _title(title), "body": _body(alert_key, detail)},
    )


def close_alert_issue(token: str, repo: str, alert_key: str, title: str) -> bool:
    """关闭对应 open Issue；没有则视为已恢复，返回 True。"""
    _marker(alert_key)
    existing = _search_open(token, repo, alert_key, title)
    if not existing:
        return True
    _request(
        "PATCH",
        f"/repos/{repo}/issues/{existing['number']}",
        token,
        {"state": "closed", "state_reason": "completed"},
    )
    return True


def _from_env(alert_key: str, title: str, detail: str = "", *, close: bool = False) -> bool:
    token = (os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN") or "").strip()
    repo = (os.getenv("GITHUB_REPOSITORY") or "").strip()
    if not token or not repo:
        return False
    if close:
        return close_alert_issue(token, repo, alert_key, title)
    upsert_alert_issue(token, repo, alert_key, title, detail)
    return True


def upsert_from_env(alert_key: str, title: str, detail: str = "") -> bool:
    return _from_env(alert_key, title, detail, close=False)


def close_from_env(alert_key: str, title: str) -> bool:
    return _from_env(alert_key, title, close=True)
