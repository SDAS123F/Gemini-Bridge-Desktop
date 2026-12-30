from __future__ import annotations

import os
import threading
import tkinter as tk
import webbrowser
from .. import __version__
from ..browser_helper import (
    browser_profile_dir,
    clear_isolated_browser_state,
    get_cursor_trace_enabled,
    get_isolated_browser_info,
    import_cookies_to_isolated_browser,
    open_isolated_browser,
    set_cursor_trace_enabled,
)
from ..config import save_config
from ..self_updater import RELEASES_PAGE_URL
from ..sound import play_chime_async
from .dispatcher import ui_only


class SettingsView:
    @ui_only
    def _render_settings_drawer(self, parent: tk.Frame) -> None:
        p = self.palette
        self._render_drawer_header(parent, f"桌面灵动岛设置 · v{__version__}", f"通道：{self.client.transport_mode}")

        # 1. 连接器名称
        r1 = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=7)
        r1.pack(fill="x", pady=(0, 6))
        tk.Label(r1, text="一键贴入的连接器名称", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 9, "bold")).pack(anchor="w")
        name_row = tk.Frame(r1, bg=p["surface_alt"])
        name_row.pack(fill="x", pady=(4, 0))
        name_var = tk.StringVar(value=str(self.cfg.get("connectorName", "Gemini Bridge")))
        ent = tk.Entry(
            name_row,
            textvariable=name_var,
            bg=p["input_bg"],
            fg=p["ink"],
            insertbackground=p["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=p["border"],
            font=("Microsoft YaHei UI", 9),
        )
        ent.pack(side="left", fill="x", expand=True, ipady=3, padx=(0, 6))

        def _save_name() -> None:
            self.cfg["connectorName"] = name_var.get().strip() or "Gemini Bridge"
            save_config(self.cfg, self.config_dir)
            self.show_toast(f"已保存连接名：{self.cfg['connectorName']}", "ok")

        self._make_btn(name_row, "保存", _save_name, tone="primary", padx=10, pady=3, font_size=9).pack(side="right")

        # 2. 停靠位置与主题
        r2 = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=7)
        r2.pack(fill="x", pady=(0, 6))
        pos_row = tk.Frame(r2, bg=p["surface_alt"])
        pos_row.pack(fill="x", pady=(0, 6))
        tk.Label(pos_row, text="停靠位置", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 9)).pack(side="left")
        for val, txt in (("floating", "全局常驻"), ("top", "贴顶"), ("bottom", "贴底")):
            active = self.cfg.get("dockPosition") == val
            self._make_btn(
                pos_row,
                txt,
                lambda v=val: self._set_dock_mode_from_settings(v),
                tone="primary" if active else "ghost",
                padx=8,
                pady=2,
                font_size=8,
            ).pack(side="right", padx=(4, 0))

        theme_row = tk.Frame(r2, bg=p["surface_alt"])
        theme_row.pack(fill="x")
        tk.Label(theme_row, text="外观主题", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 9)).pack(side="left")
        for val, txt in (("dark", "深色"), ("light", "浅色"), ("auto", "跟随系统")):
            active = self.cfg.get("theme") == val
            self._make_btn(
                theme_row,
                txt,
                lambda v=val: self._change_theme(v),
                tone="primary" if active else "ghost",
                padx=8,
                pady=2,
                font_size=8,
            ).pack(side="right", padx=(4, 0))

        # 3. 开关与提示音
        r3 = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=7)
        r3.pack(fill="x", pady=(0, 6))
        toggles = [
            ("完全自动审批模式（本机 MCP 全部免确认放行）", "autoApproveAll"),
            ("已激活对话自动添加 @（聚焦空框自动补挂，不碰剪贴板）", "autoMentionEnabled"),
            ("所有对话自动添加 @（含新对话，免点首轮 ⚡ 贴 @）", "autoMentionAllChats"),
            ("Gemini 切走时自动隐藏灵动岛", "autoHideWhenUnfocused"),
            ("点「⚡ 贴 @」直接写入 Gemini 输入框（不碰剪贴板）", "pasteDirectlyIntoGemini"),
            ("待审批时播放本机提示音", "soundEnabled"),
            ("后台任务完成时播放提示音提醒", "taskDoneSound"),
            ("启动与后台自动检查桌面端更新", "autoCheckUpdates"),
        ]
        for label, key in toggles:
            tr = tk.Frame(r3, bg=p["surface_alt"])
            tr.pack(fill="x", pady=2)
            tk.Label(tr, text=label, bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 9)).pack(side="left")
            cur = bool(self.cfg.get(key, key not in ("autoApproveAll", "autoMentionAllChats")))
            cmd = (lambda nxt=(not cur): self._set_auto_approve_mode(nxt)) if key == "autoApproveAll" else (lambda k=key, nxt=(not cur): self._set_cfg_and_rerender(k, nxt))
            self._make_btn(
                tr,
                "已开" if cur else "已关",
                cmd,
                tone="ok" if cur else "ghost",
                padx=8,
                pady=1,
                font_size=8,
            ).pack(side="right")

        vol_row = tk.Frame(r3, bg=p["surface_alt"])
        vol_row.pack(fill="x", pady=(6, 0))
        tk.Label(vol_row, text=f"提示音量 ({self.cfg.get('soundVolume', 80)}%)", bg=p["surface_alt"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="left")
        self._make_btn(
            vol_row,
            "试听完成",
            lambda: play_chime_async("done", int(self.cfg.get("soundVolume", 80))),
            padx=7,
            pady=1,
            font_size=8,
        ).pack(side="right", padx=(4, 0))
        self._make_btn(
            vol_row,
            "试听审批",
            lambda: play_chime_async("normal", int(self.cfg.get("soundVolume", 80))),
            padx=7,
            pady=1,
            font_size=8,
        ).pack(side="right", padx=(6, 0))
        scale = tk.Scale(
            vol_row,
            from_=0,
            to=100,
            orient="horizontal",
            showvalue=False,
            length=104,
            bg=p["surface_alt"],
            fg=p["ink"],
            troughcolor=p["border"],
            highlightthickness=0,
            bd=0,
            command=self._on_volume_change,
        )
        scale.set(int(self.cfg.get("soundVolume", 80)))
        scale.pack(side="right")

        # 4. 独立内置浏览器（网页操作提前登录 / 清理登录态）
        b_info = get_isolated_browser_info(self.client.state_dir)
        r_br = tk.Frame(parent, bg=p["surface_alt"], padx=8, pady=7)
        r_br.pack(fill="x", pady=(0, 6))
        b_top = tk.Frame(r_br, bg=p["surface_alt"])
        b_top.pack(fill="x")
        if b_info.get("hasLocalProfile") or b_info.get("hasSyncedCookies"):
            b_status = f"独立隔离环境 · 已存登录态（{b_info.get('sizeMB', 0.0)} MB）"
        elif b_info.get("exists"):
            b_status = f"独立隔离环境 · 已就绪（{b_info.get('sizeMB', 0.0)} MB）"
        else:
            b_status = "独立隔离环境 · 尚未打开（绝不碰日常浏览器）"
        tk.Label(b_top, text="🌐 内置浏览器（网页操作）", bg=p["surface_alt"], fg=p["ink"], font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")
        tk.Label(b_top, text=b_status, bg=p["surface_alt"], fg=p["muted"], font=("Microsoft YaHei UI", 8)).pack(side="right")

        b_btns = tk.Frame(r_br, bg=p["surface_alt"])
        b_btns.pack(fill="x", pady=(5, 0))
        self._make_btn(
            b_btns,
            "🌐 打开内置浏览器",
            self._open_isolated_browser_action,
            tone="primary",
            padx=8,
            pady=2,
            font_size=8,
            bold=True,
        ).pack(side="left", padx=(0, 5))
        self._make_btn(
            b_btns,
            "导入文件",
            self._import_cookies_action,
            padx=8,
            pady=2,
            font_size=8,
        ).pack(side="left", padx=(0, 5))
        self._make_btn(b_btns, "剪贴板", lambda: self._import_cookies_action(clipboard=True),
                       padx=5, pady=2, font_size=8).pack(side="left")
        self._make_btn(
            b_btns,
            "🧹 清理",
            self._clear_isolated_browser_action,
            padx=7,
            pady=2,
            font_size=8,
        ).pack(side="left", padx=(0, 5))
        cursor_on = getattr(self, "_cursor_enabled", True)
        self._make_btn(
            b_btns,
            "🖱 轨迹开" if cursor_on else "🖱 轨迹关",
            self._toggle_browser_cursor_trace,
            tone="ok" if cursor_on else "ghost",
            padx=7,
            pady=2,
            font_size=8,
        ).pack(side="left", padx=(0, 5))
        self._make_btn(
            b_btns,
            "📂 目录",
            self._open_browser_profile_dir,
            padx=7,
            pady=2,
            font_size=8,
        ).pack(side="right")

        # 5. 实时版本检查与一键更新卡片（仅绑定 SDAS123F/Gemini-Bridge-Desktop）
        has_upd = bool(self._update_info.get("hasUpdate"))
        upd_bg = p["warn_soft"] if has_upd else p["surface_alt"]
        r4 = tk.Frame(parent, bg=upd_bg, padx=8, pady=7)
        r4.pack(fill="x", pady=(0, 6))
        u_top = tk.Frame(r4, bg=upd_bg)
        u_top.pack(fill="x")
        if self._update_applying:
            u_txt = "正在下载并原地更新桌面灵动岛…"
            u_fg = p["accent"]
        elif self._update_checking:
            u_txt = "正在检查 GitHub 最新版本…"
            u_fg = p["muted"]
        elif has_upd:
            u_txt = f"⬆ 发现新版 v{self._update_info.get('latestVersion')}（当前 v{__version__}）"
            u_fg = p["warn"]
        elif self._update_info.get("error"):
            u_txt = f"检查更新失败：{str(self._update_info.get('error'))[:26]}"
            u_fg = p["danger"]
        elif self._update_info.get("latestVersion"):
            u_txt = f"已是最新版本 v{__version__}"
            u_fg = p["ok"]
        else:
            u_txt = f"当前版本 v{__version__}（桌面端独立更新）"
            u_fg = p["ink"]
        tk.Label(u_top, text=u_txt, bg=upd_bg, fg=u_fg, font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")

        u_btns = tk.Frame(r4, bg=upd_bg)
        u_btns.pack(fill="x", pady=(5, 0))
        self._make_btn(
            u_btns,
            "检查中…" if self._update_checking else "检查更新",
            lambda: self._check_update_async(force=True, notify_up_to_date=True),
            padx=8,
            pady=2,
            font_size=8,
        ).pack(side="left", padx=(0, 5))
        if has_upd and self._update_info.get("downloadUrl") and not self._update_applying:
            self._make_btn(
                u_btns,
                "⚡ 一键更新并重启",
                self._apply_update_async,
                tone="primary",
                padx=9,
                pady=2,
                font_size=8,
                bold=True,
            ).pack(side="left", padx=(0, 5))
        self._make_btn(
            u_btns,
            "Releases",
            lambda: webbrowser.open(str(self._update_info.get("releaseUrl") or RELEASES_PAGE_URL)),
            padx=8,
            pady=2,
            font_size=8,
        ).pack(side="right")

        foot = tk.Frame(parent, bg=p["surface"])
        foot.pack(fill="x", pady=(4, 0))
        tk.Label(
            foot,
            text=f"全局热键：{self.cfg.get('hotkeyLabel', 'Alt+Shift+G')} 一键贴 @  |  拖动左侧圆点可自由停靠",
            bg=p["surface"],
            fg=p["muted"],
            font=("Microsoft YaHei UI", 8),
        ).pack(side="left")
        self._make_btn(foot, "退出", self.shutdown, tone="danger", padx=8, pady=2, font_size=8).pack(side="right")

    @ui_only
    def _open_isolated_browser_action(self) -> None:
        state_dir = self.client.state_dir

        def _worker() -> None:
            try:
                open_isolated_browser(state_dir)
                self._schedule(lambda: (
                    self.show_toast("已打开独立内置浏览器，登录常用网站后 AI 操作网页自动免重登", "ok", 3.6),
                    self._render_popup(force=True) if self.active_drawer == "settings" else None,
                ))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"打开内置浏览器失败：{m}", "danger", 4.0))

        threading.Thread(target=_worker, name="bridge-desktop-open-browser", daemon=True).start()

    @ui_only
    def _import_cookies_action(self, *, clipboard=False) -> None:
        from tkinter import filedialog
        from pathlib import Path
        try:
            chosen = "" if clipboard else filedialog.askopenfilename(
                parent=self.root, title="选择 Cookies 文件", filetypes=[("Cookies", "*.json *.txt")])
            if not clipboard and not chosen:
                return
            clip = self.root.clipboard_get() if clipboard else ""
        except Exception:
            return self.show_toast("无法读取所选来源", "warn")

        def worker():
            try:
                from ..browser_helper import read_cookie_source
                text = read_cookie_source(Path(chosen) if chosen else None, clip)
                result = import_cookies_to_isolated_browser(self.client.state_dir, text)
                msg = f"已提交 {result['imported']} 条 Cookies，已过滤 Google 域名"
                self._schedule(lambda: (self.show_toast(msg, "ok"), self._trigger_poll_now()))
            except Exception as exc:
                self._schedule(lambda err=str(exc): self.show_toast(err, "danger"))
        threading.Thread(target=worker, daemon=True).start()

    @ui_only
    def _clear_isolated_browser_action(self) -> None:
        state_dir = self.client.state_dir

        def _worker() -> None:
            try:
                res = clear_isolated_browser_state(state_dir)
                locked = int(res.get("locked") or 0)
                if locked > 0:
                    msg = "已写入清理标记（部分文件正被打开的内置浏览器占用，关闭窗口后生效）"
                    tone = "warn"
                else:
                    msg = "已清理独立内置浏览器的 Cookies 与登录态（不影响日常浏览器）"
                    tone = "ok"
                self._schedule(lambda m=msg, t=tone: (
                    self.show_toast(m, t, 3.6),
                    self._render_popup(force=True) if self.active_drawer == "settings" else None,
                ))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"清理登录态失败：{m}", "danger", 3.8))

        threading.Thread(target=_worker, name="bridge-desktop-clear-browser", daemon=True).start()

    @ui_only
    def _toggle_browser_cursor_trace(self) -> None:
        try:
            target = not get_cursor_trace_enabled(self.client.state_dir)
            set_cursor_trace_enabled(self.client.state_dir, target)
            self._cursor_enabled = target
            msg = "已开启内置浏览器 AI 鼠标轨迹与点击波纹（实时生效）" if target else "已关闭内置浏览器 AI 鼠标轨迹（实时生效）"
            self.show_toast(msg, "ok", 3.0)
        except Exception as exc:
            self.show_toast(f"切换鼠标轨迹失败：{exc}", "danger", 3.6)
        if self.active_drawer == "settings":
            self._render_popup(force=True)

    @ui_only
    def _open_browser_profile_dir(self) -> None:
        pdir = browser_profile_dir(self.client.state_dir)
        pdir.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(pdir))  # type: ignore[attr-defined]
            self.show_toast("已打开内置浏览器隔离目录", "ok")
        except Exception as exc:
            self.show_toast(f"打开目录失败：{exc}", "danger", 3.2)
