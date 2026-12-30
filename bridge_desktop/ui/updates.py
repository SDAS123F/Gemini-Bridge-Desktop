from __future__ import annotations

import threading
from .. import __version__
from ..config import desktop_config_dir
from ..self_updater import (
    apply_desktop_update,
    check_desktop_update,
    get_install_root,
    relaunch_desktop_island,
)
from .dispatcher import ui_only


class UpdatesView:
    @ui_only
    def _check_update_async(self, *, force: bool = False, notify_up_to_date: bool = False) -> None:
        if self._update_checking or self._update_applying or self._closing:
            return
        self._update_checking = True
        if self.active_drawer == "settings":
            self._render_popup(force=True)
        cfg_root = self.config_dir or desktop_config_dir()

        def _worker() -> None:
            info = check_desktop_update(cfg_root, force=force)

            def _done() -> None:
                self._update_checking = False
                self._update_info = info
                self._update_bar_visuals()
                if info.get("hasUpdate"):
                    latest = str(info.get("latestVersion") or "")
                    if force or latest != self._update_notified_ver:
                        self._update_notified_ver = latest
                        self.show_toast(f"⬆ 发现桌面端新版 v{latest}，点顶栏胶囊即可更新", "warn", 4.2)
                elif info.get("error"):
                    if notify_up_to_date:
                        self.show_toast(f"检查更新失败：{info['error']}", "danger", 3.4)
                elif notify_up_to_date:
                    self.show_toast(f"当前已是最新版 v{__version__}", "ok", 2.4)
                if self.active_drawer == "settings":
                    self._render_popup(force=True)

            self._schedule(_done)

        threading.Thread(target=_worker, name="bridge-desktop-update-check", daemon=True).start()

    @ui_only
    def _apply_update_async(self) -> None:
        dl_url = str(self._update_info.get("downloadUrl") or "").strip()
        if not dl_url or self._update_applying:
            return
        self._update_applying = True
        self.show_toast("正在下载并更新桌面灵动岛，请稍候…", "ok", 8.0)
        if self.active_drawer == "settings":
            self._render_popup(force=True)
        install_root = get_install_root()

        def _worker() -> None:
            try:
                res = apply_desktop_update(install_root, dl_url)
                new_ver = str(res.get("version") or self._update_info.get("latestVersion") or "")

                def _restart() -> None:
                    self._update_applying = False
                    self.show_toast(f"✅ 已更新至 v{new_ver}，正在重启灵动岛…", "ok", 2.0)
                    if relaunch_desktop_island(install_root):
                        self._dispatcher.later(self.root, 450, self.shutdown)

                self._schedule(_restart)
            except Exception as exc:
                err_msg = str(exc)

                def _fail() -> None:
                    self._update_applying = False
                    self.show_toast(f"更新失败：{err_msg}", "danger", 4.5)
                    if self.active_drawer == "settings":
                        self._render_popup(force=True)

                self._schedule(_fail)

        threading.Thread(target=_worker, name="bridge-desktop-update-apply", daemon=True).start()

    @ui_only
    def _schedule_update_check_loop(self) -> None:
        if self._closing:
            return
        if self.cfg.get("autoCheckUpdates", True):
            self._check_update_async(force=False, notify_up_to_date=False)
        # 每 6 小时后台静默复查一次
        self._dispatcher.later(self.root, 6 * 3600 * 1000, self._schedule_update_check_loop)
