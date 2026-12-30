"""可视化记忆库数据层：直读/编辑本机 memory.sqlite3 与检查点快照，并构建注入提示词。"""

from __future__ import annotations
from .state_io import atomic_json, resource_lock

from dataclasses import dataclass, field
from .safety import checkpoint_path
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid
from typing import Any

from .prompts import mention_prefix

KIND_META: dict[str, tuple[str, str, int]] = {
    "pin": ("📌 置顶", "ok", 10),
    "pitfall": ("⚠ 避坑", "warn", 6),
    "asset": ("🎨 资产", "accent", 6),
    "fact": ("📝 事实", "muted", 3),
}

VALID_KINDS = ("pin", "pitfall", "asset", "fact")


@dataclass
class MemoryRecord:
    id: str
    project: str
    project_display: str
    kind: str
    title: str
    content: str
    refs: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    importance: int = 3
    created_at: float = 0.0
    updated_at: float = 0.0

    @property
    def kind_label(self) -> str:
        return KIND_META.get(self.kind, ("📝 事实", "muted", 3))[0]

    @property
    def kind_tone(self) -> str:
        return KIND_META.get(self.kind, ("📝 事实", "muted", 3))[1]

    @property
    def updated_text(self) -> str:
        if self.updated_at <= 0:
            return ""
        return time.strftime("%m-%d %H:%M", time.localtime(self.updated_at))

    @property
    def snippet(self) -> str:
        flat = " ".join(self.content.split())
        return flat[:90] + ("…" if len(flat) > 90 else "")


@dataclass
class CheckpointRecord:
    id: str
    title: str
    workspace: str
    created_at: str
    created_ts: float
    chars: int
    path: str
    preview: str
    auto: bool = False
    directory: str = ""

    @property
    def display_title(self) -> str:
        t = self.title.strip()
        return t if t else self.id


def _normalize_scope(project_scope: str) -> str:
    raw = (project_scope or "").strip()
    if not raw or raw.casefold() in {"global", "*", "all", "全局"}:
        return "global"
    cleaned = raw.replace("/", "\\") if os.name == "nt" else raw
    cleaned = cleaned.rstrip("\\/")
    return cleaned.casefold() if os.name == "nt" else cleaned


def _connect_db(memory_dir: Path, *, create: bool = False) -> sqlite3.Connection | None:
    db_path = Path(memory_dir) / "memory.sqlite3"
    if not create and not db_path.is_file():
        return None
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    if create:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                project TEXT NOT NULL DEFAULT 'global',
                project_display TEXT NOT NULL DEFAULT 'global',
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                refs_json TEXT NOT NULL DEFAULT '[]',
                tags TEXT NOT NULL DEFAULT '',
                importance INTEGER NOT NULL DEFAULT 3,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_proj_kind ON memories(project, kind, updated_at DESC)")
    return conn


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _sync_fts_if_present(conn: sqlite3.Connection, rec: MemoryRecord) -> None:
    if not _has_table(conn, "memories_fts"):
        return
    try:
        conn.execute("DELETE FROM memories_fts WHERE mem_id=?", (rec.id,))
        conn.execute(
            "INSERT INTO memories_fts(mem_id, project, kind, title, content, refs_text, tags) VALUES (?,?,?,?,?,?,?)",
            (
                rec.id,
                rec.project,
                rec.kind,
                rec.title,
                rec.content,
                " ".join(rec.refs),
                ",".join(rec.tags),
            ),
        )
    except sqlite3.Error:
        pass


def _sync_bridge_markdown_mirror() -> None:
    try:
        from gemini_bridge.auto_memory import sync_memory_markdown_mirror

        sync_memory_markdown_mirror()
    except Exception:
        pass


def list_memories(
    memory_dir: Path | str,
    *,
    query: str = "",
    project: str = "",
    kind: str = "",
    limit: int = 300,
) -> list[MemoryRecord]:
    """读取并按关键字 / 项目 / 类型筛选本机记忆库条目。"""
    if not memory_dir:
        return []
    conn = _connect_db(Path(memory_dir), create=False)
    if conn is None:
        return []
    try:
        if not _has_table(conn, "memories"):
            return []
        def match_memory(title, content, display, tags, refs, row_kind):
            if project and project != "all" and display != project.strip():
                return False
            if kind and kind != "all" and (row_kind or "fact").lower() != kind.strip().lower():
                return False
            if not query:
                return True
            try:
                paths = json.loads(refs or "[]")
            except ValueError:
                paths = []
            hay = " ".join([title or "", content or "", display, " ".join(x.strip() for x in (tags or "").split(",") if x.strip()),
                            " ".join(str(x).strip() for x in paths) if isinstance(paths, list) else ""])
            return query.strip().casefold() in hay.casefold()

        conn.create_function("match_memory", 6, match_memory)
        rows = conn.execute(
            "SELECT id, project, project_display, kind, title, content, refs_json, tags, importance, created_at, updated_at "
            "FROM memories WHERE match_memory(title, content, COALESCE(NULLIF(project_display,''), project, 'global'), tags, refs_json, kind) "
            "ORDER BY importance DESC, updated_at DESC LIMIT ?", (int(limit),)
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()

    q = (query or "").strip().casefold()
    proj_filter = (project or "").strip()
    kind_filter = (kind or "").strip().lower()

    results: list[MemoryRecord] = []
    for r in rows:
        try:
            refs_raw = json.loads(r["refs_json"] or "[]")
            refs = [str(x).strip() for x in refs_raw if str(x).strip()] if isinstance(refs_raw, list) else []
        except ValueError:
            refs = []
        tags = [t.strip() for t in str(r["tags"] or "").split(",") if t.strip()]
        p_disp = str(r["project_display"] or r["project"] or "global")
        rec = MemoryRecord(
            id=str(r["id"]),
            project=str(r["project"] or "global"),
            project_display=p_disp,
            kind=str(r["kind"] or "fact").lower(),
            title=str(r["title"] or ""),
            content=str(r["content"] or ""),
            refs=refs,
            tags=tags,
            importance=int(r["importance"] or 3),
            created_at=float(r["created_at"] or 0.0),
            updated_at=float(r["updated_at"] or 0.0),
        )
        if kind_filter and kind_filter != "all" and rec.kind != kind_filter:
            continue
        if proj_filter and proj_filter != "all" and rec.project_display != proj_filter:
            continue
        if q:
            hay = " ".join([rec.title, rec.content, rec.project_display, " ".join(rec.tags), " ".join(rec.refs)]).casefold()
            if q not in hay:
                continue
        results.append(rec)
    return results


def list_memory_projects(memory_dir: Path | str) -> list[tuple[str, int]]:
    """统计所有项目分组及对应记忆条数（按条数降序）。"""
    if not memory_dir:
        return []
    conn = _connect_db(Path(memory_dir), create=False)
    if conn is None:
        return []
    try:
        if not _has_table(conn, "memories"):
            return []
        rows = conn.execute(
            "SELECT COALESCE(NULLIF(project_display, ''), project, 'global') AS p, COUNT(*) AS cnt "
            "FROM memories GROUP BY p ORDER BY cnt DESC, p ASC"
        ).fetchall()
        return [(str(r["p"]), int(r["cnt"])) for r in rows]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def save_memory_record(
    memory_dir: Path | str,
    *,
    title: str,
    content: str,
    kind: str = "pin",
    project_display: str = "global",
    tags: str | list[str] = "",
    refs: list[str] | tuple[str, ...] = (),
    memory_id: str = "",
) -> MemoryRecord:
    """新建或更新一条记忆并同步 FTS 索引。"""
    clean_title = (title or "").strip()[:120]
    clean_content = (content or "").strip()[:12_000]
    if not clean_title:
        raise ValueError("标题不能为空")
    if not clean_content:
        raise ValueError("内容不能为空")

    clean_kind = (kind or "pin").strip().lower()
    if clean_kind not in VALID_KINDS:
        clean_kind = "fact"
    imp = KIND_META[clean_kind][2]

    proj_disp = (project_display or "").strip() or "global"
    proj_norm = _normalize_scope(proj_disp)
    if isinstance(tags, str):
        tag_list = [t.strip() for t in tags.replace("，", ",").split(",") if t.strip()]
    else:
        tag_list = [str(t).strip() for t in tags if str(t).strip()]
    ref_list = [str(r).strip() for r in refs if str(r).strip()]

    now = time.time()
    mid = (memory_id or "").strip() or f"mem_{uuid.uuid4().hex[:10]}"

    conn = _connect_db(Path(memory_dir), create=True)
    assert conn is not None
    try:
        existing = conn.execute("SELECT created_at FROM memories WHERE id=?", (mid,)).fetchone()
        created_at = float(existing["created_at"]) if existing else now
        rec = MemoryRecord(
            id=mid,
            project=proj_norm,
            project_display=proj_disp,
            kind=clean_kind,
            title=clean_title,
            content=clean_content,
            refs=ref_list,
            tags=tag_list,
            importance=imp,
            created_at=created_at,
            updated_at=now,
        )
        conn.execute(
            """
            INSERT INTO memories(id, project, project_display, kind, title, content, refs_json, tags, importance, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                project=excluded.project,
                project_display=excluded.project_display,
                kind=excluded.kind,
                title=excluded.title,
                content=excluded.content,
                refs_json=excluded.refs_json,
                tags=excluded.tags,
                importance=excluded.importance,
                updated_at=excluded.updated_at
            """,
            (
                rec.id,
                rec.project,
                rec.project_display,
                rec.kind,
                rec.title,
                rec.content,
                json.dumps(rec.refs, ensure_ascii=False),
                ",".join(rec.tags),
                rec.importance,
                rec.created_at,
                rec.updated_at,
            ),
        )
        _sync_fts_if_present(conn, rec)
        conn.commit()
    finally:
        conn.close()

    _sync_bridge_markdown_mirror()
    return rec


def delete_memory_record(memory_dir: Path | str, memory_id: str) -> bool:
    """删除指定记忆条目。"""
    mid = (memory_id or "").strip()
    if not mid or not memory_dir:
        return False
    conn = _connect_db(Path(memory_dir), create=False)
    if conn is None:
        return False
    try:
        if not _has_table(conn, "memories"):
            return False
        cur = conn.execute("DELETE FROM memories WHERE id=?", (mid,))
        if _has_table(conn, "memories_fts"):
            try:
                conn.execute("DELETE FROM memories_fts WHERE mem_id=?", (mid,))
            except sqlite3.Error:
                pass
        conn.commit()
        deleted = cur.rowcount > 0
    finally:
        conn.close()
    if deleted:
        _sync_bridge_markdown_mirror()
    return deleted


def list_checkpoints(checkpoint_dir: Path | str, *, query: str = "") -> list[CheckpointRecord]:
    """读取本机检查点快照索引列表。"""
    if not checkpoint_dir:
        return []
    idx = Path(checkpoint_dir) / "index.json"
    if not idx.is_file():
        return []
    try:
        raw = json.loads(idx.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []

    q = (query or "").strip().casefold()
    out: list[CheckpointRecord] = []
    for row in raw:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        try:
            local = checkpoint_path(checkpoint_dir, row["id"])
        except (ValueError, OSError):
            continue
        rec = CheckpointRecord(
            id=str(row.get("id") or ""),
            title=str(row.get("title") or ""),
            workspace=str(row.get("workspace") or ""),
            created_at=str(row.get("created_at") or ""),
            created_ts=float(row.get("created_ts") or 0.0),
            chars=int(row.get("chars") or 0),
            path=str(local), directory=str(local.parent),
            preview=str(row.get("preview") or ""),
            auto=bool(row.get("auto", False)),
        )
        if q:
            hay = " ".join([rec.id, rec.title, rec.workspace, rec.preview]).casefold()
            if q not in hay:
                continue
        out.append(rec)
    return out


def read_checkpoint_body(ckpt: CheckpointRecord, *, max_chars: int = 6000) -> str:
    """读取检查点 Markdown 正文（若文件不存在则回退到 preview）。"""
    if ckpt.directory:
        p = checkpoint_path(ckpt.directory, ckpt.id)
        if p.is_file():
            try:
                with p.open(encoding="utf-8", errors="replace") as source:
                    text = source.read(max_chars + 1).strip()
                if len(text) > max_chars:
                    return text[:max_chars] + "\n...(内容较长，完整内容请调用 machine_load_checkpoint 读取)"
                return text
            except OSError:
                pass
    return ckpt.preview.strip() or f"检查点 {ckpt.id}"


def delete_checkpoint_record(checkpoint_dir: Path | str, ckpt_id: str) -> bool:
    """删除检查点索引记录及对应快照文件。"""
    cid = (ckpt_id or "").strip()
    if not cid or not checkpoint_dir:
        return False
    cdir = Path(checkpoint_dir)
    with resource_lock(cdir / "index.json"):
        return _delete_locked(cdir, cid)


def _delete_locked(cdir, cid):
    idx = cdir / "index.json"
    if not idx.is_file():
        return False
    try:
        raw = json.loads(idx.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, list):
        return False

    kept: list[Any] = []
    removed_path = ""
    found = False
    for row in raw:
        if isinstance(row, dict) and str(row.get("id") or "") == cid:
            found = True
            removed_path = checkpoint_path(cdir, cid)
            continue
        kept.append(row)
    if not found:
        return False

    atomic_json(idx, kept)
    if removed_path:
        try:
            p = Path(removed_path)
            if p.is_file():
                p.unlink()
        except OSError:
            pass
    return True


def build_memories_injection_prompt(
    connector_name: str,
    records: list[MemoryRecord],
    *,
    max_total_chars: int = 5500,
) -> str:
    """将选中的 1 条或多条记忆拼装成结构化、开箱即用的 Gemini 注入指令。"""
    prefix = mention_prefix(connector_name)
    if not records:
        return f"{prefix}请先调用 machine_memory_recall 检索当前项目的长期记忆后继续。"

    header = (
        f"{prefix}以下是我从本机记忆库主动注入的上下文记忆（共 {len(records)} 条）。"
        "请直接吸收并严格遵守其中的规则、路径与经验，完成后简短确认「已加载记忆」即可等待我下一步指令：\n"
    )
    parts = [header]
    used = len(header)
    for idx, rec in enumerate(records, start=1):
        meta = f"[{rec.kind_label} | 项目: {rec.project_display}]"
        block_lines = [f"\n### {idx}. {rec.title} {meta}"]
        if rec.tags:
            block_lines.append(f"标签：{', '.join(rec.tags)}")
        if rec.refs:
            block_lines.append("关联文件：" + " ; ".join(rec.refs[:5]))
        remaining = max_total_chars - used - 240
        if remaining <= 120:
            block_lines.append(f"（内容精简，详情可调 machine_memory_recall 搜索「{rec.title}」）")
            parts.append("\n".join(block_lines))
            break
        body = rec.content.strip()
        if len(body) > remaining:
            body = body[:remaining] + f"\n...(已截断，完整内容可调 machine_memory_recall 搜索「{rec.title}」)"
        block_lines.append(body)
        chunk = "\n".join(block_lines)
        parts.append(chunk)
        used += len(chunk)
    return "\n".join(parts) + "\n"


def build_checkpoint_injection_prompt(
    connector_name: str,
    ckpt: CheckpointRecord,
    *,
    embed_body_max_chars: int = 3200,
) -> str:
    """将指定检查点快照拼装为新对话一键续命指令（短快照直嵌正文，长快照引导直读）。"""
    prefix = mention_prefix(connector_name)
    body = read_checkpoint_body(ckpt, max_chars=embed_body_max_chars)
    ws_note = f"（工作区：{ckpt.workspace}）" if ckpt.workspace else ""
    if ckpt.chars > embed_body_max_chars:
        return (
            f"{prefix}请调用 machine_load_checkpoint(checkpoint_id=\"{ckpt.id}\") "
            f"读取交接检查点「{ckpt.display_title}」{ws_note}，"
            "然后简明总结当前进度与下一步计划，等待我指示继续。\n"
            f"快照摘要：{ckpt.preview[:300]}\n"
        )
    return (
        f"{prefix}以下是我从本机检查点「{ckpt.display_title}」（ID: {ckpt.id}）{ws_note}注入的交接上下文，"
        "请直接恢复状态、简明复述下一步计划并等待我继续指令：\n\n"
        f"{body}\n"
    )
