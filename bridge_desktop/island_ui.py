"""Gemini Bridge Desktop — 随动吸附「桌面灵动岛」Tkinter + Win32 原生悬浮 UI。"""

from __future__ import annotations

import os
import queue
import threading
import time
import tkinter as tk
from typing import Any
import webbrowser

from . import __version__
from .auto_mention import AutoMentionWatcher, ensure_gemini_task_mode
from .bridge_client import BridgeClient, BridgeClientError
from .browser_helper import (
    browser_profile_dir,
    clear_isolated_browser_state,
    get_cursor_trace_enabled,
    get_isolated_browser_info,
    import_cookies_to_isolated_browser,
    open_isolated_browser,
    set_cursor_trace_enabled,
)
from .subagent_helper import (
    build_review_prompt as build_subagent_review_prompt,
    build_worker_prompt as build_subagent_worker_prompt,
    claim_subagent_task,
    clear_finished_subagent_tasks,
    delete_subagent_task,
    enqueue_subagent_task,
    get_subagent_settings,
    list_subagent_tasks,
    set_subagent_settings,
)
from .config import bridge_state_dir, desktop_config_dir, load_config, save_config
from .memory_store import (
    CheckpointRecord,
    MemoryRecord,
    build_checkpoint_injection_prompt,
    build_memories_injection_prompt,
    list_checkpoints,
    list_memories,
    list_memory_projects,
)
from .memory_studio import MemoryStudioWindow
from .prompts import (
    build_compact_prompt,
    build_memory_recall_prompt,
    build_memory_save_prompt,
    build_resume_prompt,
    build_workspace_kickoff_prompt,
    mention_prefix,
)
from .self_updater import (
    RELEASES_PAGE_URL,
    apply_desktop_update,
    check_desktop_update,
    get_install_root,
    relaunch_desktop_island,
)
from .sound import play_chime_async
from .win32_dock import (
    GeminiWindowState,
    GlobalHotkeyListener,
    NativeTrayIcon,
    Rect,
    apply_floating_window_style,
    apply_round_region,
    compute_dock_geometry,
    detect_windows_dark_mode,
    enable_high_dpi,
    find_gemini_desktop_window,
    focus_and_paste_into_gemini,
    get_cursor_pos,
    get_foreground_hwnd,
    get_work_area,
    move_window_fast,
    resolve_toplevel_hwnd,
    should_island_be_visible,
)

PALETTES: dict[str, dict[str, Any]] = {
    "light": {
        "bg": "#F7F8FC",
        "surface": "#FFFFFF",
        "surface_alt": "#EEF2FA",
        "border": "#D7DFEE",
        "border_rgb": (215, 223, 238),
        "ink": "#182033",
        "muted": "#5C6880",
        "accent": "#3367E8",
        "accent_hover": "#2553C7",
        "accent_soft": "#E8F0FE",
        "ok": "#189E5C",
        "ok_soft": "#E4F7ED",
        "warn": "#D97706",
        "warn_soft": "#FEF3C7",
        "danger": "#DC2626",
        "danger_soft": "#FEE2E2",
        "btn_bg": "#EEF2FA",
        "btn_hover": "#E0E7F5",
        "input_bg": "#FFFFFF",
        "dark": False,
    },
    "dark": {
        "bg": "#151923",
        "surface": "#1C2230",
        "surface_alt": "#242C3D",
        "border": "#2E384D",
        "border_rgb": (46, 56, 77),
        "ink": "#EEF2FA",
        "muted": "#9AA6BF",
        "accent": "#5B8CFF",
        "accent_hover": "#749EFF",
        "accent_soft": "#223152",
        "ok": "#34D399",
        "ok_soft": "#17362C",
        "warn": "#FBBF24",
        "warn_soft": "#3D3117",
        "danger": "#F87171",
        "danger_soft": "#3F1E22",
        "btn_bg": "#252E42",
        "btn_hover": "#303B54",
        "input_bg": "#11151F",
        "dark": True,
    },
}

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
    for row in existing:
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


def resolve_palette(theme_setting: str) -> dict[str, Any]:
    if theme_setting == "dark":
        return PALETTES["dark"]
    if theme_setting == "light":
        return PALETTES["light"]
    return PALETTES["dark"] if detect_windows_dark_mode() else PALETTES["light"]


def format_approval_risk(approval: dict[str, Any]) -> tuple[str, str]:
    action = str(approval.get("action") or "")
    impact = str(approval.get("impact") or "").lower()
    if impact in ("high", "critical") or action.startswith("machine_") or action in ("delete", "push", "power"):
        return "高权限操作", "danger"
    return "需要本机确认", "warn"


def summarize_tokens(activities: list[dict[str, Any]]) -> str:
    total = 0
    for item in activities:
        try:
            total += int(item.get("estTokens") or item.get("est_tokens") or 0)
        except (TypeError, ValueError):
            pass
    if total >= 1000:
        return f"{total / 1000:.1f}K"
    return str(total)


def format_tokens_short(n: int) -> str:
    val = max(0, int(n))
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M".replace(".0M", "M")
    if val >= 1000:
        return f"{val // 1000}K" if val >= 10_000 else f"{val / 1000:.1f}K"
    return str(val)


def compute_desktop_context_metrics(
    activities: list[dict[str, Any]],
    *,
    limit_tokens: int = 256000,
    baseline_seq: int = 0,
    base_tokens: int = 12000,
) -> dict[str, Any]:
    """基于本机 MCP 工具调用历史估算桌面端当前对话负载与警戒水位。"""
    lim = int(limit_tokens) if int(limit_tokens) in (128000, 256000, 1000000) else 256000
    tool_tokens = 0
    tool_calls = 0
    max_seq = int(baseline_seq or 0)
    for idx, item in enumerate(activities or []):
        try:
            seq_val = int(item.get("seq") or item.get("id_num") or 0)
        except (TypeError, ValueError):
            seq_val = 0
        if seq_val > max_seq:
            max_seq = seq_val
        if baseline_seq > 0 and seq_val > 0 and seq_val <= baseline_seq:
            continue
        if baseline_seq > 0 and seq_val == 0 and idx >= 0:
            continue
        tool_calls += 1
        try:
            t = int(item.get("estTokens") or item.get("est_tokens") or 0)
        except (TypeError, ValueError):
            t = 0
        tool_tokens += max(t, 450)
    total = int(base_tokens) + tool_tokens
    pct = min(100.0, (total / float(lim)) * 100.0)
    level = "danger" if pct >= 80.0 else ("warn" if pct >= 55.0 else "ok")
    return {
        "totalTokens": total,
        "baseTokens": int(base_tokens),
        "toolTokens": tool_tokens,
        "toolCalls": tool_calls,
        "limitTokens": lim,
        "pct": pct,
        "level": level,
        "maxSeq": max_seq,
    }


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


class DesktopIslandApp:
    """独立桌面灵动岛主控制器（Tk 主线程渲染 + 后台守护线程轮询）。"""

    BAR_WIDTH = 708
    BAR_HEIGHT = 46
    POPUP_WIDTH = 462

    def __init__(
        self,
        *,
        config_dir=None,
        state_dir=None,
        force_floating: bool = False,
        enable_system_hooks: bool = True,
    ) -> None:
        enable_high_dpi()
        self.config_dir = config_dir
        self.cfg = load_config(config_dir)
        if force_floating:
            self.cfg["dockPosition"] = "floating"
            self.cfg["autoHideWhenUnfocused"] = False
        self.client = BridgeClient(state_dir or bridge_state_dir(self.cfg.get("bridgeStateDir", "")))
        self.palette = resolve_palette(self.cfg.get("theme", "auto"))

        # 运行时状态
        self.dashboard: dict[str, Any] | None = None
        self.approvals: list[dict[str, Any]] = []
        self.activities: list[dict[str, Any]] = []
        self.last_error: str = ""
        self.active_drawer: str | None = None  # None | "records" | "permissions" | "memory" | "settings"
        self.selected_project_id: str = ""
        self.manually_hidden: bool = False
        self.gemini_state = GeminiWindowState(found=False)
        self._last_geometry: tuple[int, int, int, int] | None = None
        self._visible: bool = False
        self._closing: bool = False
        self._ui_queue: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._seen_approval_ids: set[str] = set()
        self._auto_approved_count: int = 0
        self._last_auto_policy_sync_at: float = 0.0
        self._active_call_ids: set[str] = set()
        self._active_call_since: float = 0.0
        self._update_info: dict[str, Any] = {}
        self._update_checking: bool = False
        self._update_applying: bool = False
        self._update_notified_ver: str = ""
        self._ctx_baseline_seq: int = 0
        self._toast_text: str = ""
        self._toast_tone: str = "ok"
        self._toast_until: float = 0.0
        self._startup_grace_until: float = time.time() + 6.0
        self._drag_state: dict[str, Any] | None = None
        self._poll_inflight: bool = False
        self._last_popup_sig: str = ""
        self._memory_studio: MemoryStudioWindow | None = None
        self._mem_drawer_tab: str = "memories"  # "memories" | "checkpoints" | "projects"
        self._mem_drawer_search: str = ""
        self._mem_drawer_list_frame: tk.Frame | None = None
        self._mem_drawer_canvas: tk.Canvas | None = None
        self._mem_drawer_tab_btns: dict[str, tk.Label] = {}
        self._ctx_picker_mode: str | None = None  # None | "resume" | "save" | "recall"
        self._ctx_resume_sub: str = "checkpoints"  # "checkpoints" | "projects"
        self._ctx_save_project: str = ""
        self._ctx_save_kind: str = "auto"
        self._ctx_save_target_id: str = ""
        self._ctx_recall_project: str = "all"
        self._ws_adding: bool = False
        self._ws_add_path: str = ""
        self._ws_add_name: str = ""
        self._ws_switching_id: str = ""
        self._sa_tasks: list[dict[str, Any]] = []
        self._sa_counts: dict[str, int] = {"pending": 0, "running": 0, "done": 0, "failed": 0, "total": 0}
        self._sa_settings: dict[str, bool] = {"orchestratorEnabled": False, "delegateBrowser": True, "delegateHeavy": True}
        self._sa_adding: bool = False
        self._sa_add_title: str = ""
        self._sa_add_inst: str = ""
        self._sa_last_read: float = 0.0

        # 构建 Tk 主窗口（胶囊灵动岛）
        self.root = tk.Tk()
        self.root.title("Gemini Bridge Desktop")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", bool(self.cfg.get("alwaysOnTop", True)))
        self.root.configure(bg=self.palette["border"])
        self.root.resizable(False, False)

        # 上方独立弹层窗口（待审批卡片 / 抽屉 / Toast）
        self.popup = tk.Toplevel(self.root)
        self.popup.title("Gemini Bridge Panel")
        self.popup.overrideredirect(True)
        self.popup.attributes("-topmost", True)
        self.popup.configure(bg=self.palette["border"])
        self.popup.resizable(False, False)
        self.popup.withdraw()

        self._bar_widgets: dict[str, Any] = {}
        self._build_bar()
        self.root.update_idletasks()
        self._apply_native_styles()

        # 系统托盘、全局热键与无侵入自动续挂 @ 守望器
        self._hotkey: GlobalHotkeyListener | None = None
        self._tray: NativeTrayIcon | None = None
        self._auto_mention: AutoMentionWatcher | None = None
        if enable_system_hooks:
            self._init_system_hooks()

    def _init_system_hooks(self) -> None:
        if self.cfg.get("hotkeyEnabled", True):
            self._hotkey = GlobalHotkeyListener(lambda: self._schedule(self._on_paste_mention))
            self._hotkey.start()
        self._tray = NativeTrayIcon(
            tooltip=f"Gemini Bridge 桌面灵动岛 v{__version__}",
            on_toggle=lambda: self._schedule(self.toggle_manual_visibility),
            on_paste_mention=lambda: self._schedule(self._on_paste_mention),
            on_open_memory=lambda: self._schedule(self.open_memory_studio),
            on_open_settings=lambda: self._schedule(lambda: self.toggle_drawer("settings", force_open=True)),
            on_quit=lambda: self._schedule(self.shutdown),
        )
        self._tray.start()
        store_root = self.config_dir or desktop_config_dir()
        self._auto_mention = AutoMentionWatcher(
            store_path=store_root / "activated_chats.json",
            get_context=self._get_auto_mention_context,
            on_state_change=lambda: self._schedule(self._update_bar_visuals),
            on_injected=lambda name: self._schedule(
                lambda n=name: self.show_toast(f"@{n}：已自动写入输入框（未改动剪贴板）", "ok", 1.8)
            ),
        )
        self._auto_mention.start()

    def _get_auto_mention_context(self) -> dict[str, Any]:
        name = str(self.cfg.get("connectorName", "Gemini Bridge") or "Gemini Bridge")
        active_calls = (self.dashboard or {}).get("activeCalls") or []
        return {
            "hwnd": self.gemini_state.hwnd if self.gemini_state.found else 0,
            "is_foreground": bool(self.gemini_state.found and self.gemini_state.is_foreground),
            "enabled": bool(self.cfg.get("autoMentionEnabled", True)),
            "all_chats": bool(self.cfg.get("autoMentionAllChats", False)),
            "has_active_calls": bool(active_calls),
            "has_pending_approvals": bool(self.approvals),
            "connector_name": name,
            "mention_text": mention_prefix(name),
        }

    def _schedule(self, fn) -> None:
        """线程安全地将回调投递到主线程队列，绝不从后台线程直接调用 Tk root.after 避免与锁发生 AB-BA 死锁。"""
        if self._closing:
            return
        try:
            self._ui_queue.put_nowait(fn)
        except Exception:
            pass

    def _drain_ui_queue(self) -> None:
        if self._closing:
            return
        processed = 0
        while not self._closing and processed < 64:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1
            try:
                fn()
            except Exception:
                pass
        if not self._closing:
            self.root.after(25, self._drain_ui_queue)

    def _own_hwnds(self) -> set[int]:
        out: set[int] = set()
        for win in (self.root, self.popup):
            try:
                wid = int(win.winfo_id())
                if wid:
                    out.add(wid)
                    top = resolve_toplevel_hwnd(wid)
                    if top:
                        out.add(top)
            except Exception:
                pass
        if self._memory_studio is not None:
            out.update(self._memory_studio.hwnds())
        return out

    def _apply_native_styles(self) -> None:
        try:
            apply_floating_window_style(
                int(self.root.winfo_id()),
                no_activate=True,
                always_on_top=bool(self.cfg.get("alwaysOnTop", True)),
                dark_mode=bool(self.palette["dark"]),
                border_rgb=self.palette["border_rgb"],
            )
            # 抽屉打开时允许用户输入（连接名/路径/记忆搜索/项目库名），仅审批卡/Toast 时保持不抢焦点
            popup_needs_input = self.active_drawer in ("settings", "memory") or (
                self.active_drawer == "context" and self._ctx_picker_mode is not None
            )
            apply_floating_window_style(
                int(self.popup.winfo_id()),
                no_activate=not popup_needs_input,
                always_on_top=True,
                dark_mode=bool(self.palette["dark"]),
                border_rgb=self.palette["border_rgb"],
            )
        except Exception:
            pass

    def _make_btn(
        self,
        parent: tk.Widget,
        text: str,
        command,
        *,
        tone: str = "ghost",
        padx: int = 8,
        pady: int = 3,
        font_size: int = 9,
        bold: bool = False,
    ) -> tk.Label:
        p = self.palette
        if tone == "primary":
            bg, fg, hover = p["accent"], "#FFFFFF", p["accent_hover"]
        elif tone == "ok":
            bg, fg, hover = p["ok_soft"], p["ok"], p["ok_soft"]
        elif tone == "warn":
            bg, fg, hover = p["warn_soft"], p["warn"], p["warn_soft"]
        elif tone == "danger":
            bg, fg, hover = p["danger_soft"], p["danger"], p["danger_soft"]
        else:
            bg, fg, hover = p["btn_bg"], p["ink"], p["btn_hover"]

        lbl = tk.Label(
            parent,
            text=text,
            bg=bg,
            fg=fg,
            padx=padx,
            pady=pady,
            cursor="hand2",
            font=("Microsoft YaHei UI", font_size, "bold" if bold else "normal"),
        )
        lbl._gb_base_bg = bg  # type: ignore[attr-defined]
        lbl._gb_hover_bg = hover  # type: ignore[attr-defined]

        def _enter(_e):
            try:
                lbl.configure(bg=lbl._gb_hover_bg)  # type: ignore[attr-defined]
            except Exception:
                pass

        def _leave(_e):
            try:
                lbl.configure(bg=lbl._gb_base_bg)  # type: ignore[attr-defined]
            except Exception:
                pass

        lbl.bind("<Enter>", _enter)
        lbl.bind("<Leave>", _leave)
        lbl.bind("<Button-1>", lambda _e: command())
        return lbl

    def _build_bar(self) -> None:
        for child in self.root.winfo_children():
            if child is not self.popup:
                child.destroy()

        p = self.palette
        self.root.configure(bg=p["border"])
        shell = tk.Frame(self.root, bg=p["surface"], padx=10, pady=6)
        shell.pack(fill="both", expand=True, padx=1, pady=1)

        # 左侧状态点 + 拖拽区 + 状态文字
        left = tk.Frame(shell, bg=p["surface"])
        left.pack(side="left", fill="y")

        dot = tk.Canvas(left, width=12, height=12, bg=p["surface"], highlightthickness=0, cursor="fleur")
        dot_id = dot.create_oval(2, 2, 10, 10, fill=p["muted"], outline="")
        dot.pack(side="left", padx=(0, 6))

        status_lbl = tk.Label(
            left,
            text="连接中…",
            bg=p["surface"],
            fg=p["ink"],
            font=("Microsoft YaHei UI", 9, "bold"),
            cursor="fleur",
            anchor="w",
        )
        status_lbl.pack(side="left", padx=(0, 4))

        for drag_w in (dot, status_lbl, left, shell):
            drag_w.bind("<ButtonPress-1>", self._on_drag_start)
            drag_w.bind("<B1-Motion>", self._on_drag_move)
            drag_w.bind("<ButtonRelease-1>", self._on_drag_end)
            drag_w.bind("<Double-Button-1>", self._on_drag_reset)

        # 中间高频动作按钮
        mid = tk.Frame(shell, bg=p["surface"])
        mid.pack(side="left", padx=(8, 4))

        mention_btn = self._make_btn(mid, "⚡ 贴 @", self._on_paste_mention, tone="primary", padx=9, pady=3, bold=True)
        mention_btn.pack(side="left", padx=(0, 4))

        auto_mention_btn = self._make_btn(mid, "自动@", self._on_toggle_auto_mention_btn, padx=6, pady=3)
        auto_mention_btn.pack(side="left", padx=(0, 5))

        ctx_btn = self._make_btn(mid, "● 12K · 5%", lambda: self.toggle_drawer("context"), padx=7, pady=3)
        ctx_btn.pack(side="left", padx=(0, 5))

        mem_btn = self._make_btn(mid, "🧠 记忆", lambda: self.toggle_drawer("memory"), padx=8, pady=3)
        mem_btn.pack(side="left", padx=(0, 4))

        ws_btn = self._make_btn(mid, "工作区", lambda: self.toggle_drawer("workspace"), padx=7, pady=3)
        ws_btn.pack(side="left", padx=(0, 4))

        sa_btn = self._make_btn(mid, "子代理", lambda: self.toggle_drawer("subagent"), padx=7, pady=3)
        sa_btn.pack(side="left")

        # 右侧功能按钮
        right = tk.Frame(shell, bg=p["surface"])
        right.pack(side="right")

        rec_btn = self._make_btn(right, "记录", lambda: self.toggle_drawer("records"), padx=7, pady=3)
        rec_btn.pack(side="left", padx=(0, 4))

        perm_btn = self._make_btn(right, "权限", lambda: self.toggle_drawer("permissions"), padx=7, pady=3)
        perm_btn.pack(side="left", padx=(0, 4))

        update_btn = self._make_btn(
            right,
            "⬆ 新版",
            lambda: self.toggle_drawer("settings", force_open=True),
            tone="warn",
            padx=7,
            pady=3,
            bold=True,
        )
        # 仅在检测到新版本时显示，平时隐藏不占宽度

        set_btn = self._make_btn(right, "⚙", lambda: self.toggle_drawer("settings"), padx=6, pady=3)
        set_btn.pack(side="left", padx=(0, 4))

        dock_icon = "归位" if self.cfg.get("dockPosition") == "floating" else ("贴顶" if self.cfg.get("dockPosition") == "top" else "贴底")
        dock_btn = self._make_btn(right, dock_icon, self._cycle_dock_mode, padx=6, pady=3)
        dock_btn.pack(side="left", padx=(0, 4))

        hide_btn = self._make_btn(right, "—", self.hide_to_tray, padx=6, pady=3)
        hide_btn.pack(side="left")

        self._bar_widgets = {
            "shell": shell,
            "dot": dot,
            "dot_id": dot_id,
            "status_lbl": status_lbl,
            "auto_mention_btn": auto_mention_btn,
            "ctx_btn": ctx_btn,
            "mem_btn": mem_btn,
            "ws_btn": ws_btn,
            "sa_btn": sa_btn,
            "rec_btn": rec_btn,
            "perm_btn": perm_btn,
            "update_btn": update_btn,
            "set_btn": set_btn,
            "dock_btn": dock_btn,
        }

    # --- 拖拽自由微调 / 悬浮定位 ---

    def _measure_bar_size(self) -> tuple[int, int]:
        try:
            self.root.update_idletasks()
            w = max(460, int(self.root.winfo_reqwidth()))
            h = max(38, int(self.root.winfo_reqheight()))
            return w, h
        except Exception:
            return self.BAR_WIDTH, self.BAR_HEIGHT

    def _on_drag_start(self, event) -> None:
        cur = get_cursor_pos()
        sx, sy = cur if cur is not None else (int(event.x_root), int(event.y_root))
        wx, wy = int(self.root.winfo_x()), int(self.root.winfo_y())
        bw, bh = self._last_geometry[:2] if self._last_geometry else self._measure_bar_size()
        dock_pos = str(self.cfg.get("dockPosition", "bottom"))
        rect = self.gemini_state.rect if (self.gemini_state.found and not self.gemini_state.minimized) else None

        in_gemini = dock_pos in ("bottom", "top") and rect is not None and rect.width > bw + 16 and rect.height > bh + 48
        if in_gemini and rect is not None:
            min_x, max_x = rect.left + 8, rect.right - bw - 8
            min_y, max_y = rect.top + 36, rect.bottom - bh - 6
        else:
            work = get_work_area()
            min_x, max_x = work.left + 8, work.right - bw - 8
            min_y, max_y = work.top + 8, work.bottom - bh - 8

        popup_hwnd = 0
        popup_dx = 0
        popup_dy = 0
        if self._last_popup_sig != "none":
            try:
                if self.popup.winfo_viewable():
                    popup_hwnd = int(self.popup.winfo_id())
                    popup_dx = int(self.popup.winfo_x()) - wx
                    popup_dy = int(self.popup.winfo_y()) - wy
            except Exception:
                popup_hwnd = 0

        self._drag_state = {
            "sx": sx,
            "sy": sy,
            "wx": wx,
            "wy": wy,
            "nx": wx,
            "ny": wy,
            "bw": bw,
            "bh": bh,
            "min_x": min_x,
            "max_x": max(min_x, max_x),
            "min_y": min_y,
            "max_y": max(min_y, max_y),
            "in_gemini": in_gemini,
            "dock_pos": dock_pos,
            "rect": rect,
            "root_hwnd": resolve_toplevel_hwnd(int(self.root.winfo_id())),
            "popup_hwnd": resolve_toplevel_hwnd(popup_hwnd) if popup_hwnd else 0,
            "popup_dx": popup_dx,
            "popup_dy": popup_dy,
            "moved": False,
        }

    def _on_drag_move(self, event) -> None:
        st = self._drag_state
        if not st:
            return
        cur = get_cursor_pos()
        cx, cy = cur if cur is not None else (int(event.x_root), int(event.y_root))
        dx = cx - st["sx"]
        dy = cy - st["sy"]
        if not st["moved"] and abs(dx) < 3 and abs(dy) < 3:
            return
        nx = max(st["min_x"], min(st["max_x"], st["wx"] + dx))
        ny = max(st["min_y"], min(st["max_y"], st["wy"] + dy))
        if st["moved"] and nx == st["nx"] and ny == st["ny"]:
            return
        st["moved"] = True
        st["nx"] = nx
        st["ny"] = ny
        # 直接走 Win32 SetWindowPos 原生位移动画，零 Tk 布局重算、零圆角重建
        move_window_fast(st["root_hwnd"], nx, ny)
        if st["popup_hwnd"]:
            move_window_fast(st["popup_hwnd"], nx + st["popup_dx"], ny + st["popup_dy"])

    def _on_drag_end(self, _event) -> None:
        st = self._drag_state
        self._drag_state = None
        if not st or not st["moved"]:
            return
        nx, ny, bw, bh = st["nx"], st["ny"], st["bw"], st["bh"]
        rect = st["rect"]
        if st["in_gemini"] and rect is not None:
            base_x = rect.left + (rect.width - bw) // 2
            self.cfg["offsetX"] = int(nx - base_x)
            if st["dock_pos"] == "top":
                self.cfg["offsetY"] = int(ny - (rect.top + 42))
            else:
                self.cfg["offsetY"] = int((rect.bottom - bh) - ny)
        else:
            self.cfg["floatingX"] = int(nx)
            self.cfg["floatingY"] = int(ny)

        self.root.geometry(f"{bw}x{bh}+{nx}+{ny}")
        self._last_geometry = (bw, bh, nx, ny)
        self._reposition_popup()
        save_config(self.cfg, self.config_dir)
        self._update_bar_visuals()

    def _on_drag_reset(self, _event) -> None:
        """双击左侧状态区：一键重置吸附偏移量，居中贴合 Gemini 桌面端。"""
        if self.cfg.get("dockPosition") == "floating":
            self.cfg["dockPosition"] = "bottom"
            self.cfg["autoHideWhenUnfocused"] = True
        self.cfg["offsetX"] = 0
        self.cfg["offsetY"] = 10
        save_config(self.cfg, self.config_dir)
        self._update_bar_visuals()
        self._tick_dock(force=True)
        self.show_toast("已居中归位至 Gemini 桌面端", "ok")

    # --- 核心动作 ---

    def show_toast(self, text: str, tone: str = "ok", duration_sec: float = 2.6) -> None:
        self._toast_text = text
        self._toast_tone = tone
        self._toast_until = time.time() + duration_sec
        self._render_popup(force=True)

    def _paste_text_action(
        self,
        text: str,
        label: str,
        *,
        new_chat: bool = False,
        use_clipboard: bool = True,
    ) -> None:
        paste = bool(self.cfg.get("pasteDirectlyIntoGemini", True))
        hwnd = self.gemini_state.hwnd if self.gemini_state.found else 0
        if self.active_drawer is not None:
            self.active_drawer = None
            self._last_popup_sig = "none"
            self.popup.withdraw()
            self._apply_native_styles()
            self._update_bar_visuals()

        def _worker() -> None:
            ok, msg = focus_and_paste_into_gemini(
                text,
                hwnd,
                paste=paste,
                new_chat=new_chat,
                use_clipboard=use_clipboard,
            )
            self._schedule(lambda: self.show_toast(f"{label}：{msg}", "ok" if ok else "danger"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_paste_mention(self) -> None:
        name = self.cfg.get("connectorName", "Gemini Bridge")
        if self._auto_mention is not None:
            self._auto_mention.mark_manual_mention()
        self._paste_text_action(mention_prefix(name), f"@{name}", use_clipboard=False)

    def _on_toggle_auto_mention_btn(self) -> None:
        enabled = bool(self.cfg.get("autoMentionEnabled", True))
        all_chats = bool(self.cfg.get("autoMentionAllChats", False))
        if not enabled:
            self.cfg["autoMentionEnabled"] = True
            save_config(self.cfg, self.config_dir)
            if self._auto_mention is not None:
                self._auto_mention.mark_manual_mention()
            self._update_bar_visuals()
            self.show_toast("已开启自动添加 @（当前对话聚焦空框自动补挂，不碰剪贴板）", "ok")
            return
        if all_chats:
            self.cfg["autoMentionEnabled"] = False
            save_config(self.cfg, self.config_dir)
            self._update_bar_visuals()
            self.show_toast("已关闭自动添加 @", "ok")
            return
        if self._auto_mention is not None:
            chat_key = self._auto_mention.get_current_chat_key()
            if chat_key:
                now_on, _ = self._auto_mention.toggle_current_chat()
                self._update_bar_visuals()
                self.show_toast(
                    "已为当前对话开启自动补 @" if now_on else "已取消当前对话自动补 @（再点 ⚡ 贴 @ 可重新开启）",
                    "ok",
                )
                return
        self.cfg["autoMentionEnabled"] = False
        save_config(self.cfg, self.config_dir)
        self._update_bar_visuals()
        self.show_toast("已关闭自动添加 @", "ok")

    def _on_paste_compact(self) -> None:
        name = self.cfg.get("connectorName", "Gemini Bridge")
        self._paste_text_action(build_compact_prompt(name), "/compact")

    def _open_memory_dir(self, kind: str = "memory") -> None:
        def _worker() -> None:
            try:
                self.client.open_memory_dir(kind=kind)
                label = "记忆文件夹" if kind == "memory" else "检查点文件夹"
                self._schedule(lambda: self.show_toast(f"已打开{label}", "ok"))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"打开目录失败：{m}", "danger", 3.5))

        threading.Thread(target=_worker, daemon=True).start()

    def _cycle_dock_mode(self) -> None:
        # 顶栏快捷按钮只在「贴底 / 贴顶」之间切换并居中归位，防止误切为脱离桌面端的全局悬浮
        cur = self.cfg.get("dockPosition", "bottom")
        nxt = "top" if cur == "bottom" else "bottom"
        self.cfg["dockPosition"] = nxt
        self.cfg["offsetX"] = 0
        self.cfg["offsetY"] = 10
        self.cfg["autoHideWhenUnfocused"] = True
        save_config(self.cfg, self.config_dir)
        names = {"bottom": "吸附在 Gemini 底部", "top": "吸附在 Gemini 顶部"}
        self._update_bar_visuals()
        self._tick_dock(force=True)
        self.show_toast(f"停靠模式：{names[nxt]}", "ok")

    def hide_to_tray(self) -> None:
        self.manually_hidden = True
        self.active_drawer = None
        self.popup.withdraw()
        self.root.withdraw()
        self._visible = False

    def toggle_manual_visibility(self) -> None:
        if self.manually_hidden or not self._visible:
            self.manually_hidden = False
            self.root.deiconify()
            self._visible = True
            self._tick_dock(force=True)
        else:
            self.hide_to_tray()

    def toggle_drawer(self, tab: str, *, force_open: bool = False) -> None:
        if not force_open and self.active_drawer == tab:
            self.active_drawer = None
        else:
            self.manually_hidden = False
            self.active_drawer = tab
        self._apply_native_styles()
        self._update_bar_visuals()
        self._render_popup(force=True)
        if self.active_drawer is not None:
            self._trigger_poll_now()

    # --- 后台轮询与状态刷新 ---

    def _trigger_poll_now(self) -> None:
        if self._poll_inflight or self._closing:
            return
        self._poll_inflight = True

        def _worker() -> None:
            dash = None
            approvals: list[dict[str, Any]] = []
            auto_approved: list[dict[str, Any]] = []
            activities: list[dict[str, Any]] = []
            err = ""
            auto_mode = bool(self.cfg.get("autoApproveAll", False))
            try:
                dash = self.client.get_dashboard()
                svc_state = (dash.get("service") or {}).get("state")
                if svc_state == "ready":
                    approvals = self.client.list_approvals()
                    if auto_mode and approvals:
                        approvals, auto_approved = auto_approve_pending_items(self.client, approvals)
                    if self.active_drawer in ("records", "context", None):
                        activities = self.client.list_activity()
            except Exception as exc:
                err = str(exc)

            def _apply() -> None:
                self._poll_inflight = False
                self._apply_poll_result(dash, approvals, activities, err, auto_approved=auto_approved)

            self._schedule(_apply)

        threading.Thread(target=_worker, name="bridge-desktop-poll", daemon=True).start()

    def _apply_poll_result(
        self,
        dash: dict[str, Any] | None,
        approvals: list[dict[str, Any]],
        activities: list[dict[str, Any]],
        err: str,
        *,
        auto_approved: list[dict[str, Any]] | None = None,
    ) -> None:
        self.dashboard = dash
        self.last_error = err
        pending = [a for a in approvals if a.get("status", "pending") == "pending"]
        self.approvals = pending
        if activities:
            self.activities = activities[:20]

        if auto_approved:
            self._auto_approved_count += len(auto_approved)
            if self._visible and self.active_drawer is None:
                last_item = auto_approved[-1]
                label = str(last_item.get("summary") or last_item.get("action") or "本机操作").replace("\n", " ")
                self._toast_text = f"⚡ 已自动放行：{label[:26]}"
                self._toast_tone = "ok"
                self._toast_until = time.time() + 1.8

        # 维护当前选中项目（若后端默认工作区变化，或当前项不存在，跟随最新默认项目）
        projects = (dash or {}).get("projects") or []
        if projects and not any(pr.get("id") == self.selected_project_id for pr in projects):
            default_proj = next((pr for pr in projects if pr.get("isDefault")), projects[0])
            self.selected_project_id = str(default_proj.get("id") or "")

        # 若已开启「完全自动审批」，检测到新添加或未授权的工作区时自动静默同步全放行策略，防止新项目在策略层被直接 denied
        svc_ready = ((dash or {}).get("service") or {}).get("state") == "ready"
        if svc_ready and bool(self.cfg.get("autoApproveAll", False)) and self.selected_project_id:
            now_sync = time.time()
            if now_sync - self._last_auto_policy_sync_at >= 8.0:
                pkeys = _loaded_plugin_keys(dash)
                has_cmd = bool(((dash or {}).get("capabilities") or {}).get("command"))
                cur_targets = resolve_project_policy_targets(dash, self.selected_project_id)
                if cur_targets and any(_policy_needs_auto_allow(t, pkeys, has_command=has_cmd) for t in cur_targets):
                    self._last_auto_policy_sync_at = now_sync
                    self._apply_bulk_policy("allow", toast_ok=f"⚡ 已自动为「{self.selected_project_id}」同步全放行策略")

        # 新到达待确认审批 -> 响提示音 + 自动亮起
        new_ids = [str(a.get("id") or "") for a in pending if str(a.get("id") or "") not in self._seen_approval_ids]
        for aid in new_ids:
            if aid:
                self._seen_approval_ids.add(aid)
        if new_ids and self.cfg.get("soundEnabled", True):
            _, risk_tone = format_approval_risk(pending[0])
            play_chime_async("high" if risk_tone == "danger" else "normal", int(self.cfg.get("soundVolume", 80)))

        # 清理已过期审批 ID 集合，防止长期运行膨胀
        active_id_set = {str(a.get("id") or "") for a in pending}
        if len(self._seen_approval_ids) > 128:
            self._seen_approval_ids = active_id_set

        # 后台长任务完成提醒：activeCalls 从运行中变为空闲（持续 >= 2s 且当前无待审批）
        cur_calls = (dash or {}).get("activeCalls") or []
        cur_call_ids = {str(c.get("id") or c.get("action") or "") for c in cur_calls if isinstance(c, dict)}
        now_ts = time.time()
        if cur_call_ids:
            if not self._active_call_ids:
                self._active_call_since = now_ts
            self._active_call_ids = cur_call_ids
        elif self._active_call_ids:
            elapsed = now_ts - self._active_call_since
            self._active_call_ids = set()
            self._active_call_since = 0.0
            if elapsed >= 2.0 and not pending and self.cfg.get("taskDoneSound", True):
                play_chime_async("done", int(self.cfg.get("soundVolume", 80)))
                if self._visible and self.active_drawer is None and not self._toast_text:
                    self._toast_text = "✅ 本机工具任务已完成"
                    self._toast_tone = "ok"
                    self._toast_until = now_ts + 2.4

        self._update_bar_visuals()
        self._render_popup(force=False)

    def _update_bar_visuals(self) -> None:
        w = self._bar_widgets
        if not w:
            return
        p = self.palette
        svc = (self.dashboard or {}).get("service") or {}
        svc_state = svc.get("state") or ("error" if self.last_error else "offline")
        active_calls = (self.dashboard or {}).get("activeCalls") or []
        mem_info = (self.dashboard or {}).get("memoryInfo") or {}

        if self.approvals:
            dot_color = p["warn"]
            status_text = f"待审批 ({len(self.approvals)})"
        elif active_calls:
            dot_color = p["accent"]
            action_name = str(active_calls[0].get("action") or "运行中")
            status_text = f"执行: {action_name[:12]}"
        elif svc_state == "ready":
            dot_color = p["ok"]
            proj = self.selected_project_id or "Bridge 就绪"
            status_text = proj[:20]
        else:
            dot_color = p["danger"]
            status_text = "Bridge 未启动"

        w["dot"].itemconfig(w["dot_id"], fill=dot_color)
        w["status_lbl"].configure(text=status_text, fg=p["warn"] if self.approvals else p["ink"])

        mem_cnt = mem_info.get("memoryCount")
        w["mem_btn"].configure(text=f"🧠 记忆 {mem_cnt}" if isinstance(mem_cnt, int) else "🧠 记忆")

        cm = compute_desktop_context_metrics(
            self.activities,
            limit_tokens=int(self.cfg.get("contextLimitTokens", 256000)),
            baseline_seq=self._ctx_baseline_seq,
        )
        ctx_text = f"● {format_tokens_short(cm['totalTokens'])} · {int(round(cm['pct']))}%"
        w["ctx_btn"].configure(text=ctx_text)

        dock_pos = self.cfg.get("dockPosition", "bottom")
        dock_icon = "归位" if dock_pos == "floating" else ("贴顶" if dock_pos == "top" else "贴底")
        w["dock_btn"].configure(text=dock_icon)

        auto_mode = bool(self.cfg.get("autoApproveAll", False))
        w["perm_btn"].configure(text="⚡全自动" if auto_mode else "权限")

        am_btn = w.get("auto_mention_btn")
        if am_btn is not None:
            am_enabled = bool(self.cfg.get("autoMentionEnabled", True))
            am_all = bool(self.cfg.get("autoMentionAllChats", False))
            am_chat_on = bool(self._auto_mention and self._auto_mention.is_current_chat_activated())
            if not am_enabled:
                am_text, am_bg, am_fg = "自动@ 关", p["btn_bg"], p["muted"]
            elif am_all or am_chat_on:
                am_text, am_bg, am_fg = "✓ 自动@", p["ok_soft"], p["ok"]
            else:
                am_text, am_bg, am_fg = "自动@", p["btn_bg"], p["accent"]
            am_btn._gb_base_bg = am_bg  # type: ignore[attr-defined]
            am_btn.configure(text=am_text, bg=am_bg, fg=am_fg)

        # 检测到新版本时，在顶栏 ⚙ 左侧实时亮起提醒胶囊；无新版时隐藏不占宽
        upd_btn = w.get("update_btn")
        if upd_btn is not None:
            has_upd = bool(self._update_info.get("hasUpdate"))
            latest_v = str(self._update_info.get("latestVersion") or "").strip()
            if has_upd:
                upd_btn.configure(text=f"⬆ v{latest_v}" if latest_v else "⬆ 新版", bg=p["warn_soft"], fg=p["warn"])
                upd_btn._gb_base_bg = p["warn_soft"]  # type: ignore[attr-defined]
                if not upd_btn.winfo_manager():
                    upd_btn.pack(side="left", padx=(0, 4), before=w["set_btn"])
            elif upd_btn.winfo_manager():
                upd_btn.pack_forget()

        # 高亮当前打开的抽屉按钮（上下文水位随负载变色；全自动模式未展开时以绿色胶囊提示）
        self._refresh_subagent_cache(force=False)
        sa_pending = int(self._sa_counts.get("pending") or 0)
        sa_done = int(self._sa_counts.get("done") or 0) + int(self._sa_counts.get("failed") or 0)
        sa_badge_n = sa_pending + sa_done
        sa_orch_on = bool(self._sa_settings.get("orchestratorEnabled"))
        sa_btn = w["sa_btn"]
        sa_btn.configure(text=f"子代理 {sa_badge_n}" if sa_badge_n > 0 else ("子代理·主" if sa_orch_on else "子代理"))
        for key, tab_id in (
            ("ctx_btn", "context"),
            ("mem_btn", "memory"),
            ("ws_btn", "workspace"),
            ("sa_btn", "subagent"),
            ("rec_btn", "records"),
            ("perm_btn", "permissions"),
            ("set_btn", "settings"),
        ):
            btn = w[key]
            active = self.active_drawer == tab_id
            if active:
                bg, fg = p["accent_soft"], p["accent"]
            elif key == "sa_btn" and sa_pending > 0:
                bg, fg = p["warn_soft"], p["warn"]
            elif key == "sa_btn" and (sa_done > 0 or sa_orch_on):
                bg, fg = p["ok_soft"], p["ok"]
            elif key == "ctx_btn":
                if cm["level"] == "danger":
                    bg, fg = p["danger_soft"], p["danger"]
                elif cm["level"] == "warn":
                    bg, fg = p["warn_soft"], p["warn"]
                else:
                    bg, fg = p["btn_bg"], p["ok"]
            elif key == "perm_btn" and auto_mode:
                bg, fg = p["ok_soft"], p["ok"]
            else:
                bg, fg = p["btn_bg"], p["ink"]
            btn._gb_base_bg = bg  # type: ignore[attr-defined]
            btn.configure(bg=bg, fg=fg)

    # --- 弹窗 / 审批卡 / 抽屉渲染 ---

    def _popup_signature(self) -> str:
        toast_active = time.time() < self._toast_until and bool(self._toast_text)
        if self.approvals:
            a = self.approvals[0]
            return f"apr:{a.get('id')}:{len(self.approvals)}:{int(toast_active)}:{self._toast_text}"
        if self.active_drawer:
            if self.active_drawer == "records":
                act_sig = ",".join(str(x.get("id") or x.get("seq") or "") for x in self.activities[:6])
                call_sig = ",".join(str(c.get("id") or "") for c in ((self.dashboard or {}).get("activeCalls") or []))
                return f"drawer:records:{act_sig}:{call_sig}:{int(toast_active)}:{self._toast_text}"
            if self.active_drawer == "permissions":
                pols = (self.dashboard or {}).get("policies") or []
                revs = ",".join(f"{x.get('projectId')}:{x.get('revision')}" for x in pols)
                auto_flag = int(bool(self.cfg.get("autoApproveAll", False)))
                return f"drawer:perm:{self.selected_project_id}:{revs}:{auto_flag}:{self._auto_approved_count}:{int(toast_active)}:{self._toast_text}"
            if self.active_drawer == "context":
                mi = (self.dashboard or {}).get("memoryInfo") or {}
                lim = self.cfg.get("contextLimitTokens", 256000)
                return (
                    f"drawer:ctx:{lim}:{self._ctx_baseline_seq}:{len(self.activities)}:"
                    f"{self._ctx_picker_mode}:{self._ctx_resume_sub}:{self._ctx_save_project}:"
                    f"{self._ctx_save_kind}:{self._ctx_save_target_id}:{self._ctx_recall_project}:"
                    f"{mi.get('enabled')}:{mi.get('memoryCount')}:{mi.get('checkpointCount')}:{int(toast_active)}:{self._toast_text}"
                )
            if self.active_drawer == "memory":
                mi = (self.dashboard or {}).get("memoryInfo") or {}
                return f"drawer:mem:{mi.get('enabled')}:{mi.get('memoryCount')}:{mi.get('customMemoryDir')}:{int(toast_active)}:{self._toast_text}"
            if self.active_drawer == "workspace":
                projs = (self.dashboard or {}).get("projects") or []
                psig = ",".join(f"{x.get('id')}:{int(bool(x.get('isDefault')))}" for x in projs)
                return f"drawer:ws:{psig}:{int(self._ws_adding)}:{self._ws_switching_id}:{int(toast_active)}:{self._toast_text}"
            if self.active_drawer == "subagent":
                ssig = ",".join(f"{x.get('id')}:{x.get('status')}:{int(float(x.get('updatedAt') or 0))}" for x in self._sa_tasks[:12])
                osig = f"{int(bool(self._sa_settings.get('orchestratorEnabled')))}:{int(bool(self._sa_settings.get('delegateBrowser', True)))}:{int(bool(self._sa_settings.get('delegateHeavy', True)))}"
                return f"drawer:sa:{osig}:{ssig}:{int(self._sa_adding)}:{int(toast_active)}:{self._toast_text}"
            if self.active_drawer == "settings":
                upd_sig = f"{int(self._update_checking)}:{int(self._update_applying)}:{self._update_info.get('latestVersion')}:{int(bool(self._update_info.get('hasUpdate')))}:{self._update_info.get('error')}"
                return f"drawer:settings:{upd_sig}:{int(toast_active)}:{self._toast_text}"
            return f"drawer:{self.active_drawer}:{int(toast_active)}:{self._toast_text}"
        if toast_active:
            return f"toast:{self._toast_tone}:{self._toast_text}"
        return "none"

    def _render_popup(self, *, force: bool = False) -> None:
        sig = self._popup_signature()
        if sig == "none":
            if self._last_popup_sig != "none":
                self._last_popup_sig = "none"
                self.popup.withdraw()
            return
        if not force and sig == self._last_popup_sig:
            self._reposition_popup()
            return
        # 编辑设置/记忆搜索/选择器/添加工作区输入框期间，非强制重绘不销毁焦点
        if not force and not self.approvals and (
            self.active_drawer in ("settings", "memory")
            or (self.active_drawer == "workspace" and self._ws_adding)
            or (self.active_drawer == "subagent" and self._sa_adding)
            or (self.active_drawer == "context" and self._ctx_picker_mode is not None)
        ):
            return
        self._last_popup_sig = sig

        for ch in self.popup.winfo_children():
            ch.destroy()

        p = self.palette
        self.popup.configure(bg=p["border"])
        outer = tk.Frame(self.popup, bg=p["surface"], padx=12, pady=10)
        outer.pack(fill="both", expand=True, padx=1, pady=1)

        if time.time() < self._toast_until and self._toast_text:
            t_bg = p["ok_soft"] if self._toast_tone == "ok" else (p["danger_soft"] if self._toast_tone == "danger" else p["warn_soft"])
            t_fg = p["ok"] if self._toast_tone == "ok" else (p["danger"] if self._toast_tone == "danger" else p["warn"])
            tk.Label(
                outer,
                text=self._toast_text,
                bg=t_bg,
                fg=t_fg,
                padx=8,
                pady=4,
                anchor="w",
                justify="left",
                wraplength=self.POPUP_WIDTH - 44,
                font=("Microsoft YaHei UI", 9, "bold"),
            ).pack(fill="x", pady=(0, 8 if (self.approvals or self.active_drawer) else 0))

        if self.approvals:
            self._render_approval_card(outer, self.approvals[0])
        elif self.active_drawer == "context":
            self._render_context_drawer(outer)
        elif self.active_drawer == "records":
            self._render_records_drawer(outer)
        elif self.active_drawer == "permissions":
            self._render_permissions_drawer(outer)
        elif self.active_drawer == "memory":
            self._render_memory_drawer(outer)
        elif self.active_drawer == "workspace":
            self._render_workspace_drawer(outer)
        elif self.active_drawer == "subagent":
            self._render_subagent_drawer(outer)
        elif self.active_drawer == "settings":
            self._render_settings_drawer(outer)

        self.popup.update_idletasks()
        self._reposition_popup()
        self.popup.deiconify()
        self._apply_native_styles()

    def _render_approval_card(self, parent: tk.Frame, apr: dict[str, Any]) -> None:
        p = self.palette
        risk_label, risk_tone = format_approval_risk(apr)
        badge_bg = p["danger_soft"] if risk_tone == "danger" else p["warn_soft"]
        badge_fg = p["danger"] if risk_tone == "danger" else p["warn"]

        head = tk.Frame(parent, bg=p["surface"])
        head.pack(fill="x")
        tk.Label(
            head,
            text=f"⚠ {risk_label} · {apr.get('action', '')}",
            bg=badge_bg,
            fg=badge_fg,
            padx=7,
            pady=2,
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        if len(self.approvals) > 1:
            tk.Label(
                head,
                text=f"共 {len(self.approvals)} 项待确认",
                bg=p["surface"],
                fg=p["muted"],
                font=("Microsoft YaHei UI", 9),
            ).pack(side="right")

        summary = str(apr.get("summary") or "请求执行本机操作")
        tk.Label(
            parent,
            text=summary,
            bg=p["surface"],
            fg=p["ink"],
            justify="left",
            anchor="w",
            wraplength=self.POPUP_WIDTH - 40,
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(fill="x", pady=(8, 4))

        targets = apr.get("targets") or []
        if targets:
            box = tk.Label(
                parent,
                text="\n".join(str(t) for t in targets[:4]),
                bg=p["surface_alt"],
                fg=p["muted"],
                justify="left",
                anchor="w",
                padx=8,
                pady=6,
                wraplength=self.POPUP_WIDTH - 56,
                font=("Consolas", 9),
            )
            box.pack(fill="x", pady=(0, 8))

        aid = str(apr.get("id") or "")
        actions = tk.Frame(parent, bg=p["surface"])
        actions.pack(fill="x")

        allow_opts = apr.get("allowOptions") or [{"decision": "allow_once", "label": "允许一次"}]
        for idx, opt in enumerate(allow_opts[:2]):
            dec = str(opt.get("decision") or "allow_once")
            lbl = str(opt.get("label") or ("允许一次" if idx == 0 else "允许全部"))
            tone = "primary" if idx == 0 else "ok"
            self._make_btn(
                actions,
                lbl,
                lambda a_id=aid, d=dec: self._submit_decision(a_id, d),
                tone=tone,
                padx=12,
                pady=5,
                bold=True,
            ).pack(side="left", padx=(0, 6))

        self._make_btn(
            actions,
            "拒绝",
            lambda a_id=aid: self._submit_decision(a_id, "deny"),
            tone="danger",
            padx=12,
            pady=5,
            bold=True,
        ).pack(side="right")

    def _submit_decision(self, approval_id: str, decision: str) -> None:
        def _worker() -> None:
            try:
                self.client.decide_approval(approval_id, decision)
                msg = "已拒绝该操作" if decision == "deny" else "已批准并放行"
                self._schedule(lambda: (self.show_toast(msg, "ok"), self._trigger_poll_now()))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"审批提交失败：{m}", "danger", 3.5))

        threading.Thread(target=_worker, daemon=True).start()

    def _render_drawer_header(self, parent: tk.Frame, title: str, right_text: str = "") -> None:
        p = self.palette
        head = tk.Frame(parent, bg=p["surface"])
        head.pack(fill="x", pady=(0, 8))
        tk.Label(
            head,
            text=title,
            bg=p["surface"],
            fg=p["ink"],
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")
        self._make_btn(head, "✕", lambda: self.toggle_drawer(self.active_drawer or ""), padx=6, pady=1).pack(side="right")
        if right_text:
            tk.Label(
                head,
                text=right_text,
                bg=p["surface"],
                fg=p["muted"],
                font=("Microsoft YaHei UI", 9),
            ).pack(side="right", padx=(0, 8))

    def _reset_context_meter(self) -> None:
        cm = compute_desktop_context_metrics(
            self.activities,
            limit_tokens=int(self.cfg.get("contextLimitTokens", 256000)),
            baseline_seq=self._ctx_baseline_seq,
        )
        self._ctx_baseline_seq = max(self._ctx_baseline_seq, int(cm["maxSeq"] or 0), 1)
        self._update_bar_visuals()
        self._render_popup(force=True)
        self.show_toast("已归零本轮上下文估算计数", "ok")

    def _set_context_limit(self, limit_val: int) -> None:
        self.cfg["contextLimitTokens"] = int(limit_val)
        save_config(self.cfg, self.config_dir)
        self._update_bar_visuals()
        self._render_popup(force=True)

    def _render_context_drawer(self, parent: tk.Frame) -> None:
        p = self.palette
        lim = int(self.cfg.get("contextLimitTokens", 256000))
        cm = compute_desktop_context_metrics(self.activities, limit_tokens=lim, baseline_seq=self._ctx_baseline_seq)
        mi = (self.dashboard or {}).get("memoryInfo") or {}
        auto_mem_on = bool(mi.get("enabled", True))
        mem_dir_str, _ = self._get_memory_dirs()
        mem_cnt = int(mi.get("memoryCount") or 0)
        pin_cnt = int(mi.get("pinnedCount") or 0)
        ckpt_cnt = int(mi.get("checkpointCount") or 0)
        tracked_cnt = int(mi.get("trackedFilesCount") or 0)

        # 顶栏：标题 + 归零 / 返回 + 关闭
        head = tk.Frame(parent, bg=p["surface"])
        head.pack(fill="x", pady=(0, 8))
        mode_titles = {
            "resume": "🚀 选择接取的检查点 / 记忆库",
            "save": "📌 选择存入的目标项目 / 记忆",
            "recall": "🔍 选择拉取的项目记忆库 / 记忆",
        }
        tk.Label(
            head,
            text=mode_titles.get(self._ctx_picker_mode or "", "⚡ 上下文窗口与压缩"),
            bg=p["surface"],
            fg=p["ink"],
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")
        self._make_btn(head, "✕", lambda: self.toggle_drawer("context"), padx=6, pady=1).pack(side="right")
        if self._ctx_picker_mode is not None:
            self._make_btn(head, "← 返回概览", lambda: self._set_ctx_picker(None), padx=7, pady=2, font_size=8).pack(side="right", padx=(0, 4))
            self._render_context_picker(parent, cm)
            return
        self._make_btn(head, "↺ 新对话归零", self._reset_context_meter, padx=7, pady=2, font_size=8).pack(side="right", padx=(0, 4))

        # 1. 水位概览卡片
        lvl_fg = p["danger"] if cm["level"] == "danger" else (p["warn"] if cm["level"] == "warn" else p["ok"])
        lvl_txt = "建议压缩" if cm["level"] == "danger" else ("已过半" if cm["level"] == "warn" else "充裕")
        card = tk.Frame(parent, bg=p["surface_alt"], padx=10, pady=8)
        card.pack(fill="x", pady=(0, 8))

        c_head = tk.Frame(card, bg=p["surface_alt"])
        c_head.pack(fill="x")
        tk.Label(
            c_head,
            text=f"~{format_tokens_short(cm['totalTokens'])} / {format_tokens_short(cm['limitTokens'])}",
            bg=p["surface_alt"],
            fg=p["ink"],
            font=("Microsoft YaHei UI", 11, "bold"),
        ).pack(side="left")
        tk.Label(
            c_head,
            text=f"{lvl_txt} · {cm['pct']:.1f}%",
            bg=p["surface_alt"],
            fg=lvl_fg,
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="right")

        # 进度条
        bar_w = 430
        bar_c = tk.Canvas(card, width=bar_w, height=7, bg=p["border"], highlightthickness=0)
        fill_w = max(8, int(bar_w * min(100.0, cm["pct"]) / 100.0))
        bar_c.create_rectangle(0, 0, fill_w, 7, fill=lvl_fg, outline="")
        bar_c.pack(fill="x", pady=(6, 7))

        # 3 列统计胶囊
        stats = tk.Frame(card, bg=p["surface_alt"])
        stats.pack(fill="x", pady=(0, 7))
        for idx, (k, v) in enumerate(
            (
                ("本轮工具调用", f"{cm['toolCalls']} 次"),
                ("工具吞吐估算", format_tokens_short(cm["toolTokens"])),
                ("基础底噪 + 合计", format_tokens_short(cm["totalTokens"])),
            )
        ):
            box = tk.Frame(stats, bg=p["surface"], padx=8, pady=4)
            box.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 5, 0))
            tk.Label(box, text=k, bg=p["surface"], fg=p["muted"], anchor="w", font=("Microsoft YaHei UI", 8)).pack(fill="x")
            tk.Label(box, text=v, bg=p["surface"], fg=p["ink"], anchor="w", font=("Microsoft YaHei UI", 9, "bold")).pack(fill="x")
            stats.columnconfigure(idx, weight=1)

        # 警戒线 3 档切换
        lim_row = tk.Frame(card, bg=p["surface_alt"])
        lim_row.pack(fill="x")
        tk.Label(lim_row, text="警戒线：", bg=p["surface_alt"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="left")
        for val, lbl in ((1000000, "1M 满血"), (256000, "256K 均衡"), (128000, "128K 极速")):
            active = lim == val
            self._make_btn(
                lim_row,
                lbl,
                lambda v=val: self._set_context_limit(v),
                tone="primary" if active else "ghost",
                padx=8,
                pady=2,
                font_size=8,
                bold=active,
            ).pack(side="right", padx=(4, 0))

        # 2. 自动防失忆与记忆位置卡片
        mem_card = tk.Frame(parent, bg=p["surface_alt"], padx=10, pady=8)
        mem_card.pack(fill="x", pady=(0, 8))
        mh = tk.Frame(mem_card, bg=p["surface_alt"])
        mh.pack(fill="x")
        tk.Label(mh, text="📁 自动防失忆与记忆位置", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
        self._make_btn(
            mh,
            "已开启" if auto_mem_on else "已关闭",
            lambda nxt=(not auto_mem_on): self._toggle_auto_memory(nxt),
            tone="ok" if auto_mem_on else "ghost",
            padx=8,
            pady=1,
            font_size=8,
            bold=True,
        ).pack(side="right")

        tk.Label(
            mem_card,
            text=f"记忆 {mem_cnt} 条（置顶 {pin_cnt}）· 快照 {ckpt_cnt} 份 · 追踪 {tracked_cnt} 文件",
            bg=p["surface_alt"],
            fg=p["muted"],
            anchor="w",
            font=("Microsoft YaHei UI", 8),
        ).pack(fill="x", pady=(4, 4))
        tk.Label(
            mem_card,
            text=mem_dir_str,
            bg=p["surface"],
            fg=p["muted"],
            anchor="w",
            padx=7,
            pady=4,
            font=("Consolas", 8),
        ).pack(fill="x", pady=(0, 6))

        dir_row = tk.Frame(mem_card, bg=p["surface_alt"])
        dir_row.pack(fill="x")
        self._make_btn(dir_row, "📂 记忆文件夹", lambda: self._open_memory_dir("memory"), padx=8, pady=3, font_size=8).pack(side="left", padx=(0, 5))
        self._make_btn(dir_row, "📦 检查点目录", lambda: self._open_memory_dir("checkpoints"), padx=8, pady=3, font_size=8).pack(side="left", padx=(0, 5))
        self._make_btn(dir_row, "更改位置", self._pick_and_set_memory_dir, padx=8, pady=3, font_size=8).pack(side="left")

        # 3. 核心动作区：主按钮 + 2x2 快捷卡片
        name = str(self.cfg.get("connectorName", "Gemini Bridge"))
        latest_ckpt = str(mi.get("latestCheckpointId") or "")

        main_row = tk.Frame(parent, bg=p["surface"])
        main_row.pack(fill="x", pady=(0, 7))
        self._make_btn(
            main_row,
            "📦 一键压缩并保存检查点 (/compact)",
            self._on_paste_compact,
            tone="primary",
            padx=10,
            pady=6,
            font_size=9,
            bold=True,
        ).pack(side="left", fill="x", expand=True, padx=(0, 6))
        self._make_btn(main_row, "⚡ 唤醒 @", self._on_paste_mention, padx=10, pady=6, font_size=9).pack(side="right")

        grid = tk.Frame(parent, bg=p["surface"])
        grid.pack(fill="x")

        cards = [
            ("🚀 选择续接记忆库 / 快照", "挑选指定检查点或项目记忆接入新对话", lambda: self._set_ctx_picker("resume")),
            ("🧠 打开可视化记忆库", "完整浏览 / 多选 / 新建 / 编辑删除", lambda: self.toggle_drawer("memory", force_open=True)),
            ("📌 存入指定项目记忆库", "选定目标项目或追加到某条已有记忆", lambda: self._set_ctx_picker("save")),
            ("🔍 选择拉取项目记忆", "按项目或单条记忆精准注入 / 拉取", lambda: self._set_ctx_picker("recall")),
        ]
        for idx, (title_t, desc_t, fn) in enumerate(cards):
            cell = tk.Frame(grid, bg=p["surface_alt"], padx=9, pady=6, cursor="hand2")
            cell.grid(row=idx // 2, column=idx % 2, sticky="ew", padx=(0 if idx % 2 == 0 else 6, 0), pady=(0, 6))
            lt = tk.Label(cell, text=title_t, bg=p["surface_alt"], fg=p["ink"], anchor="w", font=("Microsoft YaHei UI", 9, "bold"), cursor="hand2")
            lt.pack(fill="x")
            ld = tk.Label(cell, text=desc_t, bg=p["surface_alt"], fg=p["muted"], anchor="w", font=("Microsoft YaHei UI", 8), cursor="hand2")
            ld.pack(fill="x")
            for w_item in (cell, lt, ld):
                w_item.bind("<Button-1>", lambda _e, cb=fn: cb())
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

    def _set_ctx_picker(self, mode: str | None) -> None:
        self._ctx_picker_mode = mode
        if mode == "save" and not self._ctx_save_project:
            mdir, _ = self._get_memory_dirs()
            projs = list_memory_projects(mdir)
            self._ctx_save_project = projs[0][0] if projs else (self.selected_project_id or "global")
            self._ctx_save_target_id = ""
        self._apply_native_styles()
        self._render_popup(force=True)

    def _make_scrollable_picker_box(self, parent: tk.Frame, *, height: int = 230) -> tk.Frame:
        p = self.palette
        wrap = tk.Frame(parent, bg=p["bg"], highlightthickness=1, highlightbackground=p["border"])
        wrap.pack(fill="both", expand=True, pady=(4, 6))
        canvas = tk.Canvas(wrap, bg=p["bg"], width=470, height=height, highlightthickness=0)
        vscroll = tk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=p["bg"], padx=6, pady=6)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=vscroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        vscroll.pack(side="right", fill="y")
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))
        canvas.bind("<Enter>", lambda _e: self.popup.bind_all("<MouseWheel>", lambda ev: canvas.yview_scroll(int(-1 * (ev.delta / 120)), "units")))
        canvas.bind("<Leave>", lambda _e: self.popup.unbind_all("<MouseWheel>"))
        return inner

    def _render_context_picker(self, parent: tk.Frame, cm: dict[str, Any]) -> None:
        p = self.palette
        mdir, cdir = self._get_memory_dirs()
        conn_name = str(self.cfg.get("connectorName", "Gemini Bridge"))
        mode = self._ctx_picker_mode
        projs = list_memory_projects(mdir)
        all_mems = list_memories(mdir, limit=200)

        if mode == "resume":
            tabs = tk.Frame(parent, bg=p["surface"])
            tabs.pack(fill="x", pady=(0, 6))
            ckpts = list_checkpoints(cdir)
            for sid, slbl in (("checkpoints", f"📦 检查点快照 ({len(ckpts)})"), ("projects", f"📂 项目记忆库 ({len(projs)})")):
                active = self._ctx_resume_sub == sid
                self._make_btn(
                    tabs,
                    slbl,
                    lambda s=sid: (setattr(self, "_ctx_resume_sub", s), self._render_popup(force=True)),
                    tone="primary" if active else "ghost",
                    padx=9,
                    pady=3,
                    font_size=8,
                    bold=active,
                ).pack(side="left", padx=(0, 5))

            inner = self._make_scrollable_picker_box(parent, height=250)
            if self._ctx_resume_sub == "projects":
                if not projs:
                    tk.Label(inner, text="暂无项目记忆库", bg=p["bg"], fg=p["muted"], pady=20, font=("Microsoft YaHei UI", 9)).pack()
                    return
                for pname, cnt in projs[:20]:
                    row = tk.Frame(inner, bg=p["surface"], padx=8, pady=6, highlightthickness=1, highlightbackground=p["border"])
                    row.pack(fill="x", pady=(0, 5))
                    tk.Label(row, text=f"📂 {pname}（{cnt} 条）", bg=p["surface"], fg=p["ink"], font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")

                    def _do_proj(pn=pname, new_chat=True):
                        in_p = [m for m in all_mems if m.project_display == pn]
                        pins = [m for m in in_p if m.kind == "pin"]
                        extras = [m for m in in_p if m.kind != "pin"][:3]
                        chosen = (pins[:8] + extras)[:10] if pins else in_p[:8]
                        if new_chat:
                            self._ctx_baseline_seq = max(self._ctx_baseline_seq, int(cm["maxSeq"] or 0), 1)
                        self._ctx_picker_mode = None
                        self._paste_text_action(build_memories_injection_prompt(conn_name, chosen), f"接取·{pn[:12]}", new_chat=new_chat)

                    self._make_btn(row, "🚀 新对话接取", lambda fn=_do_proj: fn(new_chat=True), tone="primary", padx=8, pady=2, font_size=8, bold=True).pack(side="right")
                    self._make_btn(row, "⚡ 当前接取", lambda fn=_do_proj: fn(new_chat=False), tone="ok", padx=8, pady=2, font_size=8, bold=True).pack(side="right", padx=(0, 4))
            else:
                if not ckpts:
                    tk.Label(inner, text="暂无检查点快照（可先点 /compact 生成）", bg=p["bg"], fg=p["muted"], pady=20, font=("Microsoft YaHei UI", 9)).pack()
                    return
                for ck in ckpts[:25]:
                    card = tk.Frame(inner, bg=p["surface"], padx=8, pady=6, highlightthickness=1, highlightbackground=p["border"])
                    card.pack(fill="x", pady=(0, 5))
                    top = tk.Frame(card, bg=p["surface"])
                    top.pack(fill="x")
                    tk.Label(top, text=f"{'🤖 自动' if ck.auto else '📦 手动'} · {ck.created_at[:16]}", bg=p["surface"], fg=p["accent"], font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")

                    def _do_ck(c=ck, new_chat=True):
                        if new_chat:
                            self._ctx_baseline_seq = max(self._ctx_baseline_seq, int(cm["maxSeq"] or 0), 1)
                        self._ctx_picker_mode = None
                        self._paste_text_action(build_checkpoint_injection_prompt(conn_name, c), f"快照·{c.display_title[:12]}", new_chat=new_chat)

                    self._make_btn(top, "🚀 新对话接取", lambda fn=_do_ck: fn(new_chat=True), tone="primary", padx=7, pady=1, font_size=8, bold=True).pack(side="right")
                    self._make_btn(top, "⚡ 当前接取", lambda fn=_do_ck: fn(new_chat=False), tone="ok", padx=7, pady=1, font_size=8, bold=True).pack(side="right", padx=(0, 4))
                    tk.Label(card, text=ck.display_title, bg=p["surface"], fg=p["ink"], anchor="w", wraplength=425, font=("Microsoft YaHei UI", 9, "bold")).pack(fill="x", pady=(3, 0))
            return

        if mode == "save":
            # 1. 目标项目记忆库快捷选择 + 输入框
            proj_bar = tk.Frame(parent, bg=p["surface"])
            proj_bar.pack(fill="x", pady=(0, 5))
            names = [pn for pn, _ in projs[:6]]
            if "global" not in names:
                names.append("global")
            for pn in names:
                active = self._ctx_save_project == pn
                self._make_btn(
                    proj_bar,
                    pn[:14],
                    lambda x=pn: (setattr(self, "_ctx_save_project", x), setattr(self, "_ctx_save_target_id", ""), self._render_popup(force=True)),
                    tone="primary" if active else "ghost",
                    padx=7,
                    pady=2,
                    font_size=8,
                    bold=active,
                ).pack(side="left", padx=(0, 4))

            proj_var = tk.StringVar(value=self._ctx_save_project or "global")
            ent_row = tk.Frame(parent, bg=p["surface"])
            ent_row.pack(fill="x", pady=(0, 5))
            tk.Label(ent_row, text="目标库：", bg=p["surface"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="left")
            ent = tk.Entry(
                ent_row,
                textvariable=proj_var,
                bg=p["input_bg"],
                fg=p["ink"],
                insertbackground=p["ink"],
                relief="flat",
                highlightthickness=1,
                highlightbackground=p["border"],
                font=("Microsoft YaHei UI", 9),
            )
            ent.pack(side="left", fill="x", expand=True, ipady=3)
            proj_var.trace_add("write", lambda *_a: setattr(self, "_ctx_save_project", proj_var.get()))

            # 2. 类型选择
            kind_row = tk.Frame(parent, bg=p["surface"])
            kind_row.pack(fill="x", pady=(0, 4))
            for kv, kl in (("auto", "✨ 智能分类"), ("pin", "📌 置顶"), ("pitfall", "⚠ 避坑"), ("asset", "🎨 资产"), ("fact", "📝 事实")):
                active = self._ctx_save_kind == kv
                self._make_btn(
                    kind_row,
                    kl,
                    lambda x=kv: (setattr(self, "_ctx_save_kind", x), self._render_popup(force=True)),
                    tone="primary" if active else "ghost",
                    padx=7,
                    pady=2,
                    font_size=8,
                    bold=active,
                ).pack(side="left", padx=(0, 4))

            # 3. 选择新建或追加到已有记忆
            target_proj = (self._ctx_save_project or "global").strip() or "global"
            proj_mems = [m for m in all_mems if m.project_display == target_proj]
            inner = self._make_scrollable_picker_box(parent, height=170)

            new_bg = p["accent_soft"] if not self._ctx_save_target_id else p["surface"]
            new_card = tk.Frame(inner, bg=new_bg, padx=8, pady=6, cursor="hand2", highlightthickness=1, highlightbackground=p["border"])
            new_card.pack(fill="x", pady=(0, 5))
            nl = tk.Label(new_card, text=f"➕ 在「{target_proj}」库中新建一条记忆", bg=new_bg, fg=p["ink"], anchor="w", font=("Microsoft YaHei UI", 9, "bold"), cursor="hand2")
            nl.pack(fill="x")
            for ww in (new_card, nl):
                ww.bind("<Button-1>", lambda _e: (setattr(self, "_ctx_save_target_id", ""), self._render_popup(force=True)))

            for rec in proj_mems[:15]:
                picked = self._ctx_save_target_id == rec.id
                bg = p["accent_soft"] if picked else p["surface"]
                rc = tk.Frame(inner, bg=bg, padx=8, pady=5, cursor="hand2", highlightthickness=1, highlightbackground=p["border"])
                rc.pack(fill="x", pady=(0, 4))
                rl = tk.Label(rc, text=f"✏ 更新：{rec.kind_label} {rec.title}", bg=bg, fg=p["ink"], anchor="w", wraplength=425, font=("Microsoft YaHei UI", 8, "bold" if picked else "normal"), cursor="hand2")
                rl.pack(fill="x")
                for ww in (rc, rl):
                    ww.bind("<Button-1>", lambda _e, mid=rec.id: (setattr(self, "_ctx_save_target_id", mid), self._render_popup(force=True)))

            target_rec = next((m for m in all_mems if m.id == self._ctx_save_target_id), None)

            def _submit_save_prompt() -> None:
                ps = (self._ctx_save_project or "global").strip() or "global"
                kind_hint = (
                    "按内容自动选择合适的 kind（置顶规则 pin / 参考图与路径 asset / 踩坑 pitfall / 阶段事实 fact）"
                    if self._ctx_save_kind == "auto"
                    else f'kind="{self._ctx_save_kind}"'
                )
                prefix = mention_prefix(conn_name)
                if target_rec is not None:
                    prompt = (
                        f'{prefix}请提炼当前对话的新结论并融合原记忆，调用 machine_memory_save(memory_id="{target_rec.id}", '
                        f'project_scope="{ps}", {kind_hint}) 更新已有记忆「{target_rec.title}」（保留原有有效信息，补充最新规则/路径/避坑）。'
                    )
                else:
                    prompt = (
                        f'{prefix}请提炼当前对话的核心结论、关键文件路径（填入 refs）或避坑经验，调用 '
                        f'machine_memory_save(project_scope="{ps}", {kind_hint}) 永久存入「{ps}」项目记忆库。'
                    )
                self._ctx_picker_mode = None
                self._paste_text_action(prompt, f"存入·{ps[:12]}")

            btn_txt = f"⚡ 填入指令：更新「{target_rec.title[:16]}」" if target_rec else f"⚡ 填入指令：存入「{target_proj}」记忆库"
            self._make_btn(parent, btn_txt, _submit_save_prompt, tone="primary", padx=10, pady=6, font_size=9, bold=True).pack(fill="x")
            return

        if mode == "recall":
            proj_bar = tk.Frame(parent, bg=p["surface"])
            proj_bar.pack(fill="x", pady=(0, 5))
            all_active = self._ctx_recall_project == "all"
            self._make_btn(
                proj_bar,
                f"全部 ({len(all_mems)})",
                lambda: (setattr(self, "_ctx_recall_project", "all"), self._render_popup(force=True)),
                tone="primary" if all_active else "ghost",
                padx=7,
                pady=2,
                font_size=8,
                bold=all_active,
            ).pack(side="left", padx=(0, 4))
            for pn, cnt in projs[:5]:
                active = self._ctx_recall_project == pn
                self._make_btn(
                    proj_bar,
                    f"{pn[:12]}({cnt})",
                    lambda x=pn: (setattr(self, "_ctx_recall_project", x), self._render_popup(force=True)),
                    tone="primary" if active else "ghost",
                    padx=7,
                    pady=2,
                    font_size=8,
                    bold=active,
                ).pack(side="left", padx=(0, 4))

            if self._ctx_recall_project != "all":
                chosen_p = self._ctx_recall_project
                prow = tk.Frame(parent, bg=p["surface"])
                prow.pack(fill="x", pady=(0, 5))

                def _inject_pack_cur() -> None:
                    in_p = [m for m in all_mems if m.project_display == chosen_p]
                    pins = [m for m in in_p if m.kind == "pin"]
                    chosen = pins[:10] if pins else in_p[:8]
                    self._ctx_picker_mode = None
                    self._paste_text_action(build_memories_injection_prompt(conn_name, chosen), f"注入·{chosen_p[:12]}")

                def _recall_tool_proj() -> None:
                    prefix = mention_prefix(conn_name)
                    prompt = (
                        f'{prefix}请调用 machine_memory_recall(project_scope="{chosen_p}", include_pins=True) '
                        f'检索「{chosen_p}」记忆库的全部置顶规则、参考图与避坑记忆；如有返回参考图路径请顺手用 machine_read_image 复看确认。'
                    )
                    self._ctx_picker_mode = None
                    self._paste_text_action(prompt, f"拉取·{chosen_p[:12]}")

                self._make_btn(prow, f"⚡ 直接注入「{chosen_p[:10]}」置顶包", _inject_pack_cur, tone="ok", padx=8, pady=3, font_size=8, bold=True).pack(side="left", fill="x", expand=True, padx=(0, 5))
                self._make_btn(prow, f"🔍 让 AI 拉取整库", _recall_tool_proj, tone="primary", padx=8, pady=3, font_size=8, bold=True).pack(side="right")

            filtered = [m for m in all_mems if self._ctx_recall_project == "all" or m.project_display == self._ctx_recall_project]
            inner = self._make_scrollable_picker_box(parent, height=220)
            if not filtered:
                tk.Label(inner, text="暂无记忆条目", bg=p["bg"], fg=p["muted"], pady=20, font=("Microsoft YaHei UI", 9)).pack()
                return
            for rec in filtered[:25]:
                card = tk.Frame(inner, bg=p["surface"], padx=8, pady=5, highlightthickness=1, highlightbackground=p["border"])
                card.pack(fill="x", pady=(0, 5))
                top = tk.Frame(card, bg=p["surface"])
                top.pack(fill="x")
                tk.Label(top, text=f"{rec.kind_label} · {rec.project_display[:14]}", bg=p["surface"], fg=p.get(rec.kind_tone, p["muted"]), font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")

                def _ai_read_one(r=rec) -> None:
                    prefix = mention_prefix(conn_name)
                    prompt = f'{prefix}请调用 machine_memory_recall(project_scope="{r.project_display}", query="{r.title}") 读取记忆「{r.title}」；若包含关联参考图请顺手用 machine_read_image 复看。'
                    self._ctx_picker_mode = None
                    self._paste_text_action(prompt, f"拉取·{r.title[:12]}")

                self._make_btn(top, "🔍 AI读", _ai_read_one, padx=6, pady=1, font_size=8).pack(side="right")
                self._make_btn(
                    top,
                    "🚀 新对话",
                    lambda r=rec: (setattr(self, "_ctx_picker_mode", None), self._paste_text_action(build_memories_injection_prompt(conn_name, [r]), f"注入·{r.title[:12]}", new_chat=True)),
                    tone="primary",
                    padx=6,
                    pady=1,
                    font_size=8,
                    bold=True,
                ).pack(side="right", padx=(0, 3))
                self._make_btn(
                    top,
                    "⚡ 注入",
                    lambda r=rec: (setattr(self, "_ctx_picker_mode", None), self._paste_text_action(build_memories_injection_prompt(conn_name, [r]), f"注入·{r.title[:12]}", new_chat=False)),
                    tone="ok",
                    padx=6,
                    pady=1,
                    font_size=8,
                    bold=True,
                ).pack(side="right", padx=(0, 3))
                tk.Label(card, text=rec.title, bg=p["surface"], fg=p["ink"], anchor="w", wraplength=425, font=("Microsoft YaHei UI", 9, "bold")).pack(fill="x", pady=(2, 0))

    def _render_records_drawer(self, parent: tk.Frame) -> None:
        p = self.palette
        tok_est = summarize_tokens(self.activities)
        self._render_drawer_header(parent, "最近本机工具记录", f"近期工具估算 {tok_est} tok")

        active_calls = (self.dashboard or {}).get("activeCalls") or []
        if active_calls:
            for call in active_calls[:2]:
                row = tk.Frame(parent, bg=p["accent_soft"], padx=8, pady=6)
                row.pack(fill="x", pady=(0, 6))
                cid = str(call.get("id") or "")
                tk.Label(
                    row,
                    text=f"● 执行中：{call.get('action', '')} — {str(call.get('summary') or '')[:38]}",
                    bg=p["accent_soft"],
                    fg=p["accent"],
                    anchor="w",
                    font=("Microsoft YaHei UI", 9, "bold"),
                ).pack(side="left", fill="x", expand=True)
                self._make_btn(row, "中止", lambda x=cid: self._stop_call(x), tone="danger", padx=8, pady=2).pack(side="right")

        if not self.activities:
            tk.Label(
                parent,
                text="暂无本机工具调用记录（在 Gemini 桌面端发一句 @Gemini Bridge 即可触发）",
                bg=p["surface_alt"],
                fg=p["muted"],
                padx=10,
                pady=12,
                wraplength=self.POPUP_WIDTH - 48,
                font=("Microsoft YaHei UI", 9),
            ).pack(fill="x", pady=(0, 8))
        else:
            for item in self.activities[:8]:
                row = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=5)
                row.pack(fill="x", pady=(0, 4))
                st = str(item.get("status") or "")
                st_color = p["ok"] if st == "succeeded" else (p["danger"] if st in ("failed", "denied") else p["muted"])
                top_r = tk.Frame(row, bg=p["surface_alt"])
                top_r.pack(fill="x")
                tk.Label(
                    top_r,
                    text=str(item.get("action") or "tool"),
                    bg=p["surface_alt"],
                    fg=p["ink"],
                    font=("Consolas", 9, "bold"),
                ).pack(side="left")
                tk.Label(
                    top_r,
                    text=st or "done",
                    bg=p["surface_alt"],
                    fg=st_color,
                    font=("Microsoft YaHei UI", 8),
                ).pack(side="right")
                summary = str(item.get("summary") or "").replace("\n", " ")
                if summary:
                    tk.Label(
                        row,
                        text=summary[:92] + ("…" if len(summary) > 92 else ""),
                        bg=p["surface_alt"],
                        fg=p["muted"],
                        anchor="w",
                        justify="left",
                        wraplength=self.POPUP_WIDTH - 58,
                        font=("Microsoft YaHei UI", 8),
                    ).pack(fill="x")

        foot = tk.Frame(parent, bg=p["surface"])
        foot.pack(fill="x", pady=(6, 0))
        self._make_btn(foot, "刷新记录", self._trigger_poll_now, padx=10, pady=4).pack(side="left", padx=(0, 6))
        self._make_btn(foot, "重连 Tailscale 隧道", self._refresh_tunnel, padx=10, pady=4).pack(side="left")

    def _stop_call(self, call_id: str) -> None:
        def _worker() -> None:
            try:
                self.client.stop_call(call_id)
                self._schedule(lambda: (self.show_toast("已发送中止请求", "warn"), self._trigger_poll_now()))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"中止失败：{m}", "danger", 3.5))

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_tunnel(self) -> None:
        def _worker() -> None:
            try:
                self.client.refresh_tunnel()
                self._schedule(lambda: self.show_toast("Tailscale 隧道已重新连接", "ok"))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"隧道重连失败：{m}", "danger", 3.5))

        threading.Thread(target=_worker, daemon=True).start()

    def _render_permissions_drawer(self, parent: tk.Frame) -> None:
        p = self.palette
        self._render_drawer_header(parent, "本机权限策略", f"项目：{self.selected_project_id or '未配置'}")

        # 顶部：完全自动审批模式总开关（纯本机放行，对谷歌账号零风控）
        auto_on = bool(self.cfg.get("autoApproveAll", False))
        auto_bg = p["ok_soft"] if auto_on else p["surface_alt"]
        auto_card = tk.Frame(parent, bg=auto_bg, padx=9, pady=7)
        auto_card.pack(fill="x", pady=(0, 8))
        auto_top = tk.Frame(auto_card, bg=auto_bg)
        auto_top.pack(fill="x")
        title_txt = f"⚡ 完全自动审批模式（已放行 {self._auto_approved_count} 次）" if auto_on else "⚡ 完全自动审批模式"
        tk.Label(
            auto_top,
            text=title_txt,
            bg=auto_bg,
            fg=p["ok"] if auto_on else p["ink"],
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        self._make_btn(
            auto_top,
            "关闭" if auto_on else "一键开启",
            lambda nxt=(not auto_on): self._set_auto_approve_mode(nxt),
            tone="danger" if auto_on else "primary",
            padx=9,
            pady=2,
            font_size=8,
            bold=True,
        ).pack(side="right")
        if not auto_on:
            self._make_btn(
                auto_top,
                "恢复询问",
                self._reset_policies_to_ask,
                padx=7,
                pady=2,
                font_size=8,
            ).pack(side="right", padx=(0, 5))
        tk.Label(
            auto_card,
            text="开启后自动将本机策略全设为允许，并在 0.4s 内静默放行所有新到达的本机 MCP 审批（不弹窗不打断；纯本机操作，对谷歌风控零影响）。",
            bg=auto_bg,
            fg=p["muted"],
            anchor="w",
            justify="left",
            wraplength=self.POPUP_WIDTH - 52,
            font=("Microsoft YaHei UI", 8),
        ).pack(fill="x", pady=(4, 0))

        targets = resolve_project_policy_targets(self.dashboard, self.selected_project_id)
        if not targets:
            tk.Label(
                parent,
                text="未检测到已启动的 Gemini Bridge 服务或工作区项目，请先启动本机 Gemini Bridge。",
                bg=p["surface_alt"],
                fg=p["muted"],
                padx=10,
                pady=12,
                wraplength=self.POPUP_WIDTH - 48,
                font=("Microsoft YaHei UI", 9),
            ).pack(fill="x")
            return

        entry = targets[0]
        pid = str(entry.get("projectId") or "")
        policy_obj = dict(entry.get("policy") or {})
        plugins_map = dict(policy_obj.get("plugins") or {})
        loaded_plugins = set(_loaded_plugin_keys(self.dashboard))
        has_command = bool(((self.dashboard or {}).get("capabilities") or {}).get("command"))

        visible_labels = [
            (key, label)
            for key, label in POLICY_LABELS
            if (key != "command" or has_command or "command" in policy_obj)
            and (not key.startswith("plugin:") or key.split(":", 1)[1] in loaded_plugins or key.split(":", 1)[1] in plugins_map)
        ]

        for key, label in visible_labels:
            row = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=4)
            row.pack(fill="x", pady=(0, 3))
            tk.Label(
                row,
                text=label,
                bg=p["surface_alt"],
                fg=p["ink"],
                font=("Microsoft YaHei UI", 9),
            ).pack(side="left")

            cur_val = plugins_map.get(key.split(":", 1)[1], "deny") if key.startswith("plugin:") else policy_obj.get(key, "ask")
            btns = tk.Frame(row, bg=p["surface_alt"])
            btns.pack(side="right")
            for val, txt in DECISION_CHOICES:
                active = cur_val == val
                tone = ("ok" if val == "allow" else ("warn" if val == "ask" else "danger")) if active else "ghost"
                self._make_btn(
                    btns,
                    txt,
                    lambda k=key, v=val, pr=pid: self._update_policy_field(pr, k, v),
                    tone=tone,
                    padx=7,
                    pady=2,
                    font_size=8,
                    bold=active,
                ).pack(side="left", padx=(3, 0))

    def _set_auto_approve_mode(self, enabled: bool) -> None:
        self.cfg["autoApproveAll"] = bool(enabled)
        save_config(self.cfg, self.config_dir)
        self._update_bar_visuals()
        self._render_popup(force=True)
        if enabled:
            self._last_auto_policy_sync_at = time.time()
            self._apply_bulk_policy("allow", toast_ok="已开启完全自动审批：所有本机工作区与全机权限均已放行")
            self._trigger_poll_now()
        else:
            self.show_toast("已关闭完全自动审批模式", "ok")

    def _reset_policies_to_ask(self) -> None:
        self.cfg["autoApproveAll"] = False
        save_config(self.cfg, self.config_dir)
        self._apply_bulk_policy("ask", keep_read_allow=True, toast_ok="已恢复默认安全询问策略（只读保持允许）")

    def _apply_bulk_policy(self, decision: str, *, keep_read_allow: bool = False, toast_ok: str = "策略已更新") -> None:
        dash = self.dashboard
        targets = resolve_project_policy_targets(dash, None)
        loaded_plugins = _loaded_plugin_keys(dash)
        has_command = bool(((dash or {}).get("capabilities") or {}).get("command"))

        def _worker() -> None:
            try:
                for entry in targets:
                    pid = str(entry.get("projectId") or "")
                    if not pid:
                        continue
                    rev = int(entry.get("revision") or 0)
                    next_policy = dict(entry.get("policy") or {})
                    next_plugins = dict(next_policy.get("plugins") or {})
                    for key in ("read", "write", "delete", "push", "power"):
                        next_policy[key] = "allow" if (keep_read_allow and key == "read") else decision
                    if has_command or "command" in next_policy:
                        next_policy["command"] = decision
                        next_policy.setdefault("commandAllowPrefixes", [])
                    next_policy.setdefault("tasks", {})
                    for pk in set(loaded_plugins) | set(next_plugins):
                        if not loaded_plugins or pk in loaded_plugins:
                            next_plugins[pk] = decision
                    next_policy["plugins"] = next_plugins
                    self.client.save_policy(pid, next_policy, rev)
                self._schedule(lambda: (self.show_toast(toast_ok, "ok"), self._trigger_poll_now()))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"批量更新策略失败：{m}", "danger", 3.5))

        if targets:
            threading.Thread(target=_worker, daemon=True).start()
        else:
            self.show_toast(toast_ok, "ok")

    def _update_policy_field(self, project_id: str, key: str, value: str) -> None:
        dash = self.dashboard
        targets = resolve_project_policy_targets(dash, project_id)
        loaded_plugins = set(_loaded_plugin_keys(dash))
        has_command = bool(((dash or {}).get("capabilities") or {}).get("command"))

        def _worker() -> None:
            try:
                for entry in targets:
                    rev = int(entry.get("revision") or 0)
                    next_policy = dict(entry.get("policy") or {})
                    next_plugins = dict(next_policy.get("plugins") or {})
                    if loaded_plugins:
                        next_plugins = {k: v for k, v in next_plugins.items() if k in loaded_plugins}
                    if key.startswith("plugin:"):
                        pk = key.split(":", 1)[1]
                        next_plugins[pk] = value
                        next_policy["plugins"] = next_plugins
                    else:
                        next_policy[key] = value
                        next_policy["plugins"] = next_plugins
                    if has_command:
                        next_policy.setdefault("command", "ask")
                        next_policy.setdefault("commandAllowPrefixes", [])
                    next_policy.setdefault("tasks", {})
                    self.client.save_policy(project_id, next_policy, rev)
                self._schedule(lambda: (self.show_toast("权限已实时生效", "ok"), self._trigger_poll_now()))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"保存权限失败：{m}", "danger", 3.5))

        if targets:
            threading.Thread(target=_worker, daemon=True).start()

    def _get_memory_dirs(self) -> tuple[str, str]:
        mi = (self.dashboard or {}).get("memoryInfo") or {}
        mdir = str(mi.get("memoryDir") or "")
        cdir = str(mi.get("checkpointDir") or "")
        if not mdir:
            mdir = str(os.path.join(os.path.expanduser("~"), ".gemini", "bridge_memory"))
        if not cdir:
            cdir = str(os.path.join(os.path.expanduser("~"), ".gemini", "bridge_checkpoints"))
        return mdir, cdir

    def open_memory_studio(self) -> None:
        """打开独立大窗口「可视化记忆管理台」（支持多选打包注入、全文编辑、新建与删除）。"""
        if self.active_drawer == "memory":
            self.active_drawer = None
            self._last_popup_sig = "none"
            self.popup.withdraw()
            self._apply_native_styles()
            self._update_bar_visuals()

        if self._memory_studio is not None:
            try:
                if self._memory_studio.win.winfo_exists():
                    self._memory_studio.bring_to_front()
                    return
            except Exception:
                self._memory_studio = None

        def _copy_only(text: str, label: str) -> None:
            from .win32_dock import set_clipboard_text

            ok = set_clipboard_text(text)
            self.show_toast(f"{label}：已复制到剪贴板" if ok else "复制失败", "ok" if ok else "danger")

        def _on_studio_close() -> None:
            self._memory_studio = None

        self._memory_studio = MemoryStudioWindow(
            self.root,
            palette=self.palette,
            get_dirs=self._get_memory_dirs,
            get_connector_name=lambda: str(self.cfg.get("connectorName", "Gemini Bridge")),
            on_inject=lambda text, label, new_chat: self._paste_text_action(text, label, new_chat=new_chat),
            on_copy_only=_copy_only,
            on_open_dir=self._open_memory_dir,
            on_mutated=self._trigger_poll_now,
            on_close=_on_studio_close,
        )

    def _render_memory_drawer(self, parent: tk.Frame) -> None:
        p = self.palette
        mi = (self.dashboard or {}).get("memoryInfo") or {}
        enabled = bool(mi.get("enabled", True))
        mdir, cdir = self._get_memory_dirs()

        # 顶栏：标题 + 大窗口管理台 + 打开目录 + 关闭
        head = tk.Frame(parent, bg=p["surface"])
        head.pack(fill="x", pady=(0, 8))
        tk.Label(
            head,
            text="🧠 选择记忆一键注入",
            bg=p["surface"],
            fg=p["ink"],
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")
        self._make_btn(head, "✕", lambda: self.toggle_drawer("memory"), padx=6, pady=1).pack(side="right")
        self._make_btn(head, "📂 目录", lambda: self._open_memory_dir("memory"), padx=7, pady=2, font_size=8).pack(side="right", padx=(0, 4))
        self._make_btn(head, "🗖 管理台", self.open_memory_studio, tone="primary", padx=8, pady=2, font_size=8, bold=True).pack(side="right", padx=(0, 4))

        # 搜索框 + 3 个快速视图页签
        bar = tk.Frame(parent, bg=p["surface"])
        bar.pack(fill="x", pady=(0, 6))
        search_var = tk.StringVar(value=self._mem_drawer_search)
        ent = tk.Entry(
            bar,
            textvariable=search_var,
            bg=p["input_bg"],
            fg=p["ink"],
            insertbackground=p["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=p["border"],
            highlightcolor=p["accent"],
            font=("Microsoft YaHei UI", 9),
        )
        ent.pack(side="left", fill="x", expand=True, ipady=3, padx=(0, 6))

        def _on_search(*_args) -> None:
            self._mem_drawer_search = search_var.get()
            self._populate_memory_drawer_list(mdir, cdir)

        search_var.trace_add("write", _on_search)

        self._mem_drawer_tab_btns = {}
        for tid, lbl in (("memories", "📌 记忆"), ("checkpoints", "📦 快照"), ("projects", "📂 项目包")):
            b = self._make_btn(bar, lbl, lambda t=tid: self._switch_memory_drawer_tab(t, mdir, cdir), padx=7, pady=3, font_size=8)
            b.pack(side="left", padx=(0, 3))
            self._mem_drawer_tab_btns[tid] = b

        # 可视化可滚动卡片列表
        list_wrap = tk.Frame(parent, bg=p["bg"], highlightthickness=1, highlightbackground=p["border"])
        list_wrap.pack(fill="both", expand=True, pady=(0, 7))
        canvas = tk.Canvas(list_wrap, bg=p["bg"], width=480, height=250, highlightthickness=0)
        vscroll = tk.Scrollbar(list_wrap, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=p["bg"], padx=6, pady=6)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=vscroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        vscroll.pack(side="right", fill="y")

        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))

        def _on_wheel(ev) -> None:
            try:
                canvas.yview_scroll(int(-1 * (ev.delta / 120)), "units")
            except Exception:
                pass

        canvas.bind("<Enter>", lambda _e: self.popup.bind_all("<MouseWheel>", _on_wheel))
        canvas.bind("<Leave>", lambda _e: self.popup.unbind_all("<MouseWheel>"))

        self._mem_drawer_canvas = canvas
        self._mem_drawer_list_frame = inner
        self._populate_memory_drawer_list(mdir, cdir)

        # 底部精简工具条（防失忆开关 / 改目录 / /compact）
        foot = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=5)
        foot.pack(fill="x")
        tk.Label(
            foot,
            text=f"防失忆：{'开' if enabled else '关'}",
            bg=p["surface_alt"],
            fg=p["ok"] if enabled else p["muted"],
            font=("Microsoft YaHei UI", 8, "bold"),
        ).pack(side="left")
        self._make_btn(
            foot,
            "关闭" if enabled else "开启",
            lambda nxt=(not enabled): self._toggle_auto_memory(nxt),
            padx=6,
            pady=1,
            font_size=8,
        ).pack(side="left", padx=(4, 8))
        self._make_btn(foot, "更改位置", self._pick_and_set_memory_dir, padx=6, pady=1, font_size=8).pack(side="left")

        name = self.cfg.get("connectorName", "Gemini Bridge")
        self._make_btn(
            foot,
            "📦 /compact 存档",
            lambda: self._paste_text_action(build_compact_prompt(name), "/compact 存档"),
            padx=8,
            pady=2,
            font_size=8,
        ).pack(side="right")

    def _switch_memory_drawer_tab(self, tab_id: str, mdir: str, cdir: str) -> None:
        self._mem_drawer_tab = tab_id
        self._populate_memory_drawer_list(mdir, cdir)

    def _populate_memory_drawer_list(self, mdir: str, cdir: str) -> None:
        frame = self._mem_drawer_list_frame
        if frame is None:
            return
        try:
            if not frame.winfo_exists():
                return
        except Exception:
            return
        p = self.palette
        for tid, b in self._mem_drawer_tab_btns.items():
            active = tid == self._mem_drawer_tab
            bg = p["accent_soft"] if active else p["btn_bg"]
            fg = p["accent"] if active else p["ink"]
            b._gb_base_bg = bg  # type: ignore[attr-defined]
            b.configure(bg=bg, fg=fg, font=("Microsoft YaHei UI", 8, "bold" if active else "normal"))

        for ch in frame.winfo_children():
            ch.destroy()

        conn_name = str(self.cfg.get("connectorName", "Gemini Bridge"))
        q = self._mem_drawer_search.strip()

        if self._mem_drawer_tab == "checkpoints":
            ckpts = list_checkpoints(cdir, query=q)[:30]
            if not ckpts:
                tk.Label(frame, text="暂无匹配的检查点快照", bg=p["bg"], fg=p["muted"], pady=20, font=("Microsoft YaHei UI", 9)).pack()
                return
            for ck in ckpts:
                self._build_quick_ckpt_card(frame, ck, conn_name)
        elif self._mem_drawer_tab == "projects":
            projs = list_memory_projects(mdir)
            if q:
                projs = [(pn, cnt) for pn, cnt in projs if q.casefold() in pn.casefold()]
            if not projs:
                tk.Label(frame, text="暂无项目记忆分组", bg=p["bg"], fg=p["muted"], pady=20, font=("Microsoft YaHei UI", 9)).pack()
                return
            for pname, cnt in projs[:20]:
                self._build_quick_project_card(frame, mdir, pname, cnt, conn_name)
        else:
            mems = list_memories(mdir, query=q, limit=40)
            if not mems:
                tk.Label(frame, text="没有匹配的记忆（点右上角「🗖 管理台」可新建）", bg=p["bg"], fg=p["muted"], pady=20, font=("Microsoft YaHei UI", 9)).pack()
                return
            for rec in mems:
                self._build_quick_memory_card(frame, rec, conn_name)

        if self._mem_drawer_canvas is not None:
            try:
                self._mem_drawer_canvas.yview_moveto(0.0)
            except Exception:
                pass

    def _build_quick_memory_card(self, parent: tk.Frame, rec: MemoryRecord, conn_name: str) -> None:
        p = self.palette
        card = tk.Frame(parent, bg=p["surface"], padx=8, pady=6, highlightthickness=1, highlightbackground=p["border"])
        card.pack(fill="x", pady=(0, 5))

        top = tk.Frame(card, bg=p["surface"])
        top.pack(fill="x")
        badge_fg = p.get(rec.kind_tone, p["muted"])
        tk.Label(top, text=rec.kind_label, bg=p["surface"], fg=badge_fg, font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")
        tk.Label(top, text=rec.project_display[:18], bg=p["surface"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(6, 0))

        self._make_btn(
            top,
            "🚀 新对话",
            lambda r=rec: self._paste_text_action(build_memories_injection_prompt(conn_name, [r]), f"注入·{r.title[:12]}", new_chat=True),
            tone="primary",
            padx=7,
            pady=1,
            font_size=8,
            bold=True,
        ).pack(side="right")
        self._make_btn(
            top,
            "⚡ 注入",
            lambda r=rec: self._paste_text_action(build_memories_injection_prompt(conn_name, [r]), f"注入·{r.title[:12]}", new_chat=False),
            tone="ok",
            padx=7,
            pady=1,
            font_size=8,
            bold=True,
        ).pack(side="right", padx=(0, 4))

        tk.Label(
            card,
            text=rec.title,
            bg=p["surface"],
            fg=p["ink"],
            anchor="w",
            justify="left",
            wraplength=435,
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(fill="x", pady=(3, 1))
        tk.Label(
            card,
            text=rec.snippet,
            bg=p["surface"],
            fg=p["muted"],
            anchor="w",
            justify="left",
            wraplength=435,
            font=("Microsoft YaHei UI", 8),
        ).pack(fill="x")

    def _build_quick_ckpt_card(self, parent: tk.Frame, ck: CheckpointRecord, conn_name: str) -> None:
        p = self.palette
        card = tk.Frame(parent, bg=p["surface"], padx=8, pady=6, highlightthickness=1, highlightbackground=p["border"])
        card.pack(fill="x", pady=(0, 5))

        top = tk.Frame(card, bg=p["surface"])
        top.pack(fill="x")
        tag = "🤖 自动快照" if ck.auto else "📦 检查点"
        tk.Label(top, text=f"{tag} · {ck.created_at[:16]}", bg=p["surface"], fg=p["accent"], font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")

        self._make_btn(
            top,
            "🚀 新对话",
            lambda c=ck: self._paste_text_action(build_checkpoint_injection_prompt(conn_name, c), f"快照·{c.display_title[:12]}", new_chat=True),
            tone="primary",
            padx=7,
            pady=1,
            font_size=8,
            bold=True,
        ).pack(side="right")
        self._make_btn(
            top,
            "⚡ 注入",
            lambda c=ck: self._paste_text_action(build_checkpoint_injection_prompt(conn_name, c), f"快照·{c.display_title[:12]}", new_chat=False),
            tone="ok",
            padx=7,
            pady=1,
            font_size=8,
            bold=True,
        ).pack(side="right", padx=(0, 4))

        tk.Label(
            card,
            text=ck.display_title,
            bg=p["surface"],
            fg=p["ink"],
            anchor="w",
            justify="left",
            wraplength=435,
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(fill="x", pady=(3, 1))
        if ck.preview:
            tk.Label(
                card,
                text=" ".join(ck.preview.split())[:88],
                bg=p["surface"],
                fg=p["muted"],
                anchor="w",
                justify="left",
                wraplength=435,
                font=("Microsoft YaHei UI", 8),
            ).pack(fill="x")

    def _build_quick_project_card(self, parent: tk.Frame, mdir: str, project_name: str, count: int, conn_name: str) -> None:
        p = self.palette
        card = tk.Frame(parent, bg=p["surface"], padx=9, pady=7, highlightthickness=1, highlightbackground=p["border"])
        card.pack(fill="x", pady=(0, 5))

        def _inject_pack(new_chat: bool) -> None:
            items = list_memories(mdir, project=project_name, kind="pin")
            if not items:
                items = list_memories(mdir, project=project_name)[:8]
            else:
                # 附带最新 3 条避坑/资产
                extras = [m for m in list_memories(mdir, project=project_name) if m.kind != "pin"][:3]
                items = (items[:8] + extras)[:10]
            prompt = build_memories_injection_prompt(conn_name, items)
            self._paste_text_action(prompt, f"项目包·{project_name[:12]}", new_chat=new_chat)

        tk.Label(
            card,
            text=f"📂 {project_name}",
            bg=p["surface"],
            fg=p["ink"],
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        tk.Label(
            card,
            text=f"共 {count} 条记忆",
            bg=p["surface"],
            fg=p["muted"],
            font=("Microsoft YaHei UI", 8),
        ).pack(side="left", padx=(8, 0))

        self._make_btn(card, "🚀 新对话注入包", lambda: _inject_pack(True), tone="primary", padx=8, pady=2, font_size=8, bold=True).pack(side="right")
        self._make_btn(card, "⚡ 注入当前", lambda: _inject_pack(False), tone="ok", padx=8, pady=2, font_size=8, bold=True).pack(side="right", padx=(0, 5))

    def _toggle_auto_memory(self, value: bool) -> None:
        def _worker() -> None:
            try:
                self.client.set_preferences(autoMemoryAnchor=value)
                self._schedule(lambda: (self.show_toast(f"自动防失忆已{'开启' if value else '关闭'}", "ok"), self._trigger_poll_now()))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"切换失败：{m}", "danger", 3.5))

        threading.Thread(target=_worker, daemon=True).start()

    def _pick_and_set_memory_dir(self) -> None:
        def _worker() -> None:
            try:
                picked = self.client.pick_memory_dir()
                if not picked.get("picked") or not picked.get("path"):
                    return
                res = self.client.set_preferences(customMemoryDir=str(picked["path"]))
                migrated = int(res.get("migratedFiles") or 0)
                self._schedule(
                    lambda: (
                        self.show_toast(f"已切换记忆库位置（同步 {migrated} 项数据）", "ok", 3.5),
                        self._trigger_poll_now(),
                    )
                )
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"更改位置失败：{m}", "danger", 4.0))

        threading.Thread(target=_worker, daemon=True).start()

    @staticmethod
    def _workspace_display_name(proj: dict[str, Any]) -> str:
        raw_path = str(proj.get("path") or "").strip().rstrip("\\/")
        if raw_path:
            base = os.path.basename(raw_path)
            if base:
                return base
        return str(proj.get("id") or "workspace")

    def _switch_default_workspace(
        self,
        proj: dict[str, Any],
        *,
        inject_mode: str = "",  # "" | "current" | "new_chat"
    ) -> None:
        pid = str(proj.get("id") or "").strip()
        ppath = str(proj.get("path") or "").strip()
        disp = self._workspace_display_name(proj)
        if not pid or self._ws_switching_id:
            return
        is_already_def = bool(proj.get("isDefault"))
        conn_name = str(self.cfg.get("connectorName", "Gemini Bridge"))
        prompt = build_workspace_kickoff_prompt(conn_name, disp, ppath or pid)

        def _after_switch() -> None:
            self.selected_project_id = pid
            self._ws_switching_id = ""
            if inject_mode in ("current", "new_chat"):
                self._paste_text_action(
                    prompt,
                    f"工作区·{disp[:10]}",
                    new_chat=(inject_mode == "new_chat"),
                )
            else:
                self.show_toast(f"已切换优先工作区为「{disp}」（全机依然可见）", "ok")
                self._update_bar_visuals()
                self._render_popup(force=True)
            self._trigger_poll_now()

        if is_already_def and inject_mode:
            _after_switch()
            return

        self._ws_switching_id = pid
        self._render_popup(force=True)

        def _worker() -> None:
            try:
                self.client.set_default_workspace(pid, fallback_path=ppath)
                self._schedule(_after_switch)
            except Exception as exc:
                err_msg = str(exc)

                def _fail(m: str = err_msg) -> None:
                    self._ws_switching_id = ""
                    self.show_toast(f"切换工作区失败：{m}", "danger", 3.8)
                    self._render_popup(force=True)

                self._schedule(_fail)

        threading.Thread(target=_worker, daemon=True).start()

    def _pick_and_add_workspace(self, path_var: tk.StringVar) -> None:
        from tkinter import filedialog

        picked = filedialog.askdirectory(parent=self.popup, title="选择要添加的本地工作区文件夹")
        if picked:
            path_var.set(os.path.normpath(picked))

    def _submit_add_workspace(self, raw_path: str, raw_name: str) -> None:
        cleaned = raw_path.strip().strip('"')
        name = raw_name.strip()
        if not cleaned:
            self.show_toast("请填写或浏览选择一个本机文件夹路径", "warn")
            return

        def _worker() -> None:
            try:
                res = self.client.add_workspace(cleaned, name=name or None, make_default=True)
                new_id = str(res.get("id") or name or os.path.basename(cleaned.rstrip("\\/")) or "")

                def _done() -> None:
                    self._ws_adding = False
                    if new_id:
                        self.selected_project_id = new_id
                    self.show_toast(f"已添加并设为优先工作区「{new_id or cleaned}」", "ok")
                    self._trigger_poll_now()
                    self._render_popup(force=True)

                self._schedule(_done)
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"添加工作区失败：{m}", "danger", 4.0))

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_subagent_cache(self, *, force: bool = False) -> None:
        now = time.time()
        if not force and (now - self._sa_last_read) < 1.2:
            return
        self._sa_last_read = now
        try:
            res = list_subagent_tasks(self.client.state_dir, limit=20)
            self._sa_tasks = list(res.get("tasks") or [])
            self._sa_counts = dict(res.get("counts") or {})
            self._sa_settings = get_subagent_settings(self.client.state_dir)
        except Exception:
            pass

    def _inject_subagent_prompt(
        self,
        text: str,
        *,
        new_chat: bool,
        toast_ok: str,
        switch_task_mode: bool = False,
    ) -> None:
        hwnd = self.gemini_state.hwnd if self.gemini_state.found else None
        if not hwnd:
            self.show_toast("未检测到 Gemini 桌面端窗口，已改为复制到剪贴板", "warn", 3.4)
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(text)
            except Exception:
                pass
            return
        self.active_drawer = None
        self._render_popup(force=True)

        def _worker() -> None:
            ok = False
            msg = ""
            switched_task = False
            try:
                if switch_task_mode and not new_chat:
                    sw_ok, sw_reason = ensure_gemini_task_mode(int(hwnd))
                    switched_task = bool(sw_ok and sw_reason == "switched")
                ok, msg = focus_and_paste_into_gemini(
                    text,
                    int(hwnd),
                    paste=True,
                    new_chat=new_chat,
                    use_clipboard=True,
                )
                if ok and switch_task_mode and new_chat:
                    time.sleep(0.35)
                    sw_ok, sw_reason = ensure_gemini_task_mode(int(hwnd))
                    switched_task = bool(sw_ok and sw_reason == "switched")
            except Exception as exc:
                ok = False
                msg = str(exc)
            if ok:
                final_toast = (
                    f"已切到 Task 模式 · {toast_ok}" if switched_task else toast_ok
                )
                self._schedule(lambda m=final_toast: self.show_toast(m, "ok", 3.6))
            else:
                self._schedule(lambda m=msg: self.show_toast(f"填入失败：{m or '请先点击 Gemini 输入框再重试'}", "warn", 3.6))

        threading.Thread(target=_worker, name="bridge-desktop-subagent-fill", daemon=True).start()

    def _render_subagent_drawer(self, parent: tk.Frame) -> None:
        p = self.palette
        self._refresh_subagent_cache(force=True)
        counts = self._sa_counts
        tasks = self._sa_tasks
        conn_name = str(self.cfg.get("connectorName") or "Gemini Bridge")

        head = tk.Frame(parent, bg=p["surface"])
        head.pack(fill="x", pady=(0, 5))
        tk.Label(
            head,
            text="子代理队列（Neon ↔ Helium）",
            bg=p["surface"],
            fg=p["ink"],
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")
        self._make_btn(head, "✕", lambda: self.toggle_drawer("subagent"), padx=6, pady=1, font_size=8).pack(side="right")

        cfg = self._sa_settings
        orch_on = bool(cfg.get("orchestratorEnabled"))
        br_on = bool(cfg.get("delegateBrowser", True))
        hv_on = bool(cfg.get("delegateHeavy", True))

        def _toggle_sa_cfg(patch: dict[str, bool]) -> None:
            try:
                self._sa_settings = set_subagent_settings(self.client.state_dir, patch)
                on_now = bool(self._sa_settings.get("orchestratorEnabled"))
                if "orchestratorEnabled" in patch:
                    self.show_toast(
                        "已开启主代理编排模式：Neon 会自觉把执行活派给 Helium（双端实时互通）"
                        if on_now
                        else "已关闭主代理编排模式：恢复单窗直接执行",
                        "ok",
                        3.2,
                    )
                self._update_bar_visuals()
                self._render_popup(force=True)
            except Exception as exc:
                self.show_toast(f"保存编排设置失败：{exc}", "danger", 3.6)

        mode_bar = tk.Frame(parent, bg=p["ok_soft"] if orch_on else p["surface_alt"], padx=8, pady=6)
        mode_bar.pack(fill="x", pady=(0, 6))
        mrow = tk.Frame(mode_bar, bg=p["ok_soft"] if orch_on else p["surface_alt"])
        mrow.pack(fill="x")
        self._make_btn(
            mrow,
            "🧭 主代理模式：开" if orch_on else "🧭 主代理模式：关",
            lambda: _toggle_sa_cfg({"orchestratorEnabled": not orch_on}),
            tone="ok" if orch_on else "primary",
            padx=7,
            pady=2,
            font_size=8,
            bold=True,
        ).pack(side="left", padx=(0, 5))
        self._make_btn(
            mrow,
            "🌐 浏览器派 Helium" if br_on else "🌐 浏览器自己做",
            lambda: _toggle_sa_cfg({"delegateBrowser": not br_on}),
            tone="primary" if (orch_on and br_on) else "ghost",
            padx=6,
            pady=2,
            font_size=8,
        ).pack(side="left", padx=(0, 4))
        self._make_btn(
            mrow,
            "⚙ 重活派 Helium" if hv_on else "⚙ 重活自己做",
            lambda: _toggle_sa_cfg({"delegateHeavy": not hv_on}),
            tone="primary" if (orch_on and hv_on) else "ghost",
            padx=6,
            pady=2,
            font_size=8,
        ).pack(side="left")
        tk.Label(
            mode_bar,
            text=(
                "已开启：Neon 调工具时自动收到路由提示，自觉派单给 Helium（执行子代理自带防套娃保护）。"
                if orch_on
                else "平时单窗建议关闭；双开 Neon + Helium 时打开，让主代理自觉把执行活派出去。"
            ),
            bg=p["ok_soft"] if orch_on else p["surface_alt"],
            fg=p["muted"],
            font=("Microsoft YaHei UI", 7),
            wraplength=420,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(4, 0))

        meta_bar = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=5)
        meta_bar.pack(fill="x", pady=(0, 6))
        tk.Label(
            meta_bar,
            text=(
                f"待接单 {counts.get('pending', 0)} · 执行中 {counts.get('running', 0)} · "
                f"待验收 {counts.get('done', 0) + counts.get('failed', 0)} · 由你按 Enter 发送"
            ),
            bg=p["surface_alt"],
            fg=p["muted"],
            font=("Microsoft YaHei UI", 8),
        ).pack(side="left")

        if self._sa_adding:
            form = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=7)
            form.pack(fill="x", pady=(0, 6))
            tk.Label(form, text="手动派单给 Helium 执行", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 8, "bold")).pack(anchor="w", pady=(0, 4))
            title_var = tk.StringVar(value=self._sa_add_title)
            e_title = tk.Entry(form, textvariable=title_var, bg=p["surface"], fg=p["ink"], insertbackground=p["ink"], relief="solid", bd=1, font=("Microsoft YaHei UI", 8))
            e_title.pack(fill="x", pady=(0, 4))
            t_inst = tk.Text(form, height=3, bg=p["surface"], fg=p["ink"], insertbackground=p["ink"], relief="solid", bd=1, font=("Microsoft YaHei UI", 8), wrap="word")
            if self._sa_add_inst:
                t_inst.insert("1.0", self._sa_add_inst)
            t_inst.pack(fill="x", pady=(0, 5))

            def _submit_sa() -> None:
                tv = title_var.get().strip()
                iv = t_inst.get("1.0", "end").strip()
                self._sa_add_title = tv
                self._sa_add_inst = iv
                if not tv or not iv:
                    self.show_toast("请填写任务标题和具体执行说明", "warn", 3.0)
                    return
                projs = (self.dashboard or {}).get("projects") or []
                cur = next((x for x in projs if x.get("isDefault")), projs[0] if projs else None)
                try:
                    enqueue_subagent_task(
                        self.client.state_dir,
                        title=tv,
                        instructions=iv,
                        target_model="helium",
                        from_model="neon",
                        workspace=str((cur or {}).get("id") or ""),
                        workspace_path=str((cur or {}).get("path") or ""),
                    )
                    self._sa_adding = False
                    self._sa_add_title = ""
                    self._sa_add_inst = ""
                    self._refresh_subagent_cache(force=True)
                    self._update_bar_visuals()
                    self.show_toast("已加入子代理队列，切到 Helium 窗口点「⚡ 填入」即可", "ok", 3.4)
                except Exception as exc:
                    self.show_toast(f"派单失败：{exc}", "danger", 3.6)
                self._render_popup(force=True)

            brow = tk.Frame(form, bg=p["surface_alt"])
            brow.pack(fill="x")
            self._make_btn(brow, "加入队列", _submit_sa, tone="primary", padx=10, pady=2, font_size=8, bold=True).pack(side="left", padx=(0, 5))
            self._make_btn(brow, "取消", lambda: (setattr(self, "_sa_adding", False), self._render_popup(force=True)), padx=8, pady=2, font_size=8).pack(side="left")

        if not tasks:
            tk.Label(
                parent,
                text="队列为空。在 Neon 对话里说「派给 Helium 执行」，或点下方「＋ 手动派单」。",
                bg=p["surface"],
                fg=p["muted"],
                font=("Microsoft YaHei UI", 8),
                wraplength=420,
                justify="left",
            ).pack(fill="x", pady=(6, 8))
        else:
            for t in tasks[:6]:
                tid = str(t.get("id") or "")
                st = str(t.get("status") or "pending")
                tm = str(t.get("targetModel") or "helium").upper()
                fm = str(t.get("fromModel") or "neon").upper()
                card = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=6)
                card.pack(fill="x", pady=(0, 5))
                top = tk.Frame(card, bg=p["surface_alt"])
                top.pack(fill="x")
                st_map = {
                    "pending": (f"待 {tm} 接单", p["warn_soft"], p["warn"]),
                    "running": (f"{tm} 执行中", p["accent_soft"], p["accent"]),
                    "done": ("已完成 · 待验收", p["ok_soft"], p["ok"]),
                    "failed": ("失败 / 受阻", p["danger_soft"], p["danger"]),
                    "cancelled": ("已取消", p["btn_bg"], p["muted"]),
                }
                st_txt, st_bg, st_fg = st_map.get(st, (st, p["btn_bg"], p["muted"]))
                tk.Label(top, text=f"{tid} · {t.get('title', '')}", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 8, "bold"), anchor="w").pack(side="left", fill="x", expand=True)
                tk.Label(top, text=st_txt, bg=st_bg, fg=st_fg, padx=5, pady=1, font=("Microsoft YaHei UI", 7, "bold")).pack(side="right")

                desc = str(t.get("summary") or t.get("instructions") or "").replace("\n", " ").strip()
                if len(desc) > 90:
                    desc = desc[:90] + "…"
                tk.Label(card, text=desc, bg=p["surface_alt"], fg=p["muted"], font=("Microsoft YaHei UI", 8), wraplength=415, justify="left", anchor="w").pack(fill="x", pady=(2, 4))

                btns = tk.Frame(card, bg=p["surface_alt"])
                btns.pack(fill="x")

                def _fill_worker(task_obj=t, new_chat=False) -> None:
                    claim_subagent_task(self.client.state_dir, str(task_obj.get("id") or ""))
                    self._refresh_subagent_cache(force=True)
                    self._update_bar_visuals()
                    prompt = build_subagent_worker_prompt(task_obj, conn_name)
                    self._inject_subagent_prompt(
                        prompt,
                        new_chat=new_chat,
                        switch_task_mode=True,
                        toast_ok=f"已填入 {str(task_obj.get('targetModel') or 'helium').upper()} 任务草稿，按 Enter 启动",
                    )

                def _fill_review(task_obj=t, from_label=fm) -> None:
                    prompt = build_subagent_review_prompt(task_obj, conn_name)
                    self._inject_subagent_prompt(prompt, new_chat=False, toast_ok=f"已填入 {from_label} 验收草稿，按 Enter 验收")

                def _del_task(task_id=tid) -> None:
                    delete_subagent_task(self.client.state_dir, task_id)
                    self._refresh_subagent_cache(force=True)
                    self._update_bar_visuals()
                    self._render_popup(force=True)

                if st in ("pending", "running"):
                    self._make_btn(btns, f"⚡ 填入 {tm}", lambda fn=_fill_worker: fn(new_chat=False), tone="primary", padx=7, pady=1, font_size=8, bold=True).pack(side="left", padx=(0, 4))
                    self._make_btn(btns, "🚀 新对话派发", lambda fn=_fill_worker: fn(new_chat=True), padx=7, pady=1, font_size=8).pack(side="left", padx=(0, 4))
                else:
                    self._make_btn(btns, f"✅ 交回 {fm} 验收", _fill_review, tone="ok", padx=7, pady=1, font_size=8, bold=True).pack(side="left", padx=(0, 4))
                self._make_btn(btns, "删除", _del_task, padx=6, pady=1, font_size=8).pack(side="right")

        foot = tk.Frame(parent, bg=p["surface"])
        foot.pack(fill="x", pady=(4, 0))
        self._make_btn(foot, "＋ 手动派单", lambda: (setattr(self, "_sa_adding", not self._sa_adding), self._render_popup(force=True)), tone="primary", padx=8, pady=2, font_size=8).pack(side="left", padx=(0, 5))
        if (counts.get("done", 0) + counts.get("failed", 0) + counts.get("cancelled", 0)) > 0:
            def _clear_done() -> None:
                clear_finished_subagent_tasks(self.client.state_dir)
                self._refresh_subagent_cache(force=True)
                self._update_bar_visuals()
                self._render_popup(force=True)
            self._make_btn(foot, "🧹 清理已完成", _clear_done, padx=8, pady=2, font_size=8).pack(side="right")

    def _render_workspace_drawer(self, parent: tk.Frame) -> None:
        p = self.palette
        projects = list((self.dashboard or {}).get("projects") or [])
        cur_def = next((x for x in projects if x.get("isDefault")), projects[0] if projects else None)

        self._render_drawer_header(
            parent,
            "选择优先工作区",
            f"当前：{self._workspace_display_name(cur_def)}" if cur_def else "尚未登记",
        )

        tip_bg = p["accent_soft"] if cur_def else p["surface_alt"]
        tk.Label(
            parent,
            text=(
                "类似 Antigravity：对话开始时选定优先工作区，AI 会默认优先处理该目录；"
                "仍保留全机访问能力，也可随时查看工作区以外的文件。"
            ),
            bg=tip_bg,
            fg=p["accent"] if cur_def else p["muted"],
            padx=8,
            pady=5,
            anchor="w",
            justify="left",
            wraplength=self.POPUP_WIDTH - 46,
            font=("Microsoft YaHei UI", 8),
        ).pack(fill="x", pady=(0, 6))

        if self._ws_adding:
            form = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=8)
            form.pack(fill="x", pady=(0, 6))
            tk.Label(
                form,
                text="添加并设为优先工作区",
                bg=p["surface_alt"],
                fg=p["ink"],
                font=("Microsoft YaHei UI", 9, "bold"),
                anchor="w",
            ).pack(fill="x", pady=(0, 4))

            path_var = tk.StringVar(value=self._ws_add_path)
            name_var = tk.StringVar(value=self._ws_add_name)

            pr = tk.Frame(form, bg=p["surface_alt"])
            pr.pack(fill="x", pady=(0, 4))
            path_ent = tk.Entry(
                pr,
                textvariable=path_var,
                bg=p["input_bg"],
                fg=p["ink"],
                insertbackground=p["ink"],
                relief="flat",
                font=("Microsoft YaHei UI", 9),
            )
            path_ent.pack(side="left", fill="x", expand=True, ipady=3, padx=(0, 4))
            self._make_btn(pr, "浏览…", lambda v=path_var: self._pick_and_add_workspace(v), padx=8, pady=2, font_size=8).pack(side="right")

            nr = tk.Frame(form, bg=p["surface_alt"])
            nr.pack(fill="x", pady=(0, 6))
            tk.Label(nr, text="简称（可选英文）", bg=p["surface_alt"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(0, 6))
            tk.Entry(
                nr,
                textvariable=name_var,
                bg=p["input_bg"],
                fg=p["ink"],
                insertbackground=p["ink"],
                relief="flat",
                font=("Microsoft YaHei UI", 9),
            ).pack(side="left", fill="x", expand=True, ipady=2)

            acts = tk.Frame(form, bg=p["surface_alt"])
            acts.pack(fill="x")
            self._make_btn(
                acts,
                "取消",
                lambda: (setattr(self, "_ws_adding", False), self._render_popup(force=True)),
                padx=8,
                pady=2,
                font_size=8,
            ).pack(side="right", padx=(4, 0))
            self._make_btn(
                acts,
                "添加并设优先",
                lambda pv=path_var, nv=name_var: self._submit_add_workspace(pv.get(), nv.get()),
                tone="primary",
                padx=10,
                pady=2,
                font_size=8,
                bold=True,
            ).pack(side="right")
            return

        if not projects:
            tk.Label(
                parent,
                text="暂未检测到已登记工作区，请确认 Gemini Bridge 已启动或点击下方添加。",
                bg=p["surface_alt"],
                fg=p["muted"],
                padx=10,
                pady=12,
                wraplength=self.POPUP_WIDTH - 48,
                font=("Microsoft YaHei UI", 9),
            ).pack(fill="x", pady=(0, 6))
        else:
            list_container = tk.Frame(parent, bg=p["surface"])
            list_container.pack(fill="x")
            for proj in projects[:10]:
                pid = str(proj.get("id") or "")
                ppath = str(proj.get("path") or pid)
                disp = self._workspace_display_name(proj)
                is_def = bool(proj.get("isDefault"))

                card = tk.Frame(
                    list_container,
                    bg=p["ok_soft"] if is_def else p["surface_alt"],
                    padx=8,
                    pady=6,
                )
                card.pack(fill="x", pady=(0, 4))

                top_r = tk.Frame(card, bg=card["bg"])
                top_r.pack(fill="x")
                tk.Label(
                    top_r,
                    text=f"📁 {disp}",
                    bg=card["bg"],
                    fg=p["ink"],
                    font=("Microsoft YaHei UI", 9, "bold"),
                ).pack(side="left")
                if pid and pid != disp:
                    tk.Label(top_r, text=f" ({pid})", bg=card["bg"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="left")
                if is_def:
                    tk.Label(top_r, text="✓ 当前优先", bg=card["bg"], fg=p["ok"], font=("Microsoft YaHei UI", 8, "bold")).pack(side="right")

                tk.Label(
                    card,
                    text=ppath,
                    bg=card["bg"],
                    fg=p["muted"],
                    anchor="w",
                    font=("Microsoft YaHei UI", 8),
                ).pack(fill="x", pady=(1, 4))

                btn_r = tk.Frame(card, bg=card["bg"])
                btn_r.pack(fill="x")
                if not is_def:
                    self._make_btn(
                        btn_r,
                        "切换中…" if self._ws_switching_id == pid else "设为优先",
                        lambda pr=proj: self._switch_default_workspace(pr),
                        padx=7,
                        pady=2,
                        font_size=8,
                    ).pack(side="left", padx=(0, 4))
                self._make_btn(
                    btn_r,
                    "⚡ 填入当前",
                    lambda pr=proj: self._switch_default_workspace(pr, inject_mode="current"),
                    padx=7,
                    pady=2,
                    font_size=8,
                ).pack(side="left", padx=(0, 4))
                self._make_btn(
                    btn_r,
                    "🚀 新对话",
                    lambda pr=proj: self._switch_default_workspace(pr, inject_mode="new_chat"),
                    tone="primary",
                    padx=8,
                    pady=2,
                    font_size=8,
                    bold=True,
                ).pack(side="left", padx=(0, 4))
                if ppath and os.path.isdir(ppath):
                    def _open_ws_dir(target_dir: str = ppath) -> None:
                        try:
                            if os.name == "nt":
                                os.startfile(target_dir)  # type: ignore[attr-defined]
                        except Exception as exc:
                            self.show_toast(f"打开目录失败：{exc}", "danger", 3.0)

                    self._make_btn(btn_r, "📂", _open_ws_dir, padx=6, pady=2, font_size=8).pack(side="right")

        foot = tk.Frame(parent, bg=p["surface"])
        foot.pack(fill="x", pady=(4, 0))
        self._make_btn(
            foot,
            "＋ 添加工作区",
            lambda: (setattr(self, "_ws_adding", True), self._render_popup(force=True)),
            tone="primary",
            padx=10,
            pady=3,
            font_size=8,
            bold=True,
        ).pack(side="left")

    def _render_settings_drawer(self, parent: tk.Frame) -> None:
        p = self.palette
        self._render_drawer_header(parent, f"桌面灵动岛设置 · v{__version__}", f"通道：{self.client.transport_mode}")

        # 1. 连接器名称
        r1 = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=7)
        r1.pack(fill="x", pady=(0, 6))
        tk.Label(r1, text="一键贴入的连接器名称", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 9, "bold")).pack(anchor="w")
        name_row = tk.Frame(r1, bg=p["surface_alt"])
        name_row.pack(fill="x", pady=(4, 0))
        name_var = tk.StringVar(value=str(self.cfg.get("connectorName", "Gemini Bridge")))
        ent = tk.Entry(
            name_row,
            textvariable=name_var,
            bg=p["input_bg"],
            fg=p["ink"],
            insertbackground=p["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=p["border"],
            font=("Microsoft YaHei UI", 9),
        )
        ent.pack(side="left", fill="x", expand=True, ipady=3, padx=(0, 6))

        def _save_name() -> None:
            self.cfg["connectorName"] = name_var.get().strip() or "Gemini Bridge"
            save_config(self.cfg, self.config_dir)
            self.show_toast(f"已保存连接名：{self.cfg['connectorName']}", "ok")

        self._make_btn(name_row, "保存", _save_name, tone="primary", padx=10, pady=3, font_size=9).pack(side="right")

        # 2. 停靠位置与主题
        r2 = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=7)
        r2.pack(fill="x", pady=(0, 6))
        pos_row = tk.Frame(r2, bg=p["surface_alt"])
        pos_row.pack(fill="x", pady=(0, 6))
        tk.Label(pos_row, text="停靠位置", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 9)).pack(side="left")
        for val, txt in (("floating", "全局常驻"), ("top", "贴顶"), ("bottom", "贴底")):
            active = self.cfg.get("dockPosition") == val
            self._make_btn(
                pos_row,
                txt,
                lambda v=val: self._set_dock_mode_from_settings(v),
                tone="primary" if active else "ghost",
                padx=8,
                pady=2,
                font_size=8,
            ).pack(side="right", padx=(4, 0))

        theme_row = tk.Frame(r2, bg=p["surface_alt"])
        theme_row.pack(fill="x")
        tk.Label(theme_row, text="外观主题", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 9)).pack(side="left")
        for val, txt in (("dark", "深色"), ("light", "浅色"), ("auto", "跟随系统")):
            active = self.cfg.get("theme") == val
            self._make_btn(
                theme_row,
                txt,
                lambda v=val: self._change_theme(v),
                tone="primary" if active else "ghost",
                padx=8,
                pady=2,
                font_size=8,
            ).pack(side="right", padx=(4, 0))

        # 3. 开关与提示音
        r3 = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=7)
        r3.pack(fill="x", pady=(0, 6))
        toggles = [
            ("完全自动审批模式（本机 MCP 全部免确认放行）", "autoApproveAll"),
            ("已激活对话自动添加 @（聚焦空框自动补挂，不碰剪贴板）", "autoMentionEnabled"),
            ("所有对话自动添加 @（含新对话，免点首轮 ⚡ 贴 @）", "autoMentionAllChats"),
            ("Gemini 切走时自动隐藏灵动岛", "autoHideWhenUnfocused"),
            ("点「⚡ 贴 @」直接写入 Gemini 输入框（不碰剪贴板）", "pasteDirectlyIntoGemini"),
            ("待审批时播放本机提示音", "soundEnabled"),
            ("后台任务完成时播放提示音提醒", "taskDoneSound"),
            ("启动与后台自动检查桌面端更新", "autoCheckUpdates"),
        ]
        for label, key in toggles:
            tr = tk.Frame(r3, bg=p["surface_alt"])
            tr.pack(fill="x", pady=2)
            tk.Label(tr, text=label, bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 9)).pack(side="left")
            cur = bool(self.cfg.get(key, key not in ("autoApproveAll", "autoMentionAllChats")))
            cmd = (lambda nxt=(not cur): self._set_auto_approve_mode(nxt)) if key == "autoApproveAll" else (lambda k=key, nxt=(not cur): self._set_cfg_and_rerender(k, nxt))
            self._make_btn(
                tr,
                "已开" if cur else "已关",
                cmd,
                tone="ok" if cur else "ghost",
                padx=8,
                pady=1,
                font_size=8,
            ).pack(side="right")

        vol_row = tk.Frame(r3, bg=p["surface_alt"])
        vol_row.pack(fill="x", pady=(6, 0))
        tk.Label(vol_row, text=f"提示音量 ({self.cfg.get('soundVolume', 80)}%)", bg=p["surface_alt"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="left")
        self._make_btn(
            vol_row,
            "试听完成",
            lambda: play_chime_async("done", int(self.cfg.get("soundVolume", 80))),
            padx=7,
            pady=1,
            font_size=8,
        ).pack(side="right", padx=(4, 0))
        self._make_btn(
            vol_row,
            "试听审批",
            lambda: play_chime_async("normal", int(self.cfg.get("soundVolume", 80))),
            padx=7,
            pady=1,
            font_size=8,
        ).pack(side="right", padx=(6, 0))
        scale = tk.Scale(
            vol_row,
            from_=0,
            to=100,
            orient="horizontal",
            showvalue=False,
            length=104,
            bg=p["surface_alt"],
            fg=p["ink"],
            troughcolor=p["border"],
            highlightthickness=0,
            bd=0,
            command=self._on_volume_change,
        )
        scale.set(int(self.cfg.get("soundVolume", 80)))
        scale.pack(side="right")

        # 4. 独立内置浏览器（网页操作提前登录 / 清理登录态）
        b_info = get_isolated_browser_info(self.client.state_dir)
        r_br = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=7)
        r_br.pack(fill="x", pady=(0, 6))
        b_top = tk.Frame(r_br, bg=p["surface_alt"])
        b_top.pack(fill="x")
        if b_info.get("hasLocalProfile") or b_info.get("hasSyncedCookies"):
            b_status = f"独立隔离环境 · 已存登录态（{b_info.get('sizeMB', 0.0)} MB）"
        elif b_info.get("exists"):
            b_status = f"独立隔离环境 · 已就绪（{b_info.get('sizeMB', 0.0)} MB）"
        else:
            b_status = "独立隔离环境 · 尚未打开（绝不碰日常浏览器）"
        tk.Label(b_top, text="🌐 内置浏览器（网页操作）", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")
        tk.Label(b_top, text=b_status, bg=p["surface_alt"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="right")

        b_btns = tk.Frame(r_br, bg=p["surface_alt"])
        b_btns.pack(fill="x", pady=(5, 0))
        self._make_btn(
            b_btns,
            "🌐 打开内置浏览器",
            self._open_isolated_browser_action,
            tone="primary",
            padx=8,
            pady=2,
            font_size=8,
            bold=True,
        ).pack(side="left", padx=(0, 5))
        self._make_btn(
            b_btns,
            "📥 导入 Cookies",
            self._import_cookies_action,
            padx=8,
            pady=2,
            font_size=8,
        ).pack(side="left", padx=(0, 5))
        self._make_btn(
            b_btns,
            "🧹 清理",
            self._clear_isolated_browser_action,
            padx=7,
            pady=2,
            font_size=8,
        ).pack(side="left", padx=(0, 5))
        cursor_on = get_cursor_trace_enabled(self.client.state_dir)
        self._make_btn(
            b_btns,
            "🖱 轨迹开" if cursor_on else "🖱 轨迹关",
            self._toggle_browser_cursor_trace,
            tone="ok" if cursor_on else "ghost",
            padx=7,
            pady=2,
            font_size=8,
        ).pack(side="left", padx=(0, 5))
        self._make_btn(
            b_btns,
            "📂 目录",
            self._open_browser_profile_dir,
            padx=7,
            pady=2,
            font_size=8,
        ).pack(side="right")

        # 5. 实时版本检查与一键更新卡片（仅绑定 SDAS123F/Gemini-Bridge-Desktop）
        has_upd = bool(self._update_info.get("hasUpdate"))
        upd_bg = p["warn_soft"] if has_upd else p["surface_alt"]
        r4 = tk.Frame(parent, bg=upd_bg, padx=8, pady=7)
        r4.pack(fill="x", pady=(0, 6))
        u_top = tk.Frame(r4, bg=upd_bg)
        u_top.pack(fill="x")
        if self._update_applying:
            u_txt = "正在下载并原地更新桌面灵动岛…"
            u_fg = p["accent"]
        elif self._update_checking:
            u_txt = "正在检查 GitHub 最新版本…"
            u_fg = p["muted"]
        elif has_upd:
            u_txt = f"⬆ 发现新版 v{self._update_info.get('latestVersion')}（当前 v{__version__}）"
            u_fg = p["warn"]
        elif self._update_info.get("error"):
            u_txt = f"检查更新失败：{str(self._update_info.get('error'))[:26]}"
            u_fg = p["danger"]
        elif self._update_info.get("latestVersion"):
            u_txt = f"已是最新版本 v{__version__}"
            u_fg = p["ok"]
        else:
            u_txt = f"当前版本 v{__version__}（桌面端独立更新）"
            u_fg = p["ink"]
        tk.Label(u_top, text=u_txt, bg=upd_bg, fg=u_fg, font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")

        u_btns = tk.Frame(r4, bg=upd_bg)
        u_btns.pack(fill="x", pady=(5, 0))
        self._make_btn(
            u_btns,
            "检查中…" if self._update_checking else "检查更新",
            lambda: self._check_update_async(force=True, notify_up_to_date=True),
            padx=8,
            pady=2,
            font_size=8,
        ).pack(side="left", padx=(0, 5))
        if has_upd and self._update_info.get("downloadUrl") and not self._update_applying:
            self._make_btn(
                u_btns,
                "⚡ 一键更新并重启",
                self._apply_update_async,
                tone="primary",
                padx=9,
                pady=2,
                font_size=8,
                bold=True,
            ).pack(side="left", padx=(0, 5))
        self._make_btn(
            u_btns,
            "Releases",
            lambda: webbrowser.open(str(self._update_info.get("releaseUrl") or RELEASES_PAGE_URL)),
            padx=8,
            pady=2,
            font_size=8,
        ).pack(side="right")

        foot = tk.Frame(parent, bg=p["surface"])
        foot.pack(fill="x", pady=(4, 0))
        tk.Label(
            foot,
            text=f"全局热键：{self.cfg.get('hotkeyLabel', 'Alt+Shift+G')} 一键贴 @  |  拖动左侧圆点可自由停靠",
            bg=p["surface"],
            fg=p["muted"],
            font=("Microsoft YaHei UI", 8),
        ).pack(side="left")
        self._make_btn(foot, "退出", self.shutdown, tone="danger", padx=8, pady=2, font_size=8).pack(side="right")

    def _open_isolated_browser_action(self) -> None:
        state_dir = self.client.state_dir

        def _worker() -> None:
            try:
                open_isolated_browser(state_dir)
                self._schedule(lambda: (
                    self.show_toast("已打开独立内置浏览器，登录常用网站后 AI 操作网页自动免重登", "ok", 3.6),
                    self._render_popup(force=True) if self.active_drawer == "settings" else None,
                ))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"打开内置浏览器失败：{m}", "danger", 4.0))

        threading.Thread(target=_worker, name="bridge-desktop-open-browser", daemon=True).start()

    def _import_cookies_action(self) -> None:
        """从文件（JSON / Netscape cookies.txt）或剪贴板导入常用网站 Cookies（自动剔除 Google 域名）。"""
        from tkinter import filedialog

        raw_text = ""
        # 先弹出文件选择框（支持 Cookie-Editor / EditThisCookie 导出的 .json 或 .txt）
        try:
            chosen = filedialog.askopenfilename(
                parent=self.root,
                title="选择 Cookies 文件（取消则尝试读取剪贴板 JSON）",
                filetypes=[("Cookies 文件", "*.json *.txt"), ("所有文件", "*.*")],
            )
        except Exception:
            chosen = ""

        if chosen:
            try:
                raw_text = os.path.abspath(chosen)
                with open(raw_text, "r", encoding="utf-8", errors="ignore") as fh:
                    raw_text = fh.read()
            except OSError as exc:
                self.show_toast(f"读取 Cookies 文件失败：{exc}", "danger", 3.6)
                return
        else:
            # 用户取消选文件时，智能尝试读取剪贴板里的 Cookie-Editor JSON
            try:
                clip = self.root.clipboard_get()
            except Exception:
                clip = ""
            if clip and (clip.lstrip().startswith("[") or clip.lstrip().startswith("{") or "\t" in clip):
                raw_text = clip
            else:
                self.show_toast("已取消（支持选择 .json/.txt 文件，或复制 Cookie JSON 后再点）", "warn", 3.6)
                return

        try:
            res = import_cookies_to_isolated_browser(self.client.state_dir, raw_text)
            imp = int(res.get("imported") or 0)
            skip = int(res.get("skippedGoogle") or 0)
            extra = f"（已自动排除 {skip} 条 Google 域名）" if skip > 0 else "（已自动排除 Google 域名）"
            self.show_toast(f"✅ 已导入 {imp} 条 Cookies{extra}，AI 打开内置浏览器自动生效", "ok", 4.0)
            if self.active_drawer == "settings":
                self._render_popup(force=True)
        except Exception as exc:
            self.show_toast(f"导入 Cookies 失败：{exc}", "danger", 4.0)

    def _clear_isolated_browser_action(self) -> None:
        state_dir = self.client.state_dir

        def _worker() -> None:
            try:
                res = clear_isolated_browser_state(state_dir)
                locked = int(res.get("locked") or 0)
                if locked > 0:
                    msg = "已写入清理标记（部分文件正被打开的内置浏览器占用，关闭窗口后生效）"
                    tone = "warn"
                else:
                    msg = "已清理独立内置浏览器的 Cookies 与登录态（不影响日常浏览器）"
                    tone = "ok"
                self._schedule(lambda m=msg, t=tone: (
                    self.show_toast(m, t, 3.6),
                    self._render_popup(force=True) if self.active_drawer == "settings" else None,
                ))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"清理登录态失败：{m}", "danger", 3.8))

        threading.Thread(target=_worker, name="bridge-desktop-clear-browser", daemon=True).start()

    def _toggle_browser_cursor_trace(self) -> None:
        current = get_cursor_trace_enabled(self.client.state_dir)
        target = not current
        try:
            set_cursor_trace_enabled(self.client.state_dir, target)
            msg = "已开启内置浏览器 AI 鼠标轨迹与点击波纹（实时生效）" if target else "已关闭内置浏览器 AI 鼠标轨迹（实时生效）"
            self.show_toast(msg, "ok", 3.0)
        except Exception as exc:
            self.show_toast(f"切换鼠标轨迹失败：{exc}", "danger", 3.6)
        if self.active_drawer == "settings":
            self._render_popup(force=True)

    def _open_browser_profile_dir(self) -> None:
        pdir = browser_profile_dir(self.client.state_dir)
        pdir.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(pdir))  # type: ignore[attr-defined]
            self.show_toast("已打开内置浏览器隔离目录", "ok")
        except Exception as exc:
            self.show_toast(f"打开目录失败：{exc}", "danger", 3.2)

    def _check_update_async(self, *, force: bool = False, notify_up_to_date: bool = False) -> None:
        if self._update_checking or self._update_applying or self._closing:
            return
        self._update_checking = True
        if self.active_drawer == "settings":
            self._render_popup(force=True)
        cfg_root = self.config_dir or desktop_config_dir()

        def _worker() -> None:
            info = check_desktop_update(cfg_root, force=force)

            def _done() -> None:
                self._update_checking = False
                self._update_info = info
                self._update_bar_visuals()
                if info.get("hasUpdate"):
                    latest = str(info.get("latestVersion") or "")
                    if force or latest != self._update_notified_ver:
                        self._update_notified_ver = latest
                        self.show_toast(f"⬆ 发现桌面端新版 v{latest}，点顶栏胶囊即可更新", "warn", 4.2)
                elif info.get("error"):
                    if notify_up_to_date:
                        self.show_toast(f"检查更新失败：{info['error']}", "danger", 3.4)
                elif notify_up_to_date:
                    self.show_toast(f"当前已是最新版 v{__version__}", "ok", 2.4)
                if self.active_drawer == "settings":
                    self._render_popup(force=True)

            self._schedule(_done)

        threading.Thread(target=_worker, name="bridge-desktop-update-check", daemon=True).start()

    def _apply_update_async(self) -> None:
        dl_url = str(self._update_info.get("downloadUrl") or "").strip()
        if not dl_url or self._update_applying:
            return
        self._update_applying = True
        self.show_toast("正在下载并更新桌面灵动岛，请稍候…", "ok", 8.0)
        if self.active_drawer == "settings":
            self._render_popup(force=True)
        install_root = get_install_root()

        def _worker() -> None:
            try:
                res = apply_desktop_update(install_root, dl_url)
                new_ver = str(res.get("version") or self._update_info.get("latestVersion") or "")

                def _restart() -> None:
                    self._update_applying = False
                    self.show_toast(f"✅ 已更新至 v{new_ver}，正在重启灵动岛…", "ok", 2.0)
                    if relaunch_desktop_island(install_root):
                        self.root.after(450, self.shutdown)

                self._schedule(_restart)
            except Exception as exc:
                err_msg = str(exc)

                def _fail() -> None:
                    self._update_applying = False
                    self.show_toast(f"更新失败：{err_msg}", "danger", 4.5)
                    if self.active_drawer == "settings":
                        self._render_popup(force=True)

                self._schedule(_fail)

        threading.Thread(target=_worker, name="bridge-desktop-update-apply", daemon=True).start()

    def _schedule_update_check_loop(self) -> None:
        if self._closing:
            return
        if self.cfg.get("autoCheckUpdates", True):
            self._check_update_async(force=False, notify_up_to_date=False)
        # 每 6 小时后台静默复查一次
        self.root.after(6 * 3600 * 1000, self._schedule_update_check_loop)

    def _set_dock_mode_from_settings(self, mode: str) -> None:
        self.cfg["dockPosition"] = mode
        if mode in ("bottom", "top"):
            self.cfg["offsetX"] = 0
            self.cfg["offsetY"] = 10
            self.cfg["autoHideWhenUnfocused"] = True
        else:
            self.cfg["autoHideWhenUnfocused"] = False
        save_config(self.cfg, self.config_dir)
        self._update_bar_visuals()
        self._render_popup(force=True)
        self._tick_dock(force=True)

    def _set_cfg_and_rerender(self, key: str, value: Any) -> None:
        self.cfg[key] = value
        save_config(self.cfg, self.config_dir)
        self._update_bar_visuals()
        self._render_popup(force=True)
        self._tick_dock(force=True)

    def _change_theme(self, theme_val: str) -> None:
        self.cfg["theme"] = theme_val
        save_config(self.cfg, self.config_dir)
        self.palette = resolve_palette(theme_val)
        self._build_bar()
        self._update_bar_visuals()
        self._apply_native_styles()
        self._render_popup(force=True)

    def _on_volume_change(self, val_str: str) -> None:
        try:
            self.cfg["soundVolume"] = max(0, min(100, int(float(val_str))))
            save_config(self.cfg, self.config_dir)
        except Exception:
            pass

    # --- 窗口随动吸附与定位 ---

    def _reposition_popup(self) -> None:
        if self._last_popup_sig == "none":
            return
        try:
            self.popup.update_idletasks()
            bw, bh = self._measure_bar_size()
            is_toast_only = not self.approvals and self.active_drawer is None
            if is_toast_only:
                pw = max(200, int(self.popup.winfo_reqwidth()))
            else:
                pw = max(int(bw * 0.78), int(self.popup.winfo_reqwidth()))
            ph = max(36, int(self.popup.winfo_reqheight()))
            work = get_work_area()
            if self._last_geometry is not None:
                bx, by = self._last_geometry[2], self._last_geometry[3]
            else:
                bx, by = self.root.winfo_x(), self.root.winfo_y()
            # 默认在灵动岛正上方居中弹出；若贴顶导致上方放不下则自动向下展开
            px = bx + (bw - pw) // 2
            py = by - ph - 8
            if py < work.top + 8:
                py = by + bh + 8
            px = max(work.left + 8, min(work.right - pw - 8, px))
            py = max(work.top + 8, min(work.bottom - ph - 8, py))
            self.popup.geometry(f"{pw}x{ph}+{int(px)}+{int(py)}")
            self.popup.update_idletasks()
            move_window_fast(int(self.popup.winfo_id()), int(px), int(py))
            apply_round_region(int(self.popup.winfo_id()), pw, ph, radius=14 if is_toast_only else 16)
        except Exception:
            pass

    def _tick_dock(self, *, force: bool = False) -> None:
        if self._closing or self._drag_state is not None:
            return
        own = self._own_hwnds()
        fg = get_foreground_hwnd()
        own_fg = fg in own
        self.gemini_state = find_gemini_desktop_window(own_hwnds=own)

        # Toast 到期自动收起
        if self._toast_text and time.time() >= self._toast_until:
            self._toast_text = ""
            self._render_popup(force=False)

        want_visible = should_island_be_visible(
            gemini=self.gemini_state,
            dock_position=str(self.cfg.get("dockPosition", "bottom")),
            auto_hide_when_unfocused=bool(self.cfg.get("autoHideWhenUnfocused", True)),
            has_pending_approval=bool(self.approvals),
            drawer_open=self.active_drawer is not None,
            own_is_foreground=own_fg or ((not self.gemini_state.found) and time.time() < self._startup_grace_until),
            manually_hidden=self.manually_hidden,
        )

        if not want_visible:
            if self.active_drawer is not None:
                self.active_drawer = None
                self._last_popup_sig = "none"
                self._update_bar_visuals()
            if self._visible:
                self._visible = False
                self.popup.withdraw()
                self.root.withdraw()
            return

        work = get_work_area()
        # 有审批但 Gemini 不在前台/未打开时，临时停靠右下角确保必见
        effective_pos = str(self.cfg.get("dockPosition", "bottom"))
        target_rect: Rect | None = self.gemini_state.rect if (self.gemini_state.found and not self.gemini_state.minimized) else None
        if self.approvals and target_rect is None:
            effective_pos = "floating"

        bw, bh = self._measure_bar_size()
        x, y = compute_dock_geometry(
            gemini_rect=target_rect,
            work_area=work,
            island_width=bw,
            island_height=bh,
            dock_position=effective_pos,
            offset_x=int(self.cfg.get("offsetX", 0)),
            offset_y=int(self.cfg.get("offsetY", 10)),
            floating_x=self.cfg.get("floatingX"),
            floating_y=self.cfg.get("floatingY"),
        )
        geom = (bw, bh, x, y)

        if not self._visible:
            self.root.geometry(f"{geom[0]}x{geom[1]}+{geom[2]}+{geom[3]}")
            self.root.deiconify()
            self.root.update_idletasks()
            self._apply_native_styles()
            move_window_fast(int(self.root.winfo_id()), geom[2], geom[3])
            apply_round_region(int(self.root.winfo_id()), geom[0], geom[1], radius=geom[1] // 2)
            self._visible = True
            self._last_geometry = geom
            if self._last_popup_sig != "none":
                self._reposition_popup()
                self.popup.deiconify()
        elif force or geom != self._last_geometry:
            size_changed = self._last_geometry is None or (geom[0], geom[1]) != (self._last_geometry[0], self._last_geometry[1])
            if size_changed:
                self.root.geometry(f"{geom[0]}x{geom[1]}+{geom[2]}+{geom[3]}")
                self.root.update_idletasks()
                apply_round_region(int(self.root.winfo_id()), geom[0], geom[1], radius=geom[1] // 2)
            # 无论是否 force，均走 Win32 SetWindowPos 立即原生到位，避免 Tk 延迟 geometry 被吞
            move_window_fast(int(self.root.winfo_id()), geom[2], geom[3])
            self._last_geometry = geom
            self._reposition_popup()

    def _schedule_loops(self) -> None:
        if self._closing:
            return
        self._tick_dock()
        self.root.after(60, self._schedule_loops)

    def _schedule_poll_loop(self) -> None:
        if self._closing:
            return
        self._trigger_poll_now()
        # 全自动审批模式 400ms 极速静默放行；有审批/抽屉 900ms；空闲 1800ms 低功耗
        if self.cfg.get("autoApproveAll", False):
            interval = 400
        elif self.approvals or self.active_drawer:
            interval = 900
        else:
            interval = 1800
        self.root.after(interval, self._schedule_poll_loop)

    def run(self) -> None:
        self._tick_dock(force=True)
        self._trigger_poll_now()
        self.show_toast("桌面灵动岛已就绪（点「贴底」可切换贴顶/悬浮）", "ok", 3.2)
        self.root.after(25, self._drain_ui_queue)
        self.root.after(180, self._schedule_loops)
        self.root.after(1200, self._schedule_poll_loop)
        self.root.after(4500, self._schedule_update_check_loop)
        try:
            self.root.mainloop()
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._memory_studio is not None:
            try:
                self._memory_studio.win.destroy()
            except Exception:
                pass
            self._memory_studio = None
        if self._auto_mention:
            self._auto_mention.stop()
        if self._hotkey:
            self._hotkey.stop()
        if self._tray:
            self._tray.stop()
        self.client.close()
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass
