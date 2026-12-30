from __future__ import annotations

import threading
import time
import tkinter as tk
from ..auto_mention import ensure_gemini_task_mode
from ..subagent_helper import (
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
from ..win32_dock import focus_and_paste_into_gemini
from .dispatcher import ui_only


class SubagentsView:
    @ui_only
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
        except (OSError, ValueError) as exc:
            self.last_error = f"队列读取失败，保留上次数据 ({exc})"

    @ui_only
    def _inject_subagent_prompt(
        self,
        text: str,
        *,
        new_chat: bool,
        toast_ok: str,
        switch_task_mode: bool = False,
    ) -> None:
        hwnd = self.gemini_state.hwnd if self.gemini_state.found else None
        from ..win32_dock import resolve_toplevel_hwnd, set_clipboard_text
        owner = resolve_toplevel_hwnd(int(self.root.winfo_id()))
        if not hwnd:
            ok = set_clipboard_text(text, owner)
            self.show_toast("未检测到 Gemini，已复制到剪贴板" if ok else "复制失败", "warn", 3.4)
            return
        self.active_drawer = None
        self._render_popup(force=True)

        def _worker() -> None:
            ok = False
            msg = ""
            switched_task = False
            try:
                def prepare():
                    nonlocal switched_task
                    if not switch_task_mode:
                        return True
                    sw_ok, reason = ensure_gemini_task_mode(int(hwnd))
                    switched_task = sw_ok
                    return not new_chat or sw_ok or reason in ("task_not_found", "manual", "not_paired", "chat_pair_missing")
                ok, msg = focus_and_paste_into_gemini(
                    text, int(hwnd), owner_hwnd=owner, paste=True, new_chat=new_chat, use_clipboard=True, before_focus=prepare,
                )
            except Exception as exc:
                ok = False
                msg = str(exc)
            if ok:
                final_toast = (
                    f"已确认 Task 模式 · {toast_ok}" if switched_task else ("请手动检查 Task 模式 · " if switch_task_mode else "") + toast_ok
                )
                self._schedule(lambda m=final_toast: self.show_toast(m, "ok", 3.6))
            else:
                self._schedule(lambda m=msg: self.show_toast(f"填入失败：{m or '请先点击 Gemini 输入框再重试'}", "warn", 3.6))

        threading.Thread(target=_worker, name="bridge-desktop-subagent-fill", daemon=True).start()

    @ui_only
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
                self._sa_settings = set_subagent_settings(self.client.state_dir, {**patch, "revision": cfg.get("revision", "0")})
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
            title_var.trace_add("write", lambda *_: setattr(self, "_sa_add_title", title_var.get()))
            e_title = tk.Entry(form, textvariable=title_var, bg=p["surface"], fg=p["ink"], insertbackground=p["ink"], relief="solid", bd=1, font=("Microsoft YaHei UI", 8))
            e_title.pack(fill="x", pady=(0, 4))
            t_inst = tk.Text(form, height=3, bg=p["surface"], fg=p["ink"], insertbackground=p["ink"], relief="solid", bd=1, font=("Microsoft YaHei UI", 8), wrap="word")
            if self._sa_add_inst:
                t_inst.insert("1.0", self._sa_add_inst)
            def save_draft(_event):
                if t_inst.edit_modified():
                    self._sa_add_inst = t_inst.get("1.0", "end-1c")
                    t_inst.edit_modified(False)
            t_inst.edit_modified(False)
            t_inst.bind("<<Modified>>", save_draft)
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
                    try:
                        result = claim_subagent_task(self.client.state_dir, str(task_obj.get("id") or ""))
                    except (OSError, ValueError) as exc:
                        return self.show_toast(str(exc), "danger")
                    if not result["claimed"]:
                        return self.show_toast("任务已被认领或不可用", "warn")
                    task_obj = result["task"]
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
                    try:
                        delete_subagent_task(self.client.state_dir, task_id)
                    except (ValueError, OSError) as exc:
                        return self.show_toast(str(exc), "danger")
                    self._refresh_subagent_cache(force=True)
                    self._update_bar_visuals()
                    self._render_popup(force=True)

                if st == "pending":
                    self._make_btn(btns, f"⚡ 填入 {tm}", lambda fn=_fill_worker: fn(new_chat=False), tone="primary", padx=7, pady=1, font_size=8, bold=True).pack(side="left", padx=(0, 4))
                    self._make_btn(btns, "🚀 新对话派发", lambda fn=_fill_worker: fn(new_chat=True), padx=7, pady=1, font_size=8).pack(side="left", padx=(0, 4))
                elif st != "running":
                    self._make_btn(btns, f"✅ 交回 {fm} 验收", _fill_review, tone="ok", padx=7, pady=1, font_size=8, bold=True).pack(side="left", padx=(0, 4))
                self._make_btn(btns, "删除", _del_task, padx=6, pady=1, font_size=8).pack(side="right")

        foot = tk.Frame(parent, bg=p["surface"])
        foot.pack(fill="x", pady=(4, 0))
        self._make_btn(foot, "＋ 手动派单", lambda: (setattr(self, "_sa_adding", not self._sa_adding), self._render_popup(force=True)), tone="primary", padx=8, pady=2, font_size=8).pack(side="left", padx=(0, 5))
        if (counts.get("done", 0) + counts.get("failed", 0) + counts.get("cancelled", 0)) > 0:
            def _clear_done() -> None:
                try:
                    clear_finished_subagent_tasks(self.client.state_dir)
                except (ValueError, OSError) as exc:
                    return self.show_toast(str(exc), "danger")
                self._refresh_subagent_cache(force=True)
                self._update_bar_visuals()
                self._render_popup(force=True)
            self._make_btn(foot, "🧹 清理已完成", _clear_done, padx=8, pady=2, font_size=8).pack(side="right")
