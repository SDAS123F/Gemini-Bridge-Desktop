"""Desktop Visual Attach queue adapter."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time
import uuid
from typing import Any

from .state_io import atomic_json, read_state_json, resource_lock, revision
from .visual_contract import (
    channel, clean_label, cleanup, group, leased, list_visual_items as read_items,
    load, queue_path, save, verify,
)


def visual_queue_revision(state_dir):
    return revision(queue_path(state_dir)) + ":" + revision(Path(state_dir) / "visual_sources.json")


def _sources(path):
    try:
        data = read_state_json(path)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or any(v not in ("desktop", "web") for v in data.values()):
        raise ValueError("Invalid visual sources")
    return data


def set_visual_source(root, cid, mode):
    path = Path(root) / "visual_sources.json"
    with resource_lock(path):
        data = _sources(path)
        if not cid or mode not in ("desktop", "web"):
            raise ValueError("Unknown connection")
        data[cid] = mode
        atomic_json(path, data)


def list_visual_items(root, *, limit=16):
    data = read_items(root, limit=limit)
    path = Path(root) / "visual_sources.json"
    with resource_lock(path):
        choices = _sources(path)
    for item in data["items"]:
        host = channel(item)
        if host == "unknown":
            host = choices.get(item.get("connectionId"), "unknown")
        item["channel"] = host
    data["pendingCount"] = sum(row["channel"] == "desktop" and row["status"] != "attached"
                               for row in data["items"])
    return data


def groups(items, chat, selection=None):
    available = list(dict.fromkeys(group(item) for item in items))
    matches = [key for key in available if chat and chat.startswith("/") and key[1].casefold() == chat.casefold()
               and any(group(i) == key and i.get("channel", channel(i)) != "web" for i in items)]
    selected = selection if selection in available else matches[0] if len(matches) == 1 else None
    return available, selected, [item for item in items if group(item) == selected]


@dataclass(frozen=True)
class VisualFile:
    key: str
    path: str
    identity: tuple
    sha256: str
    managed: bool
    mime: str
    label: str
    scope: tuple
    kind: str

    @classmethod
    def from_item(cls, item):
        return cls(item["id"], item["path"], tuple(item["fileIdentity"]), item["sha256"],
                   item["managedCapture"], item["mimeType"], item.get("label", ""), group(item), item.get("sourceKind", "screenshot"))

    def verify(self, root):
        verify(root, dict(path=self.path, fileIdentity=list(self.identity), sha256=self.sha256,
                          managedCapture=self.managed, mimeType=self.mime, bytes=self.identity[-1]))


@dataclass(frozen=True)
class PasteBatch:
    root: Path
    files: tuple[VisualFile, ...]
    attempt: str

    @property
    def paths(self):
        return tuple(x.path for x in self.files)

    def verify(self):
        if (not 1 <= len(self.files) <= 4 or len(set(map(Path, self.paths))) != len(self.files)
                or len({x.scope for x in self.files}) != 1 or len({x.key for x in self.files}) != len(self.files)):
            raise ValueError("Invalid visual group")
        for entry in self.files:
            entry.verify(self.root)

    def prompt(self, connector):
        return build_visual_followup_prompt([dict(label=x.label, sourceKind=x.kind) for x in self.files], connector)


def open_candidate(root, selected):
    q = queue_path(root)
    with resource_lock(q):
        current = next((item for item in load(q) if item["id"] == selected.key), None)
    if current is None or VisualFile.from_item(current) != selected:
        raise ValueError("Stale image selection")
    return verify(root, current)


def start_batch(root, files):
    batch = PasteBatch(Path(root), tuple(files), uuid.uuid4().hex)
    batch.verify()
    q = queue_path(root)
    with resource_lock(q):
        items = load(q)
        current = {i["id"]: i for i in items}
        for entry in batch.files:
            row = current.get(entry.key)
            if not row or leased(row) or VisualFile.from_item(row) != entry:
                raise ValueError("Visual selection has changed")
            row.update(status="attaching", leaseUntil=time.time() + 60, attempt=batch.attempt, imageRequested=False, draftWritten=False)
        save(q, items)
    return batch


def finish_batch(batch, outcome):
    q = queue_path(batch.root)
    with resource_lock(q):
        items = load(q)
        for row in items:
            if row.get("attempt") == batch.attempt and row["status"] == "attaching":
                row.update(status=outcome.status, imageRequested=outcome.image_requested,
                           draftWritten=outcome.draft_written)
                row.pop("attempt")
                row["leaseUntil"] = time.time() + 20 if outcome.image_requested or outcome.status == "partial" else 0
        save(q, items)


def mark_visual_attached(state_dir, item_ids):
    q = queue_path(state_dir)
    with resource_lock(q):
        items = load(q)
        changed = [i for i in items if i["id"] in item_ids and i["status"] in ("paste_requested", "partial")]
        for item in changed:
            item.update(status="attached", attachedAt=time.time(), leaseUntil=0)
        if changed:
            save(q, items)
    return {"updated": len(changed)}


def _remove(root, item_id=None, selection=None):
    q = queue_path(root)
    with resource_lock(q):
        items = load(q)
        removed = [x for x in items if not leased(x) and (item_id is None or x["id"] == item_id)
                   and (selection is None or group(x) == selection)]
        if removed:
            save(q, [x for x in items if x not in removed])
    cleanup(root, removed)
    return len(removed)


def remove_visual_item(state_dir, item_id):
    return {"removed": bool(_remove(state_dir, item_id))}


def clear_visual_queue(state_dir, selection=None):
    return {"cleared": _remove(state_dir, selection=selection)}


def build_visual_followup_prompt(items: list[dict[str, Any]], connector_name: str = "Gemini Bridge") -> str:
    name = clean_label(connector_name or "", 64).lstrip("@")
    prefix = f"@{name} " if name else ""
    tags = {"original": "原图", "optimized": "回传副本", "screenshot": "截图"}
    names = []
    for item in items[:4]:
        label = clean_label(item.get("label") or item.get("filename") or "图片", 48)
        label = label.translate(str.maketrans({"@": "＠", "「": "〔", "」": "〕"}))
        names.append(tags.get(item.get("sourceKind"), "图片") + "「" + label + "」")
    return (f"{prefix}本次选择了 {len(names)} 张图片（{'、'.join(names)}）。"
            "请先核对是否收到附件，再基于真实视觉画面继续。若看不到图片，请提示我重新附加。")
