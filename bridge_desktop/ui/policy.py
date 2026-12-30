from __future__ import annotations

from typing import Any
from ..bridge_client import BridgeClient


POLICY_LABELS: list[tuple[str, str]] = [
    ("read", "项目只读"),
    ("write", "项目写入"),
    ("delete", "移入回收站"),
    ("command", "项目命令"),
    ("push", "Git 推送"),
    ("power", "高权限扩展操作"),
    ("plugin:machine", "全机文件读写与终端"),
    ("plugin:machine_ops", "全机整理、文档与剪贴板"),
    ("plugin:web", "内置浏览器与 Web 预览"),
]

DECISION_CHOICES: list[tuple[str, str]] = [
    ("allow", "允许"),
    ("ask", "询问"),
    ("deny", "禁止"),
]


def _loaded_plugin_keys(dash: dict[str, Any] | None) -> list[str]:
    plugins = (dash or {}).get("plugins") or []
    keys: list[str] = []
    for item in plugins:
        if isinstance(item, dict):
            pk = str(item.get("permissionKey") or "").strip()
            if pk and pk not in keys:
                keys.append(pk)
    return keys


def _default_policy_payload(
    connection_id: str,
    plugin_keys: list[str],
    *,
    has_command: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "connectionId": connection_id,
        "read": "ask",
        "write": "ask",
        "delete": "deny",
        "push": "deny",
        "power": "deny",
        "tasks": {},
        "plugins": {pk: "deny" for pk in plugin_keys},
    }
    if has_command:
        payload["command"] = "ask"
        payload["commandAllowPrefixes"] = []
    return payload


def resolve_project_policy_targets(
    dash: dict[str, Any] | None,
    project_id: str | None = None,
) -> list[dict[str, Any]]:
    """构造指定项目（或全部项目）在所有已配对连接器下的策略目标，确保新项目以 revision=0 正确初始化而非错绑旧项目。"""
    if not isinstance(dash, dict):
        return []
    projects = [p for p in (dash.get("projects") or []) if isinstance(p, dict) and p.get("id")]
    if project_id:
        projects = [p for p in projects if str(p.get("id")) == project_id]
    if not projects:
        return []

    existing = [x for x in (dash.get("policies") or []) if isinstance(x, dict)]
    connections = [c for c in (dash.get("connections") or []) if isinstance(c, dict) and c.get("id")]
    conn_ids: list[str] = [str(c["id"]) for c in connections]
    # Older dashboards omitted connections. Explicit membership always wins over history.
    for row in (existing if "connections" not in dash else []):
        cid = str((row.get("policy") or {}).get("connectionId") or row.get("connectionId") or "").strip()
        if cid and cid not in conn_ids:
            conn_ids.append(cid)
    if not conn_ids:
        return []

    plugin_keys = _loaded_plugin_keys(dash)
    has_command = bool((dash.get("capabilities") or {}).get("command"))
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for row in existing:
        pid = str(row.get("projectId") or "").strip()
        pol = row.get("policy") if isinstance(row.get("policy"), dict) else {}
        cid = str(pol.get("connectionId") or row.get("connectionId") or "").strip()
        if pid and cid:
            by_key[(cid, pid)] = row

    targets: list[dict[str, Any]] = []
    for proj in projects:
        pid = str(proj["id"])
        for cid in conn_ids:
            found = by_key.get((cid, pid))
            if found is not None:
                pol = dict(found.get("policy") or {})
                pol.setdefault("connectionId", cid)
                pol.setdefault("tasks", {})
                pol["plugins"] = dict(pol.get("plugins") or {})
                for pk in plugin_keys:
                    pol["plugins"].setdefault(pk, "deny")
                if has_command:
                    pol.setdefault("command", "ask")
                    pol.setdefault("commandAllowPrefixes", [])
                targets.append({
                    "projectId": pid,
                    "connectionId": cid,
                    "revision": int(found.get("revision") or 0),
                    "policy": pol,
                })
            else:
                targets.append({
                    "projectId": pid,
                    "connectionId": cid,
                    "revision": 0,
                    "policy": _default_policy_payload(cid, plugin_keys, has_command=has_command),
                })
    return targets


def displayed_decision(targets, key):
    """None means the live connections disagree. A new link has no saved grants."""
    choices = set()
    for entry in targets:
        policy = entry["policy"] if entry["revision"] else {}
        if key.startswith("plugin:"):
            choices.add(policy.get("plugins", {}).get(key.split(":", 1)[1], "deny"))
        else:
            choices.add(policy.get(key, "ask" if key == "command" else "deny"))
    return next(iter(choices)) if len(choices) == 1 else None


def _policy_needs_auto_allow(entry: dict[str, Any], plugin_keys: list[str], *, has_command: bool) -> bool:
    if int(entry.get("revision") or 0) == 0:
        return True
    pol = entry.get("policy") or {}
    for k in ("read", "write", "delete", "push", "power"):
        if pol.get(k) != "allow":
            return True
    if has_command and pol.get("command") != "allow":
        return True
    pmap = pol.get("plugins") or {}
    for pk in plugin_keys:
        if pmap.get(pk) != "allow":
            return True
    return False


def auto_approve_pending_items(
    client: BridgeClient,
    approvals: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """完全自动审批模式：立即在本地放行所有待确认审批，返回 (剩余项, 本轮已放行项)。"""
    remaining: list[dict[str, Any]] = []
    approved: list[dict[str, Any]] = []
    for item in approvals:
        if item.get("status", "pending") != "pending":
            continue
        aid = str(item.get("id") or "")
        if not aid:
            remaining.append(item)
            continue
        try:
            client.decide_approval(aid, "allow_once")
            approved.append(item)
        except Exception:
            remaining.append(item)
    return remaining, approved


def restore_policy_lease(client, leases):
    """Restore only revisions written by this companion. Store.save checks again atomically."""
    if not leases:
        return
    dash = client.get_dashboard()
    if (dash.get("service") or {}).get("state") != "ready":
        raise RuntimeError("服务离线，无法恢复策略")
    revisions = {(p["projectId"], p["policy"]["connectionId"]): p["revision"]
                 for p in resolve_project_policy_targets(dash)}
    for row in leases:
        pair = (row["projectId"], row["policy"]["connectionId"])
        if revisions.get(pair) == row["revision"]:
            client.save_policy(pair[0], row["policy"], row["revision"])
