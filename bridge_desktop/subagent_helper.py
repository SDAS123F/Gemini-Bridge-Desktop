"""Desktop companion reader/writer for shared subagent_queue.json (Neon <-> Helium)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
import uuid
from typing import Any

QUEUE_FILENAME = "subagent_queue.json"
SETTINGS_FILENAME = "subagent_settings.json"
MAX_TASKS = 50
DEFAULT_SETTINGS: dict[str, bool] = {
    "orchestratorEnabled": False,
    "delegateBrowser": True,
    "delegateHeavy": True,
}
_LOCK = threading.Lock()


def settings_path(state_dir: Path | str) -> Path:
    return Path(state_dir).expanduser().resolve() / SETTINGS_FILENAME


def get_subagent_settings(state_dir: Path | str) -> dict[str, bool]:
    out = dict(DEFAULT_SETTINGS)
    try:
        raw = json.loads(settings_path(state_dir).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k in DEFAULT_SETTINGS:
                if k in raw:
                    out[k] = bool(raw[k])
    except (OSError, ValueError):
        pass
    return out


def set_subagent_settings(state_dir: Path | str, updates: dict[str, Any]) -> dict[str, bool]:
    path = settings_path(state_dir)
    with _LOCK:
        cur = get_subagent_settings(state_dir)
        for k in DEFAULT_SETTINGS:
            if k in updates and updates[k] is not None:
                cur[k] = bool(updates[k])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({**cur, "updatedAt": time.time()}, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    return cur


def queue_path(state_dir: Path | str) -> Path:
    return Path(state_dir).expanduser().resolve() / QUEUE_FILENAME


def _load_locked(path: Path) -> list[dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("tasks"), list):
            return [t for t in raw["tasks"] if isinstance(t, dict) and t.get("id")]
    except (OSError, ValueError):
        pass
    return []


def _save_locked(path: Path, tasks: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if len(tasks) > MAX_TASKS:
        active = [t for t in tasks if t.get("status") in ("pending", "running")]
        finished = [t for t in tasks if t.get("status") not in ("pending", "running")]
        keep_fin = max(0, MAX_TASKS - len(active))
        tasks = active + sorted(finished, key=lambda x: float(x.get("updatedAt") or 0), reverse=True)[:keep_fin]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"version": 1, "updatedAt": time.time(), "tasks": tasks}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _counts(tasks: list[dict[str, Any]]) -> dict[str, int]:
    c = {"pending": 0, "running": 0, "done": 0, "failed": 0, "cancelled": 0, "total": len(tasks)}
    for t in tasks:
        st = str(t.get("status") or "")
        if st in c:
            c[st] += 1
    return c


def list_subagent_tasks(state_dir: Path | str, *, limit: int = 25) -> dict[str, Any]:
    path = queue_path(state_dir)
    with _LOCK:
        tasks = _load_locked(path)
    counts = _counts(tasks)
    tasks.sort(key=lambda x: float(x.get("updatedAt") or x.get("createdAt") or 0), reverse=True)
    return {"tasks": tasks[:max(1, min(50, limit))], "counts": counts}


def enqueue_subagent_task(
    state_dir: Path | str,
    *,
    title: str,
    instructions: str,
    target_model: str = "helium",
    from_model: str = "neon",
    workspace: str = "",
    workspace_path: str = "",
) -> dict[str, Any]:
    clean_title = str(title or "").strip()[:120]
    clean_inst = str(instructions or "").strip()[:8000]
    if not clean_title or not clean_inst:
        raise ValueError("任务标题和执行说明均不能为空。")
    now = time.time()
    task: dict[str, Any] = {
        "id": "sa-" + uuid.uuid4().hex[:6],
        "title": clean_title,
        "instructions": clean_inst,
        "targetModel": str(target_model or "helium").strip().lower()[:40],
        "fromModel": str(from_model or "neon").strip().lower()[:40],
        "workspace": str(workspace or "").strip()[:80],
        "workspacePath": str(workspace_path or "").strip()[:400],
        "status": "pending",
        "summary": "",
        "artifacts": [],
        "createdAt": now,
        "updatedAt": now,
    }
    path = queue_path(state_dir)
    with _LOCK:
        tasks = _load_locked(path)
        tasks.insert(0, task)
        _save_locked(path, tasks)
        return {"task": task, "counts": _counts(tasks)}


def claim_subagent_task(state_dir: Path | str, task_id: str) -> dict[str, Any]:
    tid = str(task_id or "").strip()
    path = queue_path(state_dir)
    with _LOCK:
        tasks = _load_locked(path)
        for t in tasks:
            if t.get("id") == tid:
                if t.get("status") == "pending":
                    t["status"] = "running"
                    t["updatedAt"] = time.time()
                    _save_locked(path, tasks)
                return {"claimed": True, "task": t, "counts": _counts(tasks)}
        return {"claimed": False, "task": None, "counts": _counts(tasks)}


def delete_subagent_task(state_dir: Path | str, task_id: str) -> dict[str, Any]:
    tid = str(task_id or "").strip()
    path = queue_path(state_dir)
    with _LOCK:
        tasks = _load_locked(path)
        nxt = [t for t in tasks if t.get("id") != tid]
        if len(nxt) != len(tasks):
            _save_locked(path, nxt)
        return {"deleted": len(nxt) != len(tasks), "counts": _counts(nxt)}


def clear_finished_subagent_tasks(state_dir: Path | str) -> dict[str, Any]:
    path = queue_path(state_dir)
    with _LOCK:
        tasks = _load_locked(path)
        kept = [t for t in tasks if t.get("status") in ("pending", "running")]
        removed = len(tasks) - len(kept)
        if removed > 0:
            _save_locked(path, kept)
        return {"cleared": removed, "counts": _counts(kept)}


def build_worker_prompt(task: dict[str, Any], connector_name: str = "Gemini Bridge") -> str:
    prefix = f"@{connector_name.strip()} " if connector_name and connector_name.strip() else ""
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


def build_review_prompt(task: dict[str, Any], connector_name: str = "Gemini Bridge") -> str:
    prefix = f"@{connector_name.strip()} " if connector_name and connector_name.strip() else ""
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
