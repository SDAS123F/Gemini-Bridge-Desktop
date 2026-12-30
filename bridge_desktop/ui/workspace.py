from __future__ import annotations

import os
import threading
import tkinter as tk
from typing import Any
from ..prompts import build_workspace_kickoff_prompt
from .dispatcher import ui_only


class WorkspaceView:
    @staticmethod
    def _workspace_display_name(proj: dict[str, Any]) -> str:
        raw_path = str(proj.get("path") or "").strip().rstrip("\\/")
        if raw_path:
            base = os.path.basename(raw_path)
            if base:
                return base
        return str(proj.get("id") or "workspace")

    @ui_only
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

    @ui_only
    def _pick_and_add_workspace(self, path_var: tk.StringVar) -> None:
        from tkinter import filedialog

        picked = filedialog.askdirectory(parent=self.popup, title="选择要添加的本地工作区文件夹")
        if picked:
            path_var.set(os.path.normpath(picked))

    @ui_only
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

    @ui_only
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
