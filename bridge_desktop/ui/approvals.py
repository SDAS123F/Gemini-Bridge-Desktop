from __future__ import annotations

import threading
import tkinter as tk
from typing import Any
from .presentation import format_approval_risk
from .dispatcher import ui_only


class ApprovalsView:
    @ui_only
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

        if apr.get("operations"):
            import json
            box = tk.Text(parent, height=5, width=46, wrap="char")
            box.insert("1.0", "\n".join(f"{i}. {json.dumps(op, ensure_ascii=False)}"
                                      for i, op in enumerate(apr["operations"], 1)))
            box.configure(state="disabled")
            box.pack(fill="x")
        summary = str(apr.get("summary") or apr.get("impact") or "请求执行本机操作")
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

    @ui_only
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
