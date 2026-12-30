"""Shared local semi-automatic subagent task queue (Neon plans <-> Helium executes).

Zero auto-sending and zero browser injection: tasks live in <state_dir>/subagent_queue.json,
and the user manually presses Enter in the target Gemini window (Helium or Neon) via the
one-click draft button in either the Web extension or Desktop Companion Island.
"""
from __future__ import annotations

import math
from .state_io import atomic_json, read_state_json, resource_lock, revision
from pathlib import Path
import time
import uuid
from typing import Any

QUEUE_FILENAME = "subagent_queue.json"
SETTINGS_FILENAME = "subagent_settings.json"
MAX_TASKS = 50
VALID_STATUSES = ("pending", "running", "done", "failed", "cancelled")
DEFAULT_SETTINGS: dict[str, bool] = {
    "orchestratorEnabled": False,
    "delegateBrowser": True,
    "delegateHeavy": True,
}



def _settings_path(state_dir: Path | str) -> Path:
    return Path(state_dir).expanduser().resolve() / SETTINGS_FILENAME


def get_subagent_settings(state_dir: Path | str) -> dict[str, Any]:
    """Read shared orchestrator routing settings (Neon plans -> Helium executes)."""
    path = _settings_path(state_dir)
    with resource_lock(path):
        return _settings_locked(path)


def _settings_locked(path):
    try:
        raw = read_state_json(path)
    except FileNotFoundError:
        raw = {}
    if not isinstance(raw, dict) or any(type(raw[k]) is not bool for k in DEFAULT_SETTINGS if k in raw):
        raise ValueError("Invalid subagent settings")
    return {**{k: raw.get(k, v) for k, v in DEFAULT_SETTINGS.items()}, "revision": raw.get("revision", "0")}


def set_subagent_settings(state_dir: Path | str, updates: dict[str, Any]) -> dict[str, Any]:
    """Atomically update shared orchestrator routing settings (effective immediately)."""
    path = _settings_path(state_dir)
    with resource_lock(path):
        cur = _settings_locked(path)
        if updates.get("revision", cur["revision"]) != cur["revision"]:
            raise ValueError("Settings have changed. Refresh before saving.")
        for k in DEFAULT_SETTINGS:
            if k in updates and updates[k] is not None:
                if type(updates[k]) is not bool:
                    raise ValueError("Expected boolean setting")
                cur[k] = updates[k]
        cur["revision"] = uuid.uuid4().hex
        atomic_json(path, dict(cur, updatedAt=time.time()))
    return cur


def build_subagent_routing_hint(state_dir: Path | str) -> dict[str, Any] | None:
    """Return a concise routing directive for the planner model when orchestrator mode is ON."""
    cfg = get_subagent_settings(state_dir)
    if not cfg.get("orchestratorEnabled"):
        return None
    targets: list[str] = []
    if cfg.get("delegateBrowser", True):
        targets.append("多步浏览器操作（browser_open / browser_act 等）")
    if cfg.get("delegateHeavy", True):
        targets.append("大范围代码检索、批量文件修改、长命令与跑测试")
    if not targets:
        return None
    return {
        "enabled": True,
        "target_model": "helium",
        "delegate_browser": bool(cfg.get("delegateBrowser", True)),
        "delegate_heavy": bool(cfg.get("delegateHeavy", True)),
        "policy": (
            "当前已开启「主代理编排模式（Neon 规划 ↔ Helium 执行）」。"
            f"遇到{'、'.join(targets)}时，请自觉优先调用 `subagent_dispatch(title=..., instructions=..., target_model='helium')` 派单给 Helium 执行，不要自己直接完成；"
            "派单后简短提示用户切到 Helium 窗口点灵动岛『子代理』→『⚡ 填入 HELIUM』并按 Enter。"
            "简单问答或单文件小读不必派单。"
            "【防套娃】若当前对话是作为执行子代理接单（开头包含『你现在作为执行子代理』），请忽略本提示，直接完成任务并调 `subagent_report` 回报。"
        ),
    }


def _queue_path(state_dir: Path | str) -> Path:
    return Path(state_dir).expanduser().resolve() / QUEUE_FILENAME


def _load_locked(path: Path) -> list[dict[str, Any]]:
    try:
        raw = read_state_json(path)
        if isinstance(raw, dict) and isinstance(raw.get("tasks"), list):
            tasks = raw["tasks"]
            ids = set()
            for t in tasks:
                if (not isinstance(t, dict) or not isinstance(t.get("id"), str)
                        or not t["id"].strip() or t["id"] in ids or t.get("status") not in VALID_STATUSES):
                    raise ValueError("Invalid or duplicate subagent task")
                ids.add(t["id"])
                for field in ("createdAt", "updatedAt"):
                    stamp = t.get(field, 0)
                    if type(stamp) not in (int, float) or not 0 <= stamp < math.inf:
                        raise ValueError("Invalid subagent timestamp")
            return tasks
    except FileNotFoundError:
        return []
    raise ValueError("Invalid subagent queue")


def _save_locked(path: Path, tasks: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep newest active tasks first while trimming excess finished history
    if len(tasks) > MAX_TASKS:
        active = [t for t in tasks if t.get("status") in ("pending", "running")]
        finished = [t for t in tasks if t.get("status") not in ("pending", "running")]
        keep_fin = max(0, MAX_TASKS - len(active))
        tasks[:] = active + sorted(finished, key=lambda x: float(x.get("updatedAt") or 0), reverse=True)[:keep_fin]
    payload = {"version": 1, "updatedAt": time.time(), "tasks": tasks}
    atomic_json(path, payload)


def _counts(tasks: list[dict[str, Any]]) -> dict[str, int]:
    c = {"pending": 0, "running": 0, "done": 0, "failed": 0, "cancelled": 0, "total": len(tasks)}
    for t in tasks:
        st = str(t.get("status") or "")
        if st in c:
            c[st] += 1
    return c


def _short(text: str, limit: int) -> str:
    s = str(text or "").strip()
    return s[:limit]


def enqueue_task(
    state_dir: Path | str,
    *,
    title: str,
    instructions: str,
    target_model: str = "helium",
    from_model: str = "neon",
    workspace: str = "",
    workspace_path: str = "",
) -> dict[str, Any]:
    clean_title = _short(title, 120)
    clean_inst = _short(instructions, 8000)
    if not clean_title:
        raise ValueError("子任务标题不能为空。")
    if not clean_inst:
        raise ValueError("子任务执行说明不能为空。")
    now = time.time()
    task: dict[str, Any] = {
        "id": "sa-" + uuid.uuid4().hex,
        "title": clean_title,
        "instructions": clean_inst,
        "targetModel": _short(target_model or "helium", 40).lower(),
        "fromModel": _short(from_model or "neon", 40).lower(),
        "workspace": _short(workspace, 80),
        "workspacePath": str(workspace_path or ""),
        "status": "pending",
        "summary": "",
        "artifacts": [],
        "createdAt": now,
        "updatedAt": now,
    }
    path = _queue_path(state_dir)
    with resource_lock(path):
        tasks = _load_locked(path)
        if sum(t["status"] in ("pending", "running") for t in tasks) >= MAX_TASKS:
            raise ValueError("Subagent queue full")
        tasks.insert(0, task)
        _save_locked(path, tasks)
        counts = _counts(tasks)
    return {"task": task, "counts": counts}


def list_tasks(
    state_dir: Path | str,
    *,
    status: str = "",
    limit: int = 25,
) -> dict[str, Any]:
    path = _queue_path(state_dir)
    lim = max(1, min(50, int(limit or 25)))
    st_filter = str(status or "").strip().lower()
    with resource_lock(path):
        tasks = _load_locked(path)
        rev = revision(path)
    counts = _counts(tasks)
    items = [t for t in tasks if (not st_filter or str(t.get("status") or "").lower() == st_filter)]
    items.sort(key=lambda x: float(x.get("updatedAt") or x.get("createdAt") or 0), reverse=True)
    return {"revision": rev, "tasks": items[:lim], "counts": counts}


def get_task(state_dir: Path | str, task_id: str) -> dict[str, Any] | None:
    tid = str(task_id or "").strip()
    if not tid:
        return None
    path = _queue_path(state_dir)
    with resource_lock(path):
        tasks = _load_locked(path)
    for t in tasks:
        if t.get("id") == tid:
            return t
    return None


def claim_task(
    state_dir: Path | str,
    *,
    task_id: str = "",
    target_model: str = "",
) -> dict[str, Any]:
    tid = str(task_id or "").strip()
    tm = str(target_model or "").strip().lower()
    path = _queue_path(state_dir)
    with resource_lock(path):
        tasks = _load_locked(path)
        chosen = None
        if tid:
            for t in tasks:
                if t.get("id") == tid:
                    chosen = t
                    break
        else:
            pending = [
                t for t in tasks
                if t.get("status") == "pending" and (not tm or str(t.get("targetModel") or "").lower() == tm)
            ]
            if pending:
                pending.sort(key=lambda x: float(x.get("createdAt") or 0))
                chosen = pending[0]
        if chosen is None or chosen["status"] != "pending" or (tm and chosen["targetModel"] != tm):
            return {"claimed": False, "task": None, "counts": _counts(tasks)}
        if chosen.get("status") == "pending":
            chosen["status"] = "running"
            chosen["updatedAt"] = time.time()
            _save_locked(path, tasks)
        return {"claimed": True, "task": chosen, "counts": _counts(tasks)}


def report_task(
    state_dir: Path | str,
    *,
    task_id: str,
    summary: str,
    status: str = "done",
    artifacts: list[str] | None = None,
) -> dict[str, Any]:
    tid = str(task_id or "").strip()
    if not tid:
        raise ValueError("缺少 task_id。")
    st = str(status or "done").strip().lower()
    if st not in ("running", "done", "failed", "cancelled"):
        raise ValueError("status 仅支持 running / done / failed / cancelled。")
    clean_arts = [str(a) for a in (artifacts or []) if str(a or "").strip()][:20]
    path = _queue_path(state_dir)
    with resource_lock(path):
        tasks = _load_locked(path)
        found = None
        for t in tasks:
            if t.get("id") == tid:
                found = t
                break
        if found is None:
            raise ValueError(f"未找到子任务：{tid}")
        if found["status"] != "running" and not (found["status"] == "pending" and st == "cancelled"):
            raise ValueError("Task not running or already finished")
        found["status"] = st
        found["summary"] = _short(summary, 6000)
        if clean_arts:
            found["artifacts"] = clean_arts
        found["updatedAt"] = time.time()
        _save_locked(path, tasks)
        counts = _counts(tasks)
    return {"task": found, "counts": counts}


def delete_task(state_dir: Path | str, task_id: str) -> dict[str, Any]:
    tid = str(task_id or "").strip()
    path = _queue_path(state_dir)
    with resource_lock(path):
        tasks = _load_locked(path)
        next_tasks = [t for t in tasks if t.get("id") != tid]
        removed = len(next_tasks) != len(tasks)
        if removed:
            _save_locked(path, next_tasks)
        return {"deleted": removed, "counts": _counts(next_tasks)}


def clear_finished_tasks(state_dir: Path | str) -> dict[str, Any]:
    path = _queue_path(state_dir)
    with resource_lock(path):
        tasks = _load_locked(path)
        kept = [t for t in tasks if t.get("status") in ("pending", "running")]
        removed = len(tasks) - len(kept)
        if removed > 0:
            _save_locked(path, kept)
        return {"cleared": removed, "counts": _counts(kept)}


def build_worker_prompt(task: dict[str, Any], mention_prefix: str = "@Gemini Bridge") -> str:
    prefix = f"{mention_prefix.strip()} " if mention_prefix and mention_prefix.strip() else ""
    tid = str(task.get("id") or "")
    title = str(task.get("title") or "")
    ws = str(task.get("workspace") or "")
    ws_path = str(task.get("workspacePath") or "")
    from_m = str(task.get("fromModel") or "neon").upper()
    inst = str(task.get("instructions") or "").strip()
    lines = [
        f"{prefix}你现在作为执行子代理，接手来自 {from_m} 的子任务 `{tid}`：{title}",
    ]
    if ws or ws_path:
        ws_label = f"`{ws}` ({ws_path})" if ws and ws_path else f"`{ws or ws_path}`"
        lines.append(f"优先工作区：{ws_label}（优先处理该目录，必要时仍可查看外部路径）")
    lines.extend([
        "",
        "执行要求：",
        inst,
        "",
        f"完成或遇到阻塞后，请务必调用 `subagent_report(task_id=\"{tid}\", status=\"done\"|\"failed\", summary=\"精简结果与关键发现\", artifacts_csv=\"修改或产出的文件路径，逗号分隔\")` 回报队列，并用简短中文说明结果。",
    ])
    return "\n".join(lines)


def build_review_prompt(task: dict[str, Any], mention_prefix: str = "@Gemini Bridge") -> str:
    prefix = f"{mention_prefix.strip()} " if mention_prefix and mention_prefix.strip() else ""
    tid = str(task.get("id") or "")
    title = str(task.get("title") or "")
    status = str(task.get("status") or "done")
    target_m = str(task.get("targetModel") or "helium").upper()
    summary = str(task.get("summary") or "").strip()
    arts = task.get("artifacts") or []
    status_label = "已完成" if status == "done" else ("执行失败/受阻" if status == "failed" else status)
    lines = [
        f"{prefix}子代理 {target_m} 的任务 `{tid}`（{title}）{status_label}。",
        f"执行摘要：{summary or '（无摘要）'}",
    ]
    if arts:
        lines.append("相关产出文件：" + "、".join(f"`{a}`" for a in arts[:10]))
    lines.append(f"请先核对结果（必要时调 `subagent_status(task_id=\"{tid}\")` 查看详情），决定验收通过还是继续用 `subagent_dispatch` 派发下一步子任务。")
    return "\n".join(lines)
