"""Main-thread drag handling, docking geometry and popup positioning."""
from __future__ import annotations

import time

from ..config import save_config
from ..win32_dock import (
    Rect, apply_round_region, compute_dock_geometry, find_gemini_desktop_window,
    get_cursor_pos, get_foreground_hwnd, get_work_area, move_window_fast,
    resolve_toplevel_hwnd, should_island_be_visible,
)
from .dispatcher import ui_only


class DockingView:
    @ui_only
    def _on_drag_start(self, event) -> None:
        cur = get_cursor_pos()
        sx, sy = cur if cur is not None else (int(event.x_root), int(event.y_root))
        wx, wy = int(self.root.winfo_x()), int(self.root.winfo_y())
        bw, bh = self._last_geometry[:2] if self._last_geometry else self._measure_bar_size()
        dock_pos = str(self.cfg.get("dockPosition", "bottom"))
        rect = self.gemini_state.rect if (self.gemini_state.found and not self.gemini_state.minimized) else None

        in_gemini = dock_pos in ("bottom", "top") and rect is not None and rect.width > bw + 16 and rect.height > bh + 48
        if in_gemini and rect is not None:
            min_x, max_x = rect.left + 8, rect.right - bw - 8
            min_y, max_y = rect.top + 36, rect.bottom - bh - 6
        else:
            work = get_work_area()
            min_x, max_x = work.left + 8, work.right - bw - 8
            min_y, max_y = work.top + 8, work.bottom - bh - 8

        popup_hwnd = 0
        popup_dx = 0
        popup_dy = 0
        if self._last_popup_sig != "none":
            try:
                if self.popup.winfo_viewable():
                    popup_hwnd = int(self.popup.winfo_id())
                    popup_dx = int(self.popup.winfo_x()) - wx
                    popup_dy = int(self.popup.winfo_y()) - wy
            except Exception:
                popup_hwnd = 0

        self._drag_state = {
            "sx": sx,
            "sy": sy,
            "wx": wx,
            "wy": wy,
            "nx": wx,
            "ny": wy,
            "bw": bw,
            "bh": bh,
            "min_x": min_x,
            "max_x": max(min_x, max_x),
            "min_y": min_y,
            "max_y": max(min_y, max_y),
            "in_gemini": in_gemini,
            "dock_pos": dock_pos,
            "rect": rect,
            "root_hwnd": resolve_toplevel_hwnd(int(self.root.winfo_id())),
            "popup_hwnd": resolve_toplevel_hwnd(popup_hwnd) if popup_hwnd else 0,
            "popup_dx": popup_dx,
            "popup_dy": popup_dy,
            "moved": False,
        }

    @ui_only
    def _on_drag_move(self, event) -> None:
        st = self._drag_state
        if not st:
            return
        cur = get_cursor_pos()
        cx, cy = cur if cur is not None else (int(event.x_root), int(event.y_root))
        dx = cx - st["sx"]
        dy = cy - st["sy"]
        if not st["moved"] and abs(dx) < 3 and abs(dy) < 3:
            return
        nx = max(st["min_x"], min(st["max_x"], st["wx"] + dx))
        ny = max(st["min_y"], min(st["max_y"], st["wy"] + dy))
        if st["moved"] and nx == st["nx"] and ny == st["ny"]:
            return
        st["moved"] = True
        st["nx"] = nx
        st["ny"] = ny
        # 直接走 Win32 SetWindowPos 原生位移动画，零 Tk 布局重算、零圆角重建
        move_window_fast(st["root_hwnd"], nx, ny)
        if st["popup_hwnd"]:
            move_window_fast(st["popup_hwnd"], nx + st["popup_dx"], ny + st["popup_dy"])

    @ui_only
    def _on_drag_end(self, _event) -> None:
        st = self._drag_state
        self._drag_state = None
        if not st or not st["moved"]:
            return
        nx, ny, bw, bh = st["nx"], st["ny"], st["bw"], st["bh"]
        rect = st["rect"]
        if st["in_gemini"] and rect is not None:
            base_x = rect.left + (rect.width - bw) // 2
            self.cfg["offsetX"] = int(nx - base_x)
            if st["dock_pos"] == "top":
                self.cfg["offsetY"] = int(ny - (rect.top + 42))
            else:
                self.cfg["offsetY"] = int((rect.bottom - bh) - ny)
        else:
            self.cfg["floatingX"] = int(nx)
            self.cfg["floatingY"] = int(ny)

        self.root.geometry(f"{bw}x{bh}+{nx}+{ny}")
        self._last_geometry = (bw, bh, nx, ny)
        self._reposition_popup()
        save_config(self.cfg, self.config_dir)
        self._update_bar_visuals()

    @ui_only
    def _on_drag_reset(self, _event) -> None:
        """双击左侧状态区：一键重置吸附偏移量，居中贴合 Gemini 桌面端。"""
        if self.cfg.get("dockPosition") == "floating":
            self.cfg["dockPosition"] = "bottom"
            self.cfg["autoHideWhenUnfocused"] = True
        self.cfg["offsetX"] = 0
        self.cfg["offsetY"] = 10
        save_config(self.cfg, self.config_dir)
        self._update_bar_visuals()
        self._tick_dock(force=True)
        self.show_toast("已居中归位至 Gemini 桌面端", "ok")

    @ui_only
    def _reposition_popup(self) -> None:
        if self._last_popup_sig == "none":
            return
        try:
            self.popup.update_idletasks()
            bw, bh = self._measure_bar_size()
            is_toast_only = not self.approvals and self.active_drawer is None
            if is_toast_only:
                pw = max(200, int(self.popup.winfo_reqwidth()))
            else:
                pw = max(int(bw * 0.78), int(self.popup.winfo_reqwidth()))
            ph = max(36, int(self.popup.winfo_reqheight()))
            work = get_work_area()
            if self.active_drawer == "visuals" and not self.approvals:
                pw = min(pw, max(1, work.width - 16))
                ph = min(ph, max(1, work.height - 16))
            if self._last_geometry is not None:
                bx, by = self._last_geometry[2], self._last_geometry[3]
            else:
                bx, by = self.root.winfo_x(), self.root.winfo_y()
            # 默认在灵动岛正上方居中弹出；若贴顶导致上方放不下则自动向下展开
            px = bx + (bw - pw) // 2
            py = by - ph - 8
            if py < work.top + 8:
                py = by + bh + 8
            px = max(work.left + 8, min(work.right - pw - 8, px))
            py = max(work.top + 8, min(work.bottom - ph - 8, py))
            self.popup.geometry(f"{pw}x{ph}+{int(px)}+{int(py)}")
            self.popup.update_idletasks()
            move_window_fast(int(self.popup.winfo_id()), int(px), int(py))
            apply_round_region(int(self.popup.winfo_id()), pw, ph, radius=14 if is_toast_only else 16)
        except Exception:
            pass

    @ui_only
    def _tick_dock(self, *, force: bool = False) -> None:
        if self._closing or self._drag_state is not None:
            return
        own = self._own_hwnds()
        fg = get_foreground_hwnd()
        own_fg = fg in own
        self.gemini_state = find_gemini_desktop_window(own_hwnds=own)

        # Toast 到期自动收起
        if self._toast_text and time.time() >= self._toast_until:
            self._toast_text = ""
            self._render_popup(force=False)

        want_visible = should_island_be_visible(
            gemini=self.gemini_state,
            dock_position=str(self.cfg.get("dockPosition", "bottom")),
            auto_hide_when_unfocused=bool(self.cfg.get("autoHideWhenUnfocused", True)),
            has_pending_approval=bool(self.approvals),
            drawer_open=self.active_drawer is not None,
            own_is_foreground=own_fg or ((not self.gemini_state.found) and time.time() < self._startup_grace_until),
            manually_hidden=self.manually_hidden,
        )

        if not want_visible:
            if self.active_drawer is not None:
                self.active_drawer = None
                self._last_popup_sig = "none"
                self._update_bar_visuals()
            if self._visible:
                self._visible = False
                self.popup.withdraw()
                self.root.withdraw()
            return

        work = get_work_area()
        # 有审批但 Gemini 不在前台/未打开时，临时停靠右下角确保必见
        effective_pos = str(self.cfg.get("dockPosition", "bottom"))
        target_rect: Rect | None = self.gemini_state.rect if (self.gemini_state.found and not self.gemini_state.minimized) else None
        if self.approvals and target_rect is None:
            effective_pos = "floating"

        bw, bh = self._measure_bar_size()
        x, y = compute_dock_geometry(
            gemini_rect=target_rect,
            work_area=work,
            island_width=bw,
            island_height=bh,
            dock_position=effective_pos,
            offset_x=int(self.cfg.get("offsetX", 0)),
            offset_y=int(self.cfg.get("offsetY", 10)),
            floating_x=self.cfg.get("floatingX"),
            floating_y=self.cfg.get("floatingY"),
        )
        geom = (bw, bh, x, y)

        if not self._visible:
            self.root.geometry(f"{geom[0]}x{geom[1]}+{geom[2]}+{geom[3]}")
            self._apply_native_styles(showing=True)
            self.root.deiconify()
            self.root.update_idletasks()
            self._apply_native_styles()
            move_window_fast(int(self.root.winfo_id()), geom[2], geom[3])
            apply_round_region(int(self.root.winfo_id()), geom[0], geom[1], radius=geom[1] // 2)
            self._visible = True
            self._last_geometry = geom
            if self._last_popup_sig != "none":
                self._reposition_popup()
                self.popup.deiconify()
                self._apply_native_styles()
        elif force or geom != self._last_geometry:
            size_changed = self._last_geometry is None or (geom[0], geom[1]) != (self._last_geometry[0], self._last_geometry[1])
            if size_changed:
                self.root.geometry(f"{geom[0]}x{geom[1]}+{geom[2]}+{geom[3]}")
                self.root.update_idletasks()
                apply_round_region(int(self.root.winfo_id()), geom[0], geom[1], radius=geom[1] // 2)
            # 无论是否 force，均走 Win32 SetWindowPos 立即原生到位，避免 Tk 延迟 geometry 被吞
            move_window_fast(int(self.root.winfo_id()), geom[2], geom[3])
            self._last_geometry = geom
            self._reposition_popup()

