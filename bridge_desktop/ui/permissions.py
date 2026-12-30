from __future__ import annotations

import threading
import tkinter as tk
from ..config import save_config
from .policy import DECISION_CHOICES, POLICY_LABELS, _loaded_plugin_keys, displayed_decision, resolve_project_policy_targets, restore_policy_lease
from .dispatcher import ui_only


class PermissionsView:
    @ui_only
    def _render_permissions_drawer(self, parent: tk.Frame) -> None:
        p = self.palette
        targets = resolve_project_policy_targets(self.dashboard, self.selected_project_id)
        scope = f" · 修改将应用到全部 {len(targets)} 个连接" if len(targets) > 1 else ""
        self._render_drawer_header(parent, "本机权限策略", f"项目：{self.selected_project_id or '未配置'}{scope}")

        # 仅修改本机 MCP 审批策略
        auto_on = bool(self.cfg.get("autoApproveAll", False))
        auto_bg = p["ok_soft"] if auto_on else p["surface_alt"]
        auto_card = tk.Frame(parent, bg=auto_bg, padx=9, pady=7)
        auto_card.pack(fill="x", pady=(0, 8))
        auto_top = tk.Frame(auto_card, bg=auto_bg)
        auto_top.pack(fill="x")
        title_txt = "⚡ 完全自动审批模式（本机策略生效中）" if auto_on else "⚡ 完全自动审批模式"
        if auto_on and any(not row["revision"] for row in targets):
            title_txt = "⚡ 自动审批 · 新连接尚未授权"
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
            text="仅对当前已配对连接与已登记工作区生效。关闭时恢复原策略，保留其他端的后续修改。",
            bg=auto_bg,
            fg=p["muted"],
            anchor="w",
            justify="left",
            wraplength=self.POPUP_WIDTH - 52,
            font=("Microsoft YaHei UI", 8),
        ).pack(fill="x", pady=(4, 0))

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

        pid = str(targets[0]["projectId"])
        plugins_map = {key for row in targets for key in row["policy"].get("plugins", {})}
        loaded_plugins = set(_loaded_plugin_keys(self.dashboard))
        has_command = bool(((self.dashboard or {}).get("capabilities") or {}).get("command"))

        visible_labels = [
            (key, label)
            for key, label in POLICY_LABELS
            if (key != "command" or has_command or "command" in policy_obj)
            and (not key.startswith("plugin:") or key.split(":", 1)[1] in loaded_plugins or key.split(":", 1)[1] in plugins_map)
        ]

        for key, label in visible_labels:
            cur_val = displayed_decision(targets, key)
            if cur_val is None:
                label += " · 各连接不同"
            row = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=4)
            row.pack(fill="x", pady=(0, 3))
            tk.Label(
                row,
                text=label,
                bg=p["surface_alt"],
                fg=p["ink"],
                font=("Microsoft YaHei UI", 9),
            ).pack(side="left")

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

    @ui_only
    def _set_auto_approve_mode(self, enabled: bool) -> None:
        if self._policy_busy and enabled:
            return
        self._apply_bulk_policy("allow" if enabled else "restore",
                                toast_ok="已开启本机自动审批" if enabled else "已关闭自动审批，保留其他端的修改")

    @ui_only
    def _reset_policies_to_ask(self) -> None:
        self.cfg["autoApproveAll"] = False
        save_config(self.cfg, self.config_dir)
        self._apply_bulk_policy("ask", keep_read_allow=True, toast_ok="已恢复默认安全询问策略（只读保持允许）")

    @ui_only
    def _apply_bulk_policy(self, decision: str, *, keep_read_allow: bool = False, toast_ok: str = "策略已更新") -> None:
        dash = self.dashboard
        targets = resolve_project_policy_targets(dash)
        if decision == "allow" and not targets:
            self.show_toast("请先连接本机工作区", "warn")
            return
        self._policy_generation += 1
        generation = self._policy_generation
        self._policy_busy = True
        if decision != "allow":
            self.cfg["autoApproveAll"] = False
        plugins = _loaded_plugin_keys(dash)
        commands = bool(((dash or {}).get("capabilities") or {}).get("command"))

        def _worker():
            error = ""
            with self._policy_lock:
                leases = list(self.cfg.get("autoPolicyLease") or [])
                try:
                    if decision == "restore":
                        restore_policy_lease(self.client, leases)
                        leases.clear()
                    else:
                        for row in targets:
                            if generation != self._policy_generation or self._closing:
                                break
                            policy = dict(row["policy"])
                            for key in ("read", "write", "delete", "push", "power"):
                                policy[key] = "allow" if keep_read_allow and key == "read" else decision
                            if commands:
                                policy["command"] = decision
                                if decision == "ask":
                                    policy["commandAllowPrefixes"] = []
                            policy["plugins"] = {key: decision for key in plugins}
                            policy["tasks"] = {key: decision for key in policy.get("tasks", {})}
                            saved = self.client.save_policy(row["projectId"], policy, row["revision"])
                            if decision == "allow":
                                leases.append({**row, "revision": saved["revision"]})
                        if decision == "ask":
                            leases.clear()
                except Exception as exc:
                    error = str(exc)
                    if decision == "allow":
                        try:
                            restore_policy_lease(self.client, leases)
                            leases.clear()
                        except Exception as rollback:
                            error += f"；恢复未完成：{rollback}"
                self.cfg["autoPolicyLease"] = leases
                self.cfg["autoApproveAll"] = bool(leases)
                save_config(self.cfg, self.config_dir)

            def done():
                if generation != self._policy_generation:
                    return
                self._policy_busy = False
                self.show_toast(error or toast_ok, "danger" if error else "ok")
                self._trigger_poll_now()
                self._render_popup(force=True)
            self._schedule(done)
        threading.Thread(target=_worker, daemon=True).start()


    @ui_only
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
