"""Main-thread island controls, layout measurement and visual updates."""
from __future__ import annotations

import tkinter as tk

from .dispatcher import ui_only
from ..win32_dock import get_work_area
from .presentation import compute_desktop_context_metrics, format_tokens_short


class IslandBarView:
    @ui_only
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

    @ui_only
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

        vis_btn = self._make_btn(
            mid,
            "👁 贴图",
            lambda: self.toggle_drawer("visuals"),
            tone="warn",
            padx=7,
            pady=3,
            bold=True,
        )
        # 仅在 visual_queue 有待回传图片（或当前展开抽屉）时显示，平时隐藏不占宽度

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
            "left": left, "mid": mid, "right": right,
            "dot": dot,
            "dot_id": dot_id,
            "status_lbl": status_lbl,
            "auto_mention_btn": auto_mention_btn,
            "ctx_btn": ctx_btn,
            "mem_btn": mem_btn,
            "ws_btn": ws_btn,
            "sa_btn": sa_btn,
            "vis_btn": vis_btn,
            "rec_btn": rec_btn,
            "perm_btn": perm_btn,
            "update_btn": update_btn,
            "set_btn": set_btn,
            "dock_btn": dock_btn,
        }

    # --- 拖拽自由微调 / 悬浮定位 ---

    @ui_only
    def _measure_bar_size(self) -> tuple[int, int]:
        try:
            self.root.update_idletasks()
            controls = self._bar_widgets
            limit = max(1, get_work_area().width - 16)
            mid = controls["mid"]
            required = 40 + sum(controls[k].winfo_reqwidth() for k in ("left", "mid", "right"))
            wrap = required > limit
            if wrap != getattr(mid, "_wrapped", False):
                mid.pack_forget()
                if wrap:
                    mid.pack(side="top", before=controls["left"], pady=(0, 3))
                else:
                    mid.pack(side="left", before=controls["right"], padx=(8, 4))
                mid._wrapped = wrap
                self.root.update_idletasks()
            w = min(limit, max(460, int(self.root.winfo_reqwidth())))
            h = max(38, int(self.root.winfo_reqheight()))
            return w, h
        except Exception:
            return self.BAR_WIDTH, self.BAR_HEIGHT

    @ui_only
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

        # 检测到 MCP 抓图待回传时，在子代理右侧亮起「👁 贴图 N」提醒胶囊；无待传且未展开时隐藏不占宽
        vis_btn = w.get("vis_btn")
        if vis_btn is not None:
            vis_n = int(getattr(self, "_visual_pending", 0) or 0)
            show_vis = vis_n > 0 or self.active_drawer == "visuals"
            if show_vis:
                v_active = self.active_drawer == "visuals"
                v_bg = p["accent_soft"] if v_active else p["warn_soft"]
                v_fg = p["accent"] if v_active else p["warn"]
                vis_btn.configure(text=f"👁 贴图 {vis_n}" if vis_n > 0 else "👁 贴图", bg=v_bg, fg=v_fg)
                vis_btn._gb_base_bg = v_bg  # type: ignore[attr-defined]
                if not vis_btn.winfo_manager():
                    vis_btn.pack(side="left", padx=(4, 0), after=w["sa_btn"])
            elif vis_btn.winfo_manager():
                vis_btn.pack_forget()

        # 高亮当前打开的抽屉按钮（上下文水位随负载变色；全自动模式未展开时以绿色胶囊提示）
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
