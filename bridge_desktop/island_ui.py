"""Gemini Bridge Desktop — 随动吸附「桌面灵动岛」Tkinter + Win32 原生悬浮 UI。"""

from __future__ import annotations

import threading
import time
import tkinter as tk
from typing import Any
from . import __version__
from .auto_mention import AutoMentionWatcher
from .bridge_client import BridgeClient
from .config import bridge_state_dir, desktop_config_dir, load_config, save_config
from .memory_studio import MemoryStudioWindow
from .prompts import build_compact_prompt, mention_prefix
from .win32_dock import (
    GeminiWindowState,
    GlobalHotkeyListener,
    NativeTrayIcon,
    apply_floating_window_style,
    enable_high_dpi,
    focus_and_paste_into_gemini,
    resolve_toplevel_hwnd,
)
from .ui.dispatcher import Dispatcher
from .ui.presentation import (
    PALETTES,
    resolve_palette,
    format_approval_risk,
    summarize_tokens,
    format_tokens_short,
    compute_desktop_context_metrics,
)
from .ui.policy import (
    POLICY_LABELS,
    DECISION_CHOICES,
    _loaded_plugin_keys,
    _default_policy_payload,
    resolve_project_policy_targets,
    _policy_needs_auto_allow,
    auto_approve_pending_items,
    restore_policy_lease,
)
from .ui.island_bar import IslandBarView
from .ui.docking import DockingView
from .ui.polling import PollingView
from .ui.approvals import ApprovalsView
from .ui.context import ContextView
from .ui.records import RecordsView
from .ui.permissions import PermissionsView
from .ui.memory import MemoryView
from .ui.workspace import WorkspaceView
from .ui.subagents import SubagentsView
from .ui.visuals import VisualsView
from .ui.settings import SettingsView
from .ui.updates import UpdatesView


class DesktopIslandApp(
    IslandBarView,
    DockingView,
    PollingView,
    ApprovalsView,
    ContextView,
    RecordsView,
    PermissionsView,
    MemoryView,
    WorkspaceView,
    SubagentsView,
    VisualsView,
    SettingsView,
    UpdatesView,
):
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
        Dispatcher.require_main()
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
        self._dispatcher = Dispatcher()
        self._init_records()
        self._seen_approval_ids: set[str] = set()
        self._auto_approved_count: int = 0
        self._policy_generation = 0
        self._policy_busy = False
        self._policy_lock = threading.Lock()
        self.cfg["autoApproveAll"] = bool(self.cfg.get("autoPolicyLease"))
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
        self._visual_items: list[dict[str, Any]] = []
        self._visual_pending: int = 0
        self._visual_rev: str = ""
        self._visual_page = 0
        self._visual_chat = ""
        self._visual_group = None
        self._visual_generation = 0
        self._visual_inflight = False
        self._visual_checked = 0.0
        self._visual_error = ""
        self._visual_busy = False
        self._visual_cancel = threading.Event()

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
        if not self._closing:
            self._dispatcher.post(fn)

    def _drain_ui_queue(self) -> None:
        self._dispatcher.drain(lambda: self._closing)
        if not self._closing:
            self._dispatcher.later(self.root, 25, self._drain_ui_queue)

    def _own_hwnds(self) -> set[int]:
        out: set[int] = set()
        for win in (self.root, self.popup, *(monitor.win for monitor in self._record_windows)):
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

    def _apply_native_styles(self, *, showing=False) -> None:
        try:
            apply_floating_window_style(
                int(self.root.winfo_id()),
                no_activate=True,
                always_on_top=bool(self.cfg.get("alwaysOnTop", True)),
                dark_mode=bool(self.palette["dark"]),
                border_rgb=self.palette["border_rgb"],
            )
            # 抽屉打开时允许用户输入（连接名/路径/记忆搜索/项目库名），仅审批卡/Toast 时保持不抢焦点
            popup_needs_input = self.active_drawer in ("settings", "memory", "records") or (
                self.active_drawer == "context" and self._ctx_picker_mode is not None
            )
            apply_floating_window_style(
                int(self.popup.winfo_id()),
                no_activate=showing or bool(self.approvals) or not popup_needs_input,
                always_on_top=True,
                dark_mode=bool(self.palette["dark"]),
                border_rgb=self.palette["border_rgb"],
            )
        except Exception:
            pass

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
        owner = resolve_toplevel_hwnd(int(self.root.winfo_id()))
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
                paste=paste, owner_hwnd=owner,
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

    # --- 弹窗 / 审批卡 / 抽屉渲染 ---

    def _popup_signature(self) -> str:
        toast_active = time.time() < self._toast_until and bool(self._toast_text)
        if self.approvals:
            a = self.approvals[0]
            return f"apr:{a.get('id')}:{len(self.approvals)}:{int(toast_active)}:{self._toast_text}"
        if self.active_drawer:
            if self.active_drawer == "records":
                return f"drawer:records:{int(toast_active)}:{self._toast_text}"
            if self.active_drawer == "permissions":
                pols = (self.dashboard or {}).get("policies") or []
                links = sorted(c["id"] for c in (self.dashboard or {}).get("connections", []) if c.get("id"))
                revs = (links, [(x.get("projectId"), (x.get("policy") or {}).get("connectionId"),
                                 x.get("revision")) for x in pols])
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
            if self.active_drawer == "visuals":
                vsig = ",".join(f"{x.get('id')}:{x.get('status')}" for x in self._visual_items)
                chat = self._auto_mention.get_current_chat_key() if self._auto_mention else ""
                return f"drawer:vis:{self._visual_error}:{self._visual_rev}:{self._visual_page}:{self._visual_group}:{chat}:{self._visual_pending}:{vsig}:{int(toast_active)}:{self._toast_text}"
            if self.active_drawer == "settings":
                upd_sig = f"{int(self._update_checking)}:{int(self._update_applying)}:{self._update_info.get('latestVersion')}:{int(bool(self._update_info.get('hasUpdate')))}:{self._update_info.get('error')}"
                return f"drawer:settings:{upd_sig}:{getattr(self, '_loaded_revision', None)}:{int(toast_active)}:{self._toast_text}"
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

        self._record_panel = None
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
        elif self.active_drawer == "visuals":
            self._render_visuals_drawer(outer)
        elif self.active_drawer == "settings":
            self._render_settings_drawer(outer)

        self.popup.update_idletasks()
        self._reposition_popup()
        if not self.popup.winfo_viewable():
            self._apply_native_styles(showing=True)
            self.popup.deiconify()
        self._apply_native_styles()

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

    def _schedule_loops(self) -> None:
        if self._closing:
            return
        self._tick_dock()
        self._dispatcher.later(self.root, 60, self._schedule_loops)

    def _schedule_poll_loop(self) -> None:
        if self._closing:
            return
        self._trigger_poll_now()
        interval = 900 if self.approvals or self.active_drawer or self._record_windows else (3500 if self.manually_hidden else 1800)
        self._dispatcher.later(self.root, interval, self._schedule_poll_loop)

    def run(self) -> None:
        self._tick_dock(force=True)
        self._trigger_poll_now()
        self.show_toast("桌面灵动岛已就绪（点「贴底」可切换贴顶/悬浮）", "ok", 3.2)
        self._dispatcher.later(self.root, 25, self._drain_ui_queue)
        self._dispatcher.later(self.root, 180, self._schedule_loops)
        self._dispatcher.later(self.root, 1200, self._schedule_poll_loop)
        self._dispatcher.later(self.root, 4500, self._schedule_update_check_loop)
        try:
            self.root.mainloop()
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._visual_cancel.set()
        for monitor in tuple(self._record_windows):
            monitor.close()
        self._record_panel = None
        self._record_pages.clear()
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
