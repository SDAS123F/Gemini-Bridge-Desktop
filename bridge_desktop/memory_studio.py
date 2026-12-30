"""可视化记忆管理台（独立大窗口）：浏览、筛选、多选打包注入、新建/编辑/删除记忆与检查点。"""

from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from .memory_store import (
    CheckpointRecord,
    KIND_META,
    MemoryRecord,
    VALID_KINDS,
    build_checkpoint_injection_prompt,
    build_memories_injection_prompt,
    delete_checkpoint_record,
    delete_memory_record,
    list_checkpoints,
    list_memories,
    list_memory_projects,
    read_checkpoint_body,
    save_memory_record,
)
from .win32_dock import resolve_toplevel_hwnd


class MemoryStudioWindow:
    """现代化双栏可视化记忆库窗口（支持多选注入、新对话一键注入与本地增删改查）。"""

    def __init__(
        self,
        master: tk.Misc,
        *,
        palette: dict[str, Any],
        get_dirs: Callable[[], tuple[str, str]],
        get_connector_name: Callable[[], str],
        on_inject: Callable[[str, str, bool], None],
        on_copy_only: Callable[[str, str], None],
        on_open_dir: Callable[[str], None],
        on_mutated: Callable[[], None],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        self.master = master
        self.palette = palette
        self.get_dirs = get_dirs
        self.get_connector_name = get_connector_name
        self.on_inject = on_inject
        self.on_copy_only = on_copy_only
        self.on_open_dir = on_open_dir
        self.on_mutated = on_mutated
        self._on_close_cb = on_close

        self.active_tab: str = "all"  # "all" | "pin" | "pitfall" | "asset" | "fact" | "checkpoints"
        self.active_project: str = "all"
        self.search_var = tk.StringVar(value="")
        self.project_var = tk.StringVar(value="全部项目")
        self._project_map: dict[str, str] = {"全部项目": "all"}

        self.memories: list[MemoryRecord] = []
        self.checkpoints: list[CheckpointRecord] = []
        self.selected_ids: set[str] = set()
        self.current_memory: MemoryRecord | None = None
        self.current_ckpt: CheckpointRecord | None = None
        self._creating_new: bool = False
        self._status_text_var = tk.StringVar(value="点击左侧条目预览或勾选多条，底部一键注入 Gemini 桌面端")

        self.win = tk.Toplevel(master)
        self.win.title("Gemini Bridge — 可视化记忆管理台")
        self.win.geometry("960x640")
        self.win.minsize(780, 520)
        self.win.configure(bg=palette["bg"])
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self._tab_btns: dict[str, tk.Label] = {}
        self._edit_kind_var = tk.StringVar(value="pin")
        self._edit_kind_btns: dict[str, tk.Label] = {}
        self._build_layout()
        self.reload()

    def hwnds(self) -> set[int]:
        out: set[int] = set()
        try:
            wid = int(self.win.winfo_id())
            if wid:
                out.add(wid)
                top = resolve_toplevel_hwnd(wid)
                if top:
                    out.add(top)
        except Exception:
            pass
        return out

    def bring_to_front(self) -> None:
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
            self.reload()
        except Exception:
            pass

    def close(self) -> None:
        try:
            if getattr(self, "_search_timer", None):
                self.win.after_cancel(self._search_timer)
            self.win.destroy()
        except Exception:
            pass
        if self._on_close_cb:
            self._on_close_cb()

    def _btn(
        self,
        parent: tk.Widget,
        text: str,
        command: Callable[[], None],
        *,
        tone: str = "ghost",
        padx: int = 10,
        pady: int = 4,
        font_size: int = 9,
        bold: bool = False,
    ) -> tk.Label:
        p = self.palette
        if tone == "primary":
            bg, fg, hov = p["accent"], "#FFFFFF", p["accent_hover"]
        elif tone == "ok":
            bg, fg, hov = p["ok_soft"], p["ok"], p["ok_soft"]
        elif tone == "warn":
            bg, fg, hov = p["warn_soft"], p["warn"], p["warn_soft"]
        elif tone == "danger":
            bg, fg, hov = p["danger_soft"], p["danger"], p["danger_soft"]
        else:
            bg, fg, hov = p["btn_bg"], p["ink"], p["btn_hover"]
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
        lbl._base_bg = bg  # type: ignore[attr-defined]
        lbl._hov_bg = hov  # type: ignore[attr-defined]
        lbl.bind("<Enter>", lambda _e: lbl.configure(bg=lbl._hov_bg))  # type: ignore[attr-defined]
        lbl.bind("<Leave>", lambda _e: lbl.configure(bg=lbl._base_bg))  # type: ignore[attr-defined]
        lbl.bind("<Button-1>", lambda _e: command())
        return lbl

    def _build_layout(self) -> None:
        p = self.palette

        # 顶栏：标题 + 搜索 + 全局按钮
        top = tk.Frame(self.win, bg=p["surface"], padx=14, pady=10)
        top.pack(fill="x")
        tk.Frame(self.win, bg=p["border"], height=1).pack(fill="x")

        title_row = tk.Frame(top, bg=p["surface"])
        title_row.pack(fill="x")
        tk.Label(
            title_row,
            text="🧠 可视化记忆管理台",
            bg=p["surface"],
            fg=p["ink"],
            font=("Microsoft YaHei UI", 12, "bold"),
        ).pack(side="left")
        self._stats_lbl = tk.Label(
            title_row,
            text="",
            bg=p["surface"],
            fg=p["muted"],
            font=("Microsoft YaHei UI", 9),
        )
        self._stats_lbl.pack(side="left", padx=(10, 0))

        self._btn(title_row, "↻ 刷新", self.reload, padx=9, pady=3).pack(side="right")
        self._btn(title_row, "📂 打开目录", lambda: self.on_open_dir("memory"), padx=9, pady=3).pack(side="right", padx=(0, 6))
        self._btn(title_row, "+ 新建记忆", self._start_new_memory, tone="primary", padx=10, pady=3, bold=True).pack(side="right", padx=(0, 6))

        # 筛选行：搜索框 + 类型标签 + 项目下拉
        flt = tk.Frame(top, bg=p["surface"])
        flt.pack(fill="x", pady=(10, 0))

        search_entry = tk.Entry(
            flt,
            textvariable=self.search_var,
            bg=p["input_bg"],
            fg=p["ink"],
            insertbackground=p["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=p["border"],
            highlightcolor=p["accent"],
            width=26,
            font=("Microsoft YaHei UI", 9),
        )
        search_entry.pack(side="left", ipady=4, padx=(0, 10))
        self._search_timer = None
        def schedule_search(*_):
            if self._search_timer:
                self.win.after_cancel(self._search_timer)
            self._search_timer = self.win.after(180, self._refresh_list_view)
        self.search_var.trace_add("write", schedule_search)

        tabs = [
            ("all", "全部记忆"),
            ("pin", "📌 置顶"),
            ("pitfall", "⚠ 避坑"),
            ("asset", "🎨 资产"),
            ("fact", "📝 事实"),
            ("checkpoints", "📦 检查点"),
        ]
        for tab_id, label in tabs:
            b = self._btn(flt, label, lambda t=tab_id: self._switch_tab(t), padx=8, pady=3, font_size=9)
            b.pack(side="left", padx=(0, 4))
            self._tab_btns[tab_id] = b

        self._proj_combo = ttk.Combobox(
            flt,
            textvariable=self.project_var,
            state="readonly",
            width=18,
            font=("Microsoft YaHei UI", 9),
        )
        self._proj_combo.pack(side="right")
        self._proj_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_project_selected())

        # 主体双栏
        body = tk.Frame(self.win, bg=p["bg"], padx=12, pady=10)
        body.pack(fill="both", expand=True)

        # 左栏：批量勾选栏 + 可滚动记忆卡片列表
        left_wrap = tk.Frame(body, bg=p["surface"], width=360, highlightthickness=1, highlightbackground=p["border"])
        left_wrap.pack(side="left", fill="y", padx=(0, 10))
        left_wrap.pack_propagate(False)

        sel_bar = tk.Frame(left_wrap, bg=p["surface_alt"], padx=8, pady=6)
        sel_bar.pack(fill="x")
        self._sel_lbl = tk.Label(sel_bar, text="已选 0 条", bg=p["surface_alt"], fg=p["muted"], font=("Microsoft YaHei UI", 8, "bold"))
        self._sel_lbl.pack(side="left")
        self._btn(sel_bar, "清空", self._clear_selection, padx=6, pady=1, font_size=8).pack(side="right")
        self._btn(sel_bar, "全选本页", self._select_all_visible, padx=6, pady=1, font_size=8).pack(side="right", padx=(0, 4))

        list_holder = tk.Frame(left_wrap, bg=p["surface"])
        list_holder.pack(fill="both", expand=True)
        self._canvas = tk.Canvas(list_holder, bg=p["surface"], highlightthickness=0)
        vscroll = tk.Scrollbar(list_holder, orient="vertical", command=self._canvas.yview)
        self._list_inner = tk.Frame(self._canvas, bg=p["surface"], padx=6, pady=6)
        self._list_win_id = self._canvas.create_window((0, 0), window=self._list_inner, anchor="nw")
        self._canvas.configure(yscrollcommand=vscroll.set)
        self._canvas.pack(side="left", fill="both", expand=True)
        vscroll.pack(side="right", fill="y")

        self._list_inner.bind("<Configure>", lambda _e: self._canvas.configure(scrollregion=self._canvas.bbox("all")))
        self._canvas.bind("<Configure>", lambda e: self._canvas.itemconfigure(self._list_win_id, width=e.width))
        self._canvas.bind("<Enter>", lambda _e: self.win.bind_all("<MouseWheel>", self._on_mousewheel))
        self._canvas.bind("<Leave>", lambda _e: self.win.unbind_all("<MouseWheel>"))

        # 右栏：详情 / 编辑器 + 底部一键注入栏
        right_wrap = tk.Frame(body, bg=p["surface"], highlightthickness=1, highlightbackground=p["border"])
        right_wrap.pack(side="left", fill="both", expand=True)

        self._detail_area = tk.Frame(right_wrap, bg=p["surface"], padx=14, pady=12)
        self._detail_area.pack(fill="both", expand=True)

        tk.Frame(right_wrap, bg=p["border"], height=1).pack(fill="x")
        action_bar = tk.Frame(right_wrap, bg=p["surface_alt"], padx=12, pady=9)
        action_bar.pack(fill="x")

        self._btn(
            action_bar,
            "🚀 新开对话并注入",
            lambda: self._do_inject(new_chat=True),
            tone="primary",
            padx=12,
            pady=5,
            font_size=9,
            bold=True,
        ).pack(side="left", padx=(0, 6))
        self._btn(
            action_bar,
            "⚡ 注入当前对话",
            lambda: self._do_inject(new_chat=False),
            tone="ok",
            padx=12,
            pady=5,
            font_size=9,
            bold=True,
        ).pack(side="left", padx=(0, 6))
        self._btn(
            action_bar,
            "📦 注入当前项目置顶包",
            self._inject_project_pins,
            padx=10,
            pady=5,
            font_size=9,
        ).pack(side="left", padx=(0, 6))
        self._btn(
            action_bar,
            "📋 仅复制",
            self._copy_current,
            padx=9,
            pady=5,
            font_size=9,
        ).pack(side="right")

        # 底部状态条
        status_bar = tk.Frame(self.win, bg=p["surface"], padx=14, pady=5)
        status_bar.pack(fill="x")
        tk.Label(
            status_bar,
            textvariable=self._status_text_var,
            bg=p["surface"],
            fg=p["muted"],
            anchor="w",
            font=("Microsoft YaHei UI", 8),
        ).pack(side="left", fill="x", expand=True)

    def _on_mousewheel(self, event) -> None:
        try:
            delta = int(-1 * (event.delta / 120))
            self._canvas.yview_scroll(delta, "units")
        except Exception:
            pass

    def _switch_tab(self, tab_id: str) -> None:
        self.active_tab = tab_id
        self._creating_new = False
        self._refresh_list_view()

    def _on_project_selected(self) -> None:
        label = self.project_var.get()
        self.active_project = self._project_map.get(label, "all")
        self._refresh_list_view()

    def _select_all_visible(self) -> None:
        if self.active_tab == "checkpoints":
            return
        for rec in self.memories:
            self.selected_ids.add(rec.id)
        self._refresh_list_view()

    def _clear_selection(self) -> None:
        self.selected_ids.clear()
        self._refresh_list_view()

    def reload(self) -> None:
        mdir, cdir = self.get_dirs()
        projects = list_memory_projects(mdir)
        all_mems = list_memories(mdir)
        all_ckpts = list_checkpoints(cdir)
        self._stats_lbl.configure(text=f"共 {len(all_mems)} 条长期记忆 · {len(all_ckpts)} 个检查点")

        self._project_map = {"全部项目": "all"}
        labels = ["全部项目"]
        for pname, cnt in projects:
            lbl = f"{pname} ({cnt})"
            self._project_map[lbl] = pname
            labels.append(lbl)
        self._proj_combo["values"] = labels
        if self.project_var.get() not in self._project_map:
            self.project_var.set("全部项目")
            self.active_project = "all"

        self._refresh_list_view()

    def _update_tab_styles(self) -> None:
        p = self.palette
        for tid, btn in self._tab_btns.items():
            active = tid == self.active_tab
            bg = p["accent_soft"] if active else p["btn_bg"]
            fg = p["accent"] if active else p["ink"]
            btn._base_bg = bg  # type: ignore[attr-defined]
            btn.configure(bg=bg, fg=fg, font=("Microsoft YaHei UI", 9, "bold" if active else "normal"))

    def _refresh_list_view(self) -> None:
        self._update_tab_styles()
        mdir, cdir = self.get_dirs()
        q = self.search_var.get().strip()

        for ch in self._list_inner.winfo_children():
            ch.destroy()

        p = self.palette
        if self.active_tab == "checkpoints":
            self.checkpoints = list_checkpoints(cdir, query=q)
            self._sel_lbl.configure(text=f"共 {len(self.checkpoints)} 个快照")
            if not self.checkpoints:
                tk.Label(self._list_inner, text="未找到匹配的检查点快照", bg=p["surface"], fg=p["muted"], pady=24, font=("Microsoft YaHei UI", 9)).pack()
                self.current_ckpt = None
                self._render_detail()
                return
            if not self.current_ckpt or not any(c.id == self.current_ckpt.id for c in self.checkpoints):
                self.current_ckpt = self.checkpoints[0]
            for ck in self.checkpoints:
                self._render_ckpt_card(ck)
        else:
            kind_filter = "" if self.active_tab == "all" else self.active_tab
            proj_filter = "" if self.active_project == "all" else self.active_project
            self.memories = list_memories(mdir, query=q, project=proj_filter, kind=kind_filter)
            self._sel_lbl.configure(text=f"已选 {len(self.selected_ids)} 条（当前 {len(self.memories)} 条）")
            if not self.memories:
                tk.Label(self._list_inner, text="没有匹配的记忆条目（可点右上角「+ 新建记忆」）", bg=p["surface"], fg=p["muted"], pady=24, font=("Microsoft YaHei UI", 9)).pack()
                if not self._creating_new:
                    self.current_memory = None
                self._render_detail()
                return
            if not self._creating_new:
                if not self.current_memory or not any(m.id == self.current_memory.id for m in self.memories):
                    self.current_memory = self.memories[0]
            for rec in self.memories:
                self._render_memory_card(rec)

        self._render_detail()

    def _render_memory_card(self, rec: MemoryRecord) -> None:
        p = self.palette
        is_cur = (not self._creating_new) and self.current_memory is not None and self.current_memory.id == rec.id
        is_sel = rec.id in self.selected_ids
        card_bg = p["accent_soft"] if is_cur else p["surface_alt"]

        card = tk.Frame(self._list_inner, bg=card_bg, padx=8, pady=6, cursor="hand2")
        card.pack(fill="x", pady=(0, 5))

        top = tk.Frame(card, bg=card_bg)
        top.pack(fill="x")

        chk_txt = "☑" if is_sel else "☐"
        chk = tk.Label(
            top,
            text=chk_txt,
            bg=card_bg,
            fg=p["accent"] if is_sel else p["muted"],
            font=("Microsoft YaHei UI", 10, "bold"),
            cursor="hand2",
        )
        chk.pack(side="left", padx=(0, 5))
        chk.bind("<Button-1>", lambda _e, mid=rec.id: self._toggle_select(mid))

        tone_key = rec.kind_tone
        badge_fg = p.get(tone_key, p["muted"])
        tk.Label(top, text=rec.kind_label, bg=card_bg, fg=badge_fg, font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")
        tk.Label(top, text=rec.project_display[:16], bg=card_bg, fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(6, 0))
        tk.Label(top, text=rec.updated_text, bg=card_bg, fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="right")

        title_lbl = tk.Label(
            card,
            text=rec.title,
            bg=card_bg,
            fg=p["ink"],
            anchor="w",
            justify="left",
            wraplength=310,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        title_lbl.pack(fill="x", pady=(3, 2))

        snip_lbl = tk.Label(
            card,
            text=rec.snippet,
            bg=card_bg,
            fg=p["muted"],
            anchor="w",
            justify="left",
            wraplength=310,
            font=("Microsoft YaHei UI", 8),
        )
        snip_lbl.pack(fill="x")

        for w in (card, top, title_lbl, snip_lbl):
            w.bind("<Button-1>", lambda _e, r=rec: self._select_memory_for_detail(r))

    def _render_ckpt_card(self, ck: CheckpointRecord) -> None:
        p = self.palette
        is_cur = self.current_ckpt is not None and self.current_ckpt.id == ck.id
        card_bg = p["accent_soft"] if is_cur else p["surface_alt"]
        card = tk.Frame(self._list_inner, bg=card_bg, padx=8, pady=6, cursor="hand2")
        card.pack(fill="x", pady=(0, 5))

        top = tk.Frame(card, bg=card_bg)
        top.pack(fill="x")
        tag = "🤖 自动快照" if ck.auto else "📦 手动检查点"
        tk.Label(top, text=tag, bg=card_bg, fg=p["accent"], font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")
        tk.Label(top, text=ck.created_at[:16], bg=card_bg, fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="right")

        title_lbl = tk.Label(
            card,
            text=ck.display_title,
            bg=card_bg,
            fg=p["ink"],
            anchor="w",
            justify="left",
            wraplength=310,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        title_lbl.pack(fill="x", pady=(3, 2))

        snip_lbl = tk.Label(
            card,
            text=(ck.preview or ck.id)[:90],
            bg=card_bg,
            fg=p["muted"],
            anchor="w",
            justify="left",
            wraplength=310,
            font=("Microsoft YaHei UI", 8),
        )
        snip_lbl.pack(fill="x")

        for w in (card, top, title_lbl, snip_lbl):
            w.bind("<Button-1>", lambda _e, c=ck: self._select_ckpt_for_detail(c))

    def _toggle_select(self, memory_id: str) -> None:
        if memory_id in self.selected_ids:
            self.selected_ids.remove(memory_id)
        else:
            self.selected_ids.add(memory_id)
        self._refresh_list_view()

    def _select_memory_for_detail(self, rec: MemoryRecord) -> None:
        self._creating_new = False
        self.current_memory = rec
        self._refresh_list_view()

    def _select_ckpt_for_detail(self, ck: CheckpointRecord) -> None:
        self.current_ckpt = ck
        self._refresh_list_view()

    def _start_new_memory(self) -> None:
        if self.active_tab == "checkpoints":
            self.active_tab = "all"
        self._creating_new = True
        self.current_memory = None
        self._refresh_list_view()

    def _render_detail(self) -> None:
        for ch in self._detail_area.winfo_children():
            ch.destroy()
        p = self.palette

        if self.active_tab == "checkpoints":
            ck = self.current_ckpt
            if ck is None:
                tk.Label(self._detail_area, text="请从左侧选择一个检查点快照", bg=p["surface"], fg=p["muted"], font=("Microsoft YaHei UI", 10)).pack(pady=40)
                return
            head = tk.Frame(self._detail_area, bg=p["surface"])
            head.pack(fill="x", pady=(0, 8))
            tk.Label(head, text=ck.display_title, bg=p["surface"], fg=p["ink"], font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")
            self._btn(head, "🗑 删除快照", lambda cid=ck.id: self._delete_ckpt(cid), tone="danger", padx=8, pady=2, font_size=8).pack(side="right")

            meta = f"ID: {ck.id}  |  时间: {ck.created_at}  |  字符数: {ck.chars}  |  工作区: {ck.workspace or '未记录'}"
            tk.Label(self._detail_area, text=meta, bg=p["surface"], fg=p["muted"], anchor="w", font=("Microsoft YaHei UI", 8)).pack(fill="x", pady=(0, 8))

            txt = tk.Text(
                self._detail_area,
                bg=p["input_bg"],
                fg=p["ink"],
                relief="flat",
                highlightthickness=1,
                highlightbackground=p["border"],
                wrap="word",
                padx=10,
                pady=8,
                font=("Microsoft YaHei UI", 9),
            )
            txt.insert("1.0", read_checkpoint_body(ck, max_chars=12000))
            txt.configure(state="disabled")
            txt.pack(fill="both", expand=True)
            return

        rec = None if self._creating_new else self.current_memory
        if rec is None and not self._creating_new:
            tk.Label(self._detail_area, text="请从左侧选择一条记忆，或点「+ 新建记忆」", bg=p["surface"], fg=p["muted"], font=("Microsoft YaHei UI", 10)).pack(pady=40)
            return

        head = tk.Frame(self._detail_area, bg=p["surface"])
        head.pack(fill="x", pady=(0, 8))
        mode_title = "✨ 新建长期记忆" if self._creating_new else f"编辑记忆 · {rec.id if rec else ''}"
        tk.Label(head, text=mode_title, bg=p["surface"], fg=p["ink"], font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")

        if rec is not None:
            self._btn(head, "🗑 删除", lambda mid=rec.id: self._delete_memory(mid), tone="danger", padx=9, pady=3, font_size=8).pack(side="right")
        self._btn(head, "💾 保存", self._save_current_form, tone="primary", padx=11, pady=3, font_size=9, bold=True).pack(side="right", padx=(0, 6))

        # 表单行 1：标题
        self._title_var = tk.StringVar(value=rec.title if rec else "")
        tk.Label(self._detail_area, text="标题", bg=p["surface"], fg=p["muted"], anchor="w", font=("Microsoft YaHei UI", 8)).pack(fill="x")
        tk.Entry(
            self._detail_area,
            textvariable=self._title_var,
            bg=p["input_bg"],
            fg=p["ink"],
            insertbackground=p["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=p["border"],
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(fill="x", ipady=4, pady=(2, 8))

        # 表单行 2：项目 + 类型
        meta_row = tk.Frame(self._detail_area, bg=p["surface"])
        meta_row.pack(fill="x", pady=(0, 8))
        default_proj = rec.project_display if rec else (self.active_project if self.active_project != "all" else "global")
        self._proj_edit_var = tk.StringVar(value=default_proj)
        tk.Label(meta_row, text="项目：", bg=p["surface"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="left")
        tk.Entry(
            meta_row,
            textvariable=self._proj_edit_var,
            bg=p["input_bg"],
            fg=p["ink"],
            insertbackground=p["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=p["border"],
            width=18,
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left", ipady=3, padx=(0, 12))

        self._edit_kind_var.set(rec.kind if rec else "pin")
        self._edit_kind_btns = {}
        for k in VALID_KINDS:
            b = self._btn(meta_row, KIND_META[k][0], lambda kv=k: self._set_edit_kind(kv), padx=7, pady=2, font_size=8)
            b.pack(side="left", padx=(0, 4))
            self._edit_kind_btns[k] = b
        self._refresh_edit_kind_btns()

        # 表单行 3：标签 + 关联路径
        self._tags_var = tk.StringVar(value=", ".join(rec.tags) if rec else "")
        tags_row = tk.Frame(self._detail_area, bg=p["surface"])
        tags_row.pack(fill="x", pady=(0, 8))
        tk.Label(tags_row, text="标签：", bg=p["surface"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="left")
        tk.Entry(
            tags_row,
            textvariable=self._tags_var,
            bg=p["input_bg"],
            fg=p["ink"],
            insertbackground=p["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=p["border"],
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left", fill="x", expand=True, ipady=3)

        # 表单行 4：正文
        tk.Label(self._detail_area, text="记忆正文（注入时将自动结构化发送给 Gemini）", bg=p["surface"], fg=p["muted"], anchor="w", font=("Microsoft YaHei UI", 8)).pack(fill="x")
        self._content_text = tk.Text(
            self._detail_area,
            bg=p["input_bg"],
            fg=p["ink"],
            insertbackground=p["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=p["border"],
            wrap="word",
            padx=10,
            pady=8,
            font=("Microsoft YaHei UI", 9),
        )
        if rec:
            self._content_text.insert("1.0", rec.content)
        self._content_text.pack(fill="both", expand=True, pady=(3, 0))

    def _set_edit_kind(self, kind_val: str) -> None:
        self._edit_kind_var.set(kind_val)
        self._refresh_edit_kind_btns()

    def _refresh_edit_kind_btns(self) -> None:
        p = self.palette
        cur = self._edit_kind_var.get()
        for k, b in self._edit_kind_btns.items():
            active = k == cur
            bg = p["accent_soft"] if active else p["btn_bg"]
            fg = p["accent"] if active else p["ink"]
            b._base_bg = bg  # type: ignore[attr-defined]
            b.configure(bg=bg, fg=fg, font=("Microsoft YaHei UI", 8, "bold" if active else "normal"))

    def _save_current_form(self) -> None:
        mdir, _ = self.get_dirs()
        try:
            saved = save_memory_record(
                mdir,
                title=self._title_var.get(),
                content=self._content_text.get("1.0", "end"),
                kind=self._edit_kind_var.get(),
                project_display=self._proj_edit_var.get(),
                tags=self._tags_var.get(),
                refs=self.current_memory.refs if (self.current_memory and not self._creating_new) else (),
                memory_id="" if self._creating_new else (self.current_memory.id if self.current_memory else ""),
            )
            self._creating_new = False
            self.current_memory = saved
            self._status_text_var.set(f"已保存记忆：{saved.title}")
            self.on_mutated()
            self.reload()
        except Exception as exc:
            self._status_text_var.set(f"保存失败：{exc}")

    def _delete_memory(self, memory_id: str) -> None:
        mdir, _ = self.get_dirs()
        if delete_memory_record(mdir, memory_id):
            self.selected_ids.discard(memory_id)
            if self.current_memory and self.current_memory.id == memory_id:
                self.current_memory = None
            self._status_text_var.set("已删除该条记忆")
            self.on_mutated()
            self.reload()

    def _delete_ckpt(self, ckpt_id: str) -> None:
        _, cdir = self.get_dirs()
        if delete_checkpoint_record(cdir, ckpt_id):
            if self.current_ckpt and self.current_ckpt.id == ckpt_id:
                self.current_ckpt = None
            self._status_text_var.set(f"已删除快照：{ckpt_id}")
            self.on_mutated()
            self.reload()

    def _build_selected_prompt(self) -> tuple[str, str] | None:
        conn_name = self.get_connector_name()
        if self.active_tab == "checkpoints":
            if not self.current_ckpt:
                self._status_text_var.set("请先选择一个检查点快照")
                return None
            return (
                build_checkpoint_injection_prompt(conn_name, self.current_ckpt),
                f"快照·{self.current_ckpt.display_title[:14]}",
            )

        mdir, _ = self.get_dirs()
        chosen: list[MemoryRecord] = []
        if self.selected_ids:
            all_mems = list_memories(mdir)
            by_id = {m.id: m for m in all_mems}
            chosen = [by_id[mid] for mid in self.selected_ids if mid in by_id]
        elif self.current_memory is not None:
            chosen = [self.current_memory]

        if not chosen:
            self._status_text_var.set("请先在左侧选择至少一条记忆")
            return None
        label = chosen[0].title[:16] if len(chosen) == 1 else f"{len(chosen)} 条记忆"
        return build_memories_injection_prompt(conn_name, chosen), label

    def _do_inject(self, *, new_chat: bool) -> None:
        built = self._build_selected_prompt()
        if not built:
            return
        prompt, label = built
        self._status_text_var.set(f"正在{'新开对话并' if new_chat else ''}注入「{label}」到 Gemini 桌面端…")
        self.on_inject(prompt, f"注入·{label}", new_chat)

    def _inject_project_pins(self) -> None:
        mdir, _ = self.get_dirs()
        proj = "" if self.active_project == "all" else self.active_project
        pins = list_memories(mdir, project=proj, kind="pin")
        if not pins:
            pins = list_memories(mdir, project=proj)[:8]
        if not pins:
            self._status_text_var.set("当前筛选下没有可注入的置顶记忆")
            return
        prompt = build_memories_injection_prompt(self.get_connector_name(), pins[:12])
        label = f"{proj or '全部'}置顶({len(pins[:12])}条)"
        self._status_text_var.set(f"正在新开对话并注入「{label}」…")
        self.on_inject(prompt, label, True)

    def _copy_current(self) -> None:
        built = self._build_selected_prompt()
        if not built:
            return
        prompt, label = built
        self.on_copy_only(prompt, label)
        self._status_text_var.set(f"已复制「{label}」到剪贴板")
