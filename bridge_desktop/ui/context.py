from __future__ import annotations

import tkinter as tk
from typing import Any
from ..config import save_config
from ..memory_store import (
    build_checkpoint_injection_prompt,
    build_memories_injection_prompt,
    list_checkpoints,
    list_memories,
    list_memory_projects,
)
from ..prompts import mention_prefix
from .presentation import compute_desktop_context_metrics, format_tokens_short
from .dispatcher import ui_only


class ContextView:
    @ui_only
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

    @ui_only
    def _set_context_limit(self, limit_val: int) -> None:
        self.cfg["contextLimitTokens"] = int(limit_val)
        save_config(self.cfg, self.config_dir)
        self._update_bar_visuals()
        self._render_popup(force=True)

    @ui_only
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

    @ui_only
    def _set_ctx_picker(self, mode: str | None) -> None:
        self._ctx_picker_mode = mode
        if mode == "save" and not self._ctx_save_project:
            mdir, _ = self._get_memory_dirs()
            projs = list_memory_projects(mdir)
            self._ctx_save_project = projs[0][0] if projs else (self.selected_project_id or "global")
            self._ctx_save_target_id = ""
        self._apply_native_styles()
        self._render_popup(force=True)

    @ui_only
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

    @ui_only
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
