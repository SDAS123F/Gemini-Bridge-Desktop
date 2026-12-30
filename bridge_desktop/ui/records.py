from __future__ import annotations

import threading
import tkinter as tk
from .records_window import RecordFilter, RecordPanel, RecordsWindow
from .dispatcher import ui_only


class RecordsView:
    def _init_records(self):
        self._record_windows = set()
        self._record_pages = {}
        self._records_rule = RecordFilter()
        self._record_panel = None
        self._records_pending = False

    @ui_only
    def _render_records_drawer(self, parent: tk.Frame) -> None:
        self._render_drawer_header(parent, "本机工具记录", "可独立监视多个分组")
        self._make_btn(parent, "👁 视觉历史", lambda: self.toggle_drawer("visuals"), pady=2).pack(fill="x")
        self._record_panel = RecordPanel(self, parent, self._records_rule)

    @ui_only
    def open_records_window(self, rule=None):
        window = RecordsWindow(self, rule or self._records_rule)
        self._record_windows.add(window)
        self.refresh_records()
        return window

    @ui_only
    def _record_queries(self):
        rules = {win.panel.rule for win in self._record_windows}
        if self.active_drawer == "records":
            rules.add(self._records_rule)
        return {r for r in rules if not r.field or r.value}

    @ui_only
    def _prune_record_pages(self):
        keep = self._record_queries()
        for rule in self._record_pages.keys() - keep:
            del self._record_pages[rule]

    @ui_only
    def _push_records(self, pages):
        self._record_pages.update(pages)
        self._prune_record_pages()
        if self.active_drawer == "records" and not self.approvals and self._record_panel:
            self._record_panel.refresh()
        for win in tuple(self._record_windows):
            win.panel.refresh()

    @ui_only
    def refresh_records(self):
        if self._poll_inflight:
            self._records_pending = True
        else:
            self._trigger_poll_now(force_records=True)

    @ui_only
    def _stop_call(self, call_id: str) -> None:
        def _worker() -> None:
            try:
                self.client.stop_call(call_id)
                self._schedule(lambda: (self.show_toast("已发送中止请求", "warn"), self._trigger_poll_now()))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"中止失败：{m}", "danger", 3.5))

        threading.Thread(target=_worker, daemon=True).start()

    @ui_only
    def _refresh_tunnel(self) -> None:
        def _worker() -> None:
            try:
                self.client.refresh_tunnel()
                self._schedule(lambda: self.show_toast("Tailscale 隧道已重新连接", "ok"))
            except Exception as exc:
                err_msg = str(exc)
                self._schedule(lambda m=err_msg: self.show_toast(f"隧道重连失败：{m}", "danger", 3.5))

        threading.Thread(target=_worker, daemon=True).start()
