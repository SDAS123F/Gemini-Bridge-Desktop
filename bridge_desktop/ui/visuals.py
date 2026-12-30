"""Desktop Island Visual Attach drawer (true visual relay for Gemini Desktop)."""
from __future__ import annotations

import os
import threading
import tkinter as tk
from typing import Any

from ..visual_helper import (
    set_visual_source, channel, clean_label,
    clear_visual_queue,
    groups, open_candidate, VisualFile, start_batch, finish_batch,
    mark_visual_attached,
    remove_visual_item,
)
from ..win32_dock import focus_and_paste_files_into_gemini, gemini_pid, resolve_toplevel_hwnd, PasteResult
from .dispatcher import ui_only


def _fmt_size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n} B"


class VisualsView:
    @ui_only
    def _begin_visual(self):
        self._visual_generation += 1
        self._visual_inflight = False
        self._visual_busy = True
        self._visual_cancel = threading.Event()
        self._render_popup(force=True)
        return self._visual_generation

    @ui_only
    def _end_visual(self, generation, message, tone):
        if self._closing or generation != self._visual_generation:
            return
        self._visual_busy = False
        self.show_toast(message, tone, 3.8)
        self._poll_visual(force=True)

    @ui_only
    def _visual_action(self, action, value=None):
        if self._closing or self._visual_busy:
            return
        root = self.client.state_dir
        generation = self._begin_visual()
        cancel = self._visual_cancel

        def worker():
            message, tone = "已更新视觉队列", "ok"
            try:
                if cancel.is_set():
                    return
                if action == "source":
                    set_visual_source(root, *value)
                    message = "已更新此连接的桌面提醒"
                elif action == "clear":
                    count = clear_visual_queue(root, value)["cleared"]
                    message = f"已清理 {count} 张，正在粘贴的图片将保留"
                elif action == "remove":
                    if not remove_visual_item(root, value)["removed"]:
                        message, tone = "图片正在使用或已移除", "warn"
                elif action == "confirm":
                    if not mark_visual_attached(root, [value])["updated"]:
                        message, tone = "记录已变化，请刷新", "warn"
                elif action == "open":
                    path = open_candidate(root, value)
                    if not cancel.is_set():
                        os.startfile(str(path))
                    message = "已请求打开图片"
            except Exception:
                message, tone = "图片或队列无法核验，请刷新后重试", "warn"
            finally:
                if cancel.is_set():
                    message, tone = "操作已停止，请核对最新状态", "warn"
                self._schedule(lambda: self._end_visual(generation, message, tone))

        threading.Thread(target=worker, name="visual-action", daemon=True).start()

    @ui_only
    def _paste_visual_items(self, items: list[dict[str, Any]], *, with_followup: bool = False) -> None:
        if self._visual_busy or self._closing:
            return
        files = tuple(VisualFile.from_item(i) for i in items)
        state_dir = self.client.state_dir
        owner = resolve_toplevel_hwnd(int(self.root.winfo_id()))
        hwnd = self.gemini_state.hwnd if self.gemini_state.found else 0
        pid = gemini_pid(hwnd)
        chat = self._auto_mention.get_current_chat_key() if self._auto_mention else ""
        if chat != self._visual_chat:
            self.show_toast("当前对话已变更，请重新选择", "warn")
            return
        connector = str(self.cfg.get("connectorName") or "Gemini Bridge")
        generation = self._begin_visual()
        cancel = self._visual_cancel

        def worker():
            outcome = PasteResult("failed", "图片已变更或正在处理，请重新选择")
            try:
                batch = start_batch(state_dir, files)
                try:
                    outcome = focus_and_paste_files_into_gemini(
                        batch, hwnd, pid=pid, owner_hwnd=owner, chat=chat, connector=connector, cancel=cancel,
                        follow_text=batch.prompt(connector) if with_followup else "")
                finally:
                    finish_batch(batch, outcome)
            except Exception:
                outcome = PasteResult("failed", "核验或状态更新失败，请检查附件后重试")
            finally:
                self._schedule(lambda: self._end_visual(
                    generation, outcome.message, "ok" if outcome.status == "paste_requested" else "warn"))

        threading.Thread(target=worker, name="visual-paste", daemon=True).start()

    @ui_only
    def _render_visuals_drawer(self, parent: tk.Frame) -> None:
        from ..win32_dock import get_work_area
        work = get_work_area()
        canvas = tk.Canvas(parent, bg=self.palette["surface"], highlightthickness=0)
        body = tk.Frame(canvas, bg=self.palette["surface"])
        canvas.create_window(0, 0, window=body, anchor="nw")
        self._visual_body(body)
        body.update_idletasks()
        width, height = body.winfo_reqwidth(), body.winfo_reqheight()
        max_width, max_height = max(1, work.width - 72), max(1, work.height - 152)
        canvas.configure(width=min(width, max_width), height=min(height, max_height),
                         scrollregion=(0, 0, width, height))
        if width > max_width:
            bar = tk.Scrollbar(parent, orient="horizontal", command=canvas.xview)
            bar.pack(side="bottom", fill="x")
            canvas.configure(xscrollcommand=bar.set)
        if height > max_height:
            bar = tk.Scrollbar(parent, command=canvas.yview)
            bar.pack(side="right", fill="y")
            canvas.configure(yscrollcommand=bar.set)
        canvas.pack(fill="both", expand=True)

    @ui_only
    def _visual_body(self, parent):
        p = self.palette
        items = list(getattr(self, "_visual_items", []) or [])
        chat = self._auto_mention.get_current_chat_key() if self._auto_mention else ""
        if chat != getattr(self, "_visual_chat", None):
            self._visual_chat, self._visual_group, self._visual_page = chat, None, 0
        keys, selected, items = groups(items, chat, self._visual_group)
        pending_items = [it for it in items if it.get("status") == "pending"]

        self._render_drawer_header(
            parent,
            "👁 真视觉回传（Visual Attach）",
            f"待回传 {len(pending_items)} / 共 {len(items)}",
        )

        if self._visual_error:
            tk.Label(parent, text=self._visual_error, fg=p["warn"], bg=p["surface"]).pack()
        if self._visual_busy:
            self._make_btn(parent, "正在核验图片 · 取消", self._visual_cancel.set).pack()
            return
        if keys:
            def choose(key):
                self._visual_group, self._visual_page = key, 0
                self._render_popup(force=True)
            picker = tk.Menubutton(parent, anchor="w", relief="raised", width=40)
            menu = tk.Menu(picker, tearoff=False)
            picker.configure(menu=menu, text="选择来源 / 对话 / 工作区 ▾")
            for key in keys:
                label = " · ".join(filter(None, (key[4], key[0], key[1] or "无编号", key[2], key[3])))
                label = clean_label(label, 135)
                menu.add_command(label=label, command=lambda k=key: choose(k))
                if selected == key:
                    picker.configure(text="▾ " + label)
            picker.pack(fill="x")
            if not selected:
                tk.Label(parent, text="无法唯一匹配当前对话，请先选择图片分组。").pack()
                return
        if not items:
            tk.Label(parent, text="暂无图片。读图或截图后，可在此选择来源。", bg=p["surface"], fg=p["ink"]).pack()
            return
        if selected[0] and channel(items[0]) == "unknown":
            host = items[0].get("channel")
            mode = "web" if host == "desktop" else "desktop"
            title = "该连接已开启桌面角标 · 关闭" if mode == "web" else "来源未标记或仅网页端 · 为此连接开启桌面角标"
            self._make_btn(parent, title, lambda: self._visual_action("source", (selected[0], mode)),
                           font_size=8, pady=2).pack(fill="x")

        # Keep all actions reachable even if the screen is smaller than one full card.
        from ..win32_dock import get_work_area
        work = get_work_area()
        per_page = max(1, min(4, (work.height - 220) // max(90, int(parent.winfo_fpixels("1i")))))
        pages = (len(items) + per_page - 1) // per_page
        page = self._visual_page = min(self._visual_page, pages - 1)
        def turn(delta):
            self._visual_page = (page + delta) % pages
            self._render_popup(force=True)
        nav = tk.Frame(parent, bg=p["surface"])
        nav.pack(fill="x")
        if pages > 1:
            self._make_btn(nav, "上一页", lambda: turn(-1), pady=1).pack(side="left")
            self._make_btn(nav, "下一页", lambda: turn(1), pady=1).pack(side="right")
        tk.Label(nav, text=f"第 {page + 1}/{pages} 页 · 请核对附件后手动发送",
                 fg=p["muted"], bg=p["surface"]).pack()
        quick = tk.Frame(parent, bg=p["surface"])
        quick.pack(fill="x", pady=(0, 6))
        latest = pending_items[:1] or items[:1]
        batch = pending_items[:4] or items[:4]
        self._make_btn(
            quick,
            "📎 贴最新图",
            lambda it=latest: self._paste_visual_items(it, with_followup=False),
            tone="primary",
            padx=8,
            pady=3,
            font_size=8,
            bold=True,
        ).pack(side="left", padx=(0, 4))
        self._make_btn(
            quick,
            "▶ 贴图 + 续跑草稿",
            lambda it=latest: self._paste_visual_items(it, with_followup=True),
            tone="ok",
            padx=8,
            pady=3,
            font_size=8,
            bold=True,
        ).pack(side="left", padx=(0, 4))
        if len(batch) > 1:
            self._make_btn(
                quick,
                f"📎 贴 {len(batch)} 张",
                lambda it=batch: self._paste_visual_items(it, with_followup=True),
                padx=7,
                pady=3,
                font_size=8,
            ).pack(side="left", padx=(0, 4))
        if items:
            def _clear_all():
                self._visual_action("clear", selected)

            self._make_btn(quick, "🧹 清空", _clear_all, padx=7, pady=3, font_size=8).pack(side="right")

        for it in items[page * per_page:(page + 1) * per_page]:
            iid = str(it.get("id") or "")
            is_pending = it.get("status") == "pending"
            card = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=5)
            card.pack(fill="x", pady=(0, 4))
            top = tk.Frame(card, bg=p["surface_alt"])
            top.pack(fill="x")
            kind = {"original": "原图", "optimized": "回传副本", "screenshot": "截图"}.get(it.get("sourceKind"), "图片")
            title_txt = f"{kind} · {clean_label(it.get('label') or it.get('filename') or '', 30)} ×{it.get('count', 1)}"
            tk.Label(
                top,
                text=title_txt,
                bg=p["surface_alt"],
                fg=p["ink"],
                font=("Microsoft YaHei UI", 8, "bold"),
                anchor="w",
            ).pack(side="left", fill="x", expand=True)
            badge_bg = p["warn_soft"] if is_pending else p["ok_soft"]
            badge_fg = p["warn"] if is_pending else p["ok"]
            tk.Label(
                top,
                text={"pending":"待贴图", "attaching":"处理中", "paste_requested":"请确认",
                      "partial":"请核对", "failed":"未贴入", "attached":"已确认"}[it["status"]],
                bg=badge_bg,
                fg=badge_fg,
                padx=5,
                pady=1,
                font=("Microsoft YaHei UI", 7, "bold"),
            ).pack(side="right")

            meta_txt = f"{_fmt_size(int(it.get('bytes') or 0))} · {str(it.get('path') or '')}"
            if len(meta_txt) > 68:
                meta_txt = meta_txt[:68] + "…"
            tk.Label(
                card,
                text=meta_txt,
                bg=p["surface_alt"],
                fg=p["muted"],
                font=("Microsoft YaHei UI", 7),
                anchor="w",
            ).pack(fill="x", pady=(1, 4))

            brow = tk.Frame(card, bg=p["surface_alt"])
            brow.pack(fill="x")
            self._make_btn(
                brow,
                "📎 贴入" if is_pending else "重新贴入",
                lambda obj=it: self._paste_visual_items([obj], with_followup=False),
                tone="primary" if is_pending else "ghost",
                padx=7,
                pady=1,
                font_size=8,
            ).pack(side="left", padx=(0, 4))
            self._make_btn(
                brow,
                "▶ 贴入并续跑",
                lambda obj=it: self._paste_visual_items([obj], with_followup=True),
                tone="ok" if is_pending else "ghost",
                padx=7,
                pady=1,
                font_size=8,
            ).pack(side="left", padx=(0, 4))
            self._make_btn(
                brow,
                "👁 查看",
                lambda obj=it: self._visual_action("open", VisualFile.from_item(obj)),
                padx=6,
                pady=1,
                font_size=8,
            ).pack(side="left")

            if it["status"] in ("paste_requested", "partial"):
                def confirm(key=iid):
                    self._visual_action("confirm", key)
                self._make_btn(brow, "确认已贴入", confirm, padx=4, font_size=8).pack(side="left")

            def _rm(x=iid) -> None:
                self._visual_action("remove", x)

            self._make_btn(brow, "移除", _rm, padx=6, pady=1, font_size=8).pack(side="right")
