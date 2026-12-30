from __future__ import annotations

import os
import threading
import tkinter as tk
from ..memory_store import (
    CheckpointRecord,
    MemoryRecord,
    build_checkpoint_injection_prompt,
    build_memories_injection_prompt,
    list_checkpoints,
    list_memories,
    list_memory_projects,
)
from ..memory_studio import MemoryStudioWindow
from ..prompts import build_compact_prompt
from .dispatcher import ui_only


class MemoryView:
    @ui_only
    def _get_memory_dirs(self) -> tuple[str, str]:
        mi = (self.dashboard or {}).get("memoryInfo") or {}
        mdir = str(mi.get("memoryDir") or "")
        cdir = str(mi.get("checkpointDir") or "")
        if not mdir:
            mdir = str(os.path.join(os.path.expanduser("~"), ".gemini", "bridge_memory"))
        if not cdir:
            cdir = str(os.path.join(os.path.expanduser("~"), ".gemini", "bridge_checkpoints"))
        return mdir, cdir

    @ui_only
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
            from ..win32_dock import set_clipboard_text, resolve_toplevel_hwnd

            ok = set_clipboard_text(text, resolve_toplevel_hwnd(int(self.root.winfo_id())))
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

    @ui_only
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

    @ui_only
    def _switch_memory_drawer_tab(self, tab_id: str, mdir: str, cdir: str) -> None:
        self._mem_drawer_tab = tab_id
        self._populate_memory_drawer_list(mdir, cdir)

    @ui_only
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

    @ui_only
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

    @ui_only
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

    @ui_only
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

    @ui_only
    def _toggle_auto_memory(self, value: bool) -> None:
        def _worker() -> None:
            try:
                self.client.set_preferences(autoMemoryAnchor=value)
                self._schedule(lambda: (self.show_toast(f"自动防失忆已{'开启' if value else '关闭'}", "ok"), self._trigger_poll_now()))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"切换失败：{m}", "danger", 3.5))

        threading.Thread(target=_worker, daemon=True).start()

    @ui_only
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
