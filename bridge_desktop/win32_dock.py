"""Windows 原生窗口追踪、随动吸附、DWM 真圆角、剪贴板粘贴与系统托盘层。

严格零侵入设计：仅通过标准 Win32 只读窗口 API 追踪官方 Gemini.exe 几何与焦点，
绝不注入、Hook 或修改官方桌面端任何文件与内存。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
from pathlib import Path
import sys
import threading
import time
from typing import Callable

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    shell32 = ctypes.windll.shell32
    dwmapi = ctypes.windll.dwmapi
    gdi32 = ctypes.windll.gdi32
else:  # pragma: no cover
    user32 = kernel32 = shell32 = dwmapi = gdi32 = None

# Win32 常量
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000
WS_EX_APPWINDOW = 0x00040000

HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_FRAMECHANGED = 0x0020

SW_RESTORE = 9
GA_ROOT = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_ROUND = 2

SPI_GETWORKAREA = 48
CF_UNICODETEXT = 13
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040

MOD_ALT = 0x0001
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_USER = 0x0400
WM_TRAY = WM_USER + 42
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_COMMAND = 0x0111
WM_DESTROY = 0x0002

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002

TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
MF_STRING = 0x0000
MF_SEPARATOR = 0x0800

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_CONTROL = 0x11
VK_V = 0x56

if IS_WINDOWS:
    # 关键 64 位句柄 / 指针类型声明，防止指针截断
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                   ctypes.POINTER(wintypes.DWORD)]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = wintypes.HICON
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    gdi32.CreateRoundRectRgn.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int
    ]
    gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
    user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
    user32.SetWindowRgn.restype = ctypes.c_int
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = wintypes.SHORT
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


@dataclass(frozen=True)
class GeminiWindowState:
    found: bool
    hwnd: int = 0
    rect: Rect | None = None
    minimized: bool = False
    is_foreground: bool = False
    title: str = ""


def enable_high_dpi() -> None:
    """启用 Windows Per-Monitor DPI v2，确保高分屏下字体与圆角锐利清晰。"""
    if not IS_WINDOWS:
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def detect_windows_dark_mode() -> bool:
    """读取 Windows 应用浅/深色系统主题，默认浅色。"""
    if not IS_WINDOWS:
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(val) == 0
    except Exception:
        return False


def get_work_area() -> Rect:
    """返回主显示器去除任务栏后的可用工作区矩形。"""
    if not IS_WINDOWS:
        return Rect(0, 0, 1920, 1040)
    r = wintypes.RECT()
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0):
        return Rect(r.left, r.top, r.right, r.bottom)
    return Rect(0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1) - 48)


def _get_window_rect(hwnd: int) -> Rect | None:
    if not IS_WINDOWS or not hwnd:
        return None
    r = wintypes.RECT()
    # 优先取去除 Windows 11 隐形阴影边框后的真实视觉外框
    try:
        hr = dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(r),
            ctypes.sizeof(r),
        )
        if hr == 0 and r.right > r.left and r.bottom > r.top:
            return Rect(r.left, r.top, r.right, r.bottom)
    except Exception:
        pass
    if user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
        return Rect(r.left, r.top, r.right, r.bottom)
    return None


def _get_process_basename(pid: int) -> str:
    if not IS_WINDOWS or pid <= 0:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _get_window_title(hwnd: int) -> str:
    if not IS_WINDOWS or not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
    return buf.value


_CACHED_GEMINI_HWND: int = 0


def get_cursor_pos() -> tuple[int, int] | None:
    """获取当前物理屏幕鼠标坐标（避免高刷新率鼠标事件队列积压）。"""
    if not IS_WINDOWS:
        return None
    pt = wintypes.POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def resolve_toplevel_hwnd(hwnd: int) -> int:
    """将 Tk 的 winfo_id() 子句柄解析为真实的 Win32 顶层窗口句柄（GA_ROOT）。"""
    if not IS_WINDOWS or not hwnd:
        return int(hwnd or 0)
    try:
        top = int(user32.GetAncestor(wintypes.HWND(hwnd), GA_ROOT) or 0)
        return top if top else int(hwnd)
    except Exception:
        return int(hwnd)


def move_window_fast(hwnd: int, x: int, y: int) -> None:
    """直接通过 Win32 SetWindowPos 原生移动顶层窗口（零 Tk 重排，144Hz 丝滑拖动）。"""
    if not IS_WINDOWS or not hwnd:
        return
    top_hwnd = resolve_toplevel_hwnd(hwnd)
    try:
        user32.SetWindowPos(
            wintypes.HWND(top_hwnd),
            None,
            int(x),
            int(y),
            0,
            0,
            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
        )
    except Exception:
        pass


def find_gemini_desktop_window(own_hwnds: set[int] | None = None) -> GeminiWindowState:
    """查找官方 Gemini Windows 桌面端（Gemini.exe）主窗口几何与状态（带 HWND 快速路径）。"""
    global _CACHED_GEMINI_HWND
    if not IS_WINDOWS:
        return GeminiWindowState(found=False)

    skip = own_hwnds or set()
    own_pid = os.getpid()
    fg_hwnd = int(user32.GetForegroundWindow() or 0)

    # 快速路径：优先直接校验上次命中的 Gemini.exe 主窗口，避免高频 EnumWindows 枚举全机窗口
    if _CACHED_GEMINI_HWND and _CACHED_GEMINI_HWND not in skip:
        cached = wintypes.HWND(_CACHED_GEMINI_HWND)
        if user32.IsWindow(cached) and user32.IsWindowVisible(cached):
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(cached, ctypes.byref(pid))
            if int(pid.value) != own_pid and _get_process_basename(int(pid.value)) == "gemini.exe":
                minimized = bool(user32.IsIconic(cached))
                rect = _get_window_rect(_CACHED_GEMINI_HWND)
                is_fg = _CACHED_GEMINI_HWND == fg_hwnd
                # 若当前前台是另一个未知窗口且可能为多开 Gemini 窗口，检查前台进程名
                fg_is_other_gemini = False
                if not is_fg and fg_hwnd and fg_hwnd not in skip:
                    fg_pid = wintypes.DWORD(0)
                    user32.GetWindowThreadProcessId(wintypes.HWND(fg_hwnd), ctypes.byref(fg_pid))
                    if int(fg_pid.value) != own_pid and _get_process_basename(int(fg_pid.value)) == "gemini.exe":
                        fg_is_other_gemini = True
                if not fg_is_other_gemini and (minimized or (rect is not None and rect.width >= 320 and rect.height >= 220)):
                    return GeminiWindowState(
                        found=True,
                        hwnd=_CACHED_GEMINI_HWND,
                        rect=rect or Rect(0, 0, 0, 0),
                        minimized=minimized,
                        is_foreground=is_fg,
                        title=_get_window_title(_CACHED_GEMINI_HWND),
                    )
        _CACHED_GEMINI_HWND = 0

    candidates: list[tuple[int, int, Rect, bool, bool, str]] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd_val: int, _lparam: int) -> bool:
        hwnd_int = int(hwnd_val)
        if hwnd_int in skip:
            return True
        if not user32.IsWindowVisible(hwnd_val):
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd_val, ctypes.byref(pid))
        if int(pid.value) == own_pid:
            return True
        exe_name = _get_process_basename(int(pid.value))
        if exe_name != "gemini.exe":
            return True
        minimized = bool(user32.IsIconic(hwnd_val))
        rect = _get_window_rect(hwnd_int)
        if not minimized and (rect is None or rect.width < 320 or rect.height < 220):
            return True
        title = _get_window_title(hwnd_int)
        area = (rect.width * rect.height) if rect else 0
        is_fg = hwnd_int == fg_hwnd
        score = (10_000_000 if is_fg else 0) + (5_000_000 if "gemini" in title.lower() else 0) + area
        candidates.append((score, hwnd_int, rect or Rect(0, 0, 0, 0), minimized, is_fg, title))
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    if not candidates:
        return GeminiWindowState(found=False)

    candidates.sort(key=lambda item: item[0], reverse=True)
    _, hwnd_int, rect, minimized, is_fg, title = candidates[0]
    _CACHED_GEMINI_HWND = hwnd_int
    return GeminiWindowState(
        found=True,
        hwnd=hwnd_int,
        rect=rect,
        minimized=minimized,
        is_foreground=is_fg,
        title=title,
    )


def get_foreground_hwnd() -> int:
    if not IS_WINDOWS:
        return 0
    return int(user32.GetForegroundWindow() or 0)


def compute_dock_geometry(
    *,
    gemini_rect: Rect | None,
    work_area: Rect,
    island_width: int,
    island_height: int,
    dock_position: str = "bottom",
    offset_x: int = 0,
    offset_y: int = 10,
    floating_x: int | None = None,
    floating_y: int | None = None,
) -> tuple[int, int]:
    """纯函数计算桌面灵动岛的目标屏幕坐标，并钳制在可见工作区内。"""
    pad = 8
    max_x = max(work_area.left + pad, work_area.right - island_width - pad)
    max_y = max(work_area.top + pad, work_area.bottom - island_height - pad)

    if dock_position == "floating" or gemini_rect is None or gemini_rect.width <= 0:
        if floating_x is not None and floating_y is not None:
            raw_x, raw_y = int(floating_x), int(floating_y)
        else:
            # 默认停靠右下角舒适区
            raw_x = work_area.right - island_width - 24
            raw_y = work_area.bottom - island_height - 24
    elif dock_position == "top":
        raw_x = gemini_rect.left + (gemini_rect.width - island_width) // 2 + offset_x
        raw_y = gemini_rect.top + 42 + offset_y
    else:  # "bottom" — 贴合在 Gemini 桌面端底部正中
        raw_x = gemini_rect.left + (gemini_rect.width - island_width) // 2 + offset_x
        raw_y = gemini_rect.bottom - island_height - offset_y

    clamped_x = max(work_area.left + pad, min(max_x, raw_x))
    clamped_y = max(work_area.top + pad, min(max_y, raw_y))
    return int(clamped_x), int(clamped_y)


def should_island_be_visible(
    *,
    gemini: GeminiWindowState,
    dock_position: str,
    auto_hide_when_unfocused: bool,
    has_pending_approval: bool,
    drawer_open: bool,
    own_is_foreground: bool,
    manually_hidden: bool,
) -> bool:
    """判定灵动岛此刻是否应该显示（有待审批时始终强制弹出，切走时自动隐藏不串窗）。"""
    if has_pending_approval:
        return True
    if manually_hidden:
        return False
    if own_is_foreground:
        return True
    if not auto_hide_when_unfocused:
        if dock_position == "floating":
            return True
        return not (gemini.found and gemini.minimized)
    # 开启自动隐藏时，仅在 Gemini 桌面端处于前台且未最小化时显示（防止脱离桌面端浮在别的软件上）
    if not gemini.found or gemini.minimized:
        return False
    if gemini.is_foreground:
        return True
    return False


def apply_floating_window_style(
    hwnd: int,
    *,
    no_activate: bool = True,
    always_on_top: bool = True,
    dark_mode: bool = False,
    border_rgb: tuple[int, int, int] | None = None,
) -> None:
    """应用 Windows 11 原生圆角、无任务栏图标、可选无焦点置顶样式。"""
    if not IS_WINDOWS or not hwnd:
        return
    h = wintypes.HWND(resolve_toplevel_hwnd(hwnd))
    try:
        ex = int(user32.GetWindowLongW(h, GWL_EXSTYLE))
        ex = (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        if no_activate:
            ex |= WS_EX_NOACTIVATE
        else:
            ex &= ~WS_EX_NOACTIVATE
        user32.SetWindowLongW(h, GWL_EXSTYLE, ex)
        z_order = HWND_TOPMOST if always_on_top else HWND_NOTOPMOST
        user32.SetWindowPos(
            h,
            wintypes.HWND(z_order),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    except Exception:
        pass

    try:
        pref = wintypes.DWORD(DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(h, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass

    try:
        dm = wintypes.BOOL(1 if dark_mode else 0)
        dwmapi.DwmSetWindowAttribute(h, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dm), ctypes.sizeof(dm))
    except Exception:
        pass

    if border_rgb is not None:
        try:
            r, g, b = border_rgb
            # COLORREF 为 0x00BBGGRR
            colorref = wintypes.DWORD((b << 16) | (g << 8) | r)
            dwmapi.DwmSetWindowAttribute(h, DWMWA_BORDER_COLOR, ctypes.byref(colorref), ctypes.sizeof(colorref))
        except Exception:
            pass


INPUT_LOCK = threading.RLock()


def _single_input(busy):
    from functools import wraps

    def decorate(fn):
        @wraps(fn)
        def guarded(*args, **kwargs):
            if not INPUT_LOCK.acquire(blocking=False):
                return busy
            try:
                return fn(*args, **kwargs)
            finally:
                INPUT_LOCK.release()
        return guarded
    return decorate


def _window_pid(hwnd):
    if not IS_WINDOWS or not hwnd or not user32.IsWindow(wintypes.HWND(hwnd)):
        return 0
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value


def gemini_pid(hwnd):
    pid = _window_pid(hwnd)
    return pid if pid and _get_process_basename(pid) == "gemini.exe" else 0


def _sequence():
    return int(user32.GetClipboardSequenceNumber())


@_single_input(0)
def _put_clipboard(owner_hwnd, fmt, payload):
    """Return the sequence observed before releasing exclusive clipboard access."""
    if not IS_WINDOWS or not owner_hwnd or _window_pid(owner_hwnd) != os.getpid():
        return 0
    memory = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(payload))
    if not memory:
        return 0
    opened = transferred = False
    try:
        ptr = kernel32.GlobalLock(memory)
        if not ptr:
            return 0
        try:
            ctypes.memmove(ptr, payload, len(payload))
        finally:
            kernel32.GlobalUnlock(memory)
        for delay in (0, .01, .02, .04, .08, .16):
            if delay:
                time.sleep(delay)
            if user32.OpenClipboard(wintypes.HWND(owner_hwnd)):
                opened = True
                break
        if not opened or not user32.EmptyClipboard():
            return 0
        transferred = bool(user32.SetClipboardData(fmt, memory))
        return _sequence() if transferred else 0
    finally:
        try:
            if opened:
                user32.CloseClipboard()
        finally:
            if not transferred:
                kernel32.GlobalFree(memory)


def set_clipboard_text(text: str, owner_hwnd: int = 0) -> int:
    return _put_clipboard(owner_hwnd, CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))


class _DROPFILES(ctypes.Structure):
    _fields_ = [
        ("pFiles", wintypes.DWORD),
        ("pt_x", wintypes.LONG),
        ("pt_y", wintypes.LONG),
        ("fNC", wintypes.BOOL),
        ("fWide", wintypes.BOOL),
    ]


def set_clipboard_files(paths, owner_hwnd=0):
    if not 1 <= len(paths) <= 4 or any(not p or "\0" in p or not Path(p).is_absolute() for p in paths):
        return 0
    header = _DROPFILES()
    header.pFiles = ctypes.sizeof(header)
    header.fWide = True
    payload = bytes(header) + ("\0".join(paths) + "\0\0").encode("utf-16-le")
    return _put_clipboard(owner_hwnd, CF_HDROP, payload)


@dataclass(frozen=True)
class PasteResult:
    status: str
    message: str
    image_requested: bool = False
    draft_written: bool = False


@_single_input(PasteResult("failed", "其他输入操作正在进行"))
def focus_and_paste_files_into_gemini(batch, gemini_hwnd, *, owner_hwnd, pid, chat,
                                      connector, cancel, follow_text=""):
    from .auto_mention import WindowsUIAProbe

    hwnd = gemini_hwnd
    probe = WindowsUIAProbe()
    requested = False
    failed = PasteResult("failed", "窗口、对话或输入框已失焦，已中止")
    partial = PasteResult("partial", "已请求粘贴，请检查附件。续跑草稿未写入", True)

    def same_window():
        return not cancel.is_set() and pid and gemini_pid(hwnd) == pid

    def editor_ready():
        if not same_window() or not target_is_foreground(hwnd):
            return False
        snap = probe.probe(hwnd, connector)
        return (snap.available and snap.editor_found and snap.editor_focused
                and snap.chat_key == chat and same_window() and target_is_foreground(hwnd))

    try:
        batch.verify()
        if cancel.is_set():
            return failed
        if not hwnd or not chat:
            if not set_clipboard_files(batch.paths, owner_hwnd):
                return PasteResult("failed", "图片复制失败")
            return PasteResult("partial", "无法核对对话，已复制图片。请手动粘贴并确认")
        if not same_window() or not probe.init_thread():
            return failed
        first = probe.probe(hwnd, connector)
        if not first.available or not first.editor_found or first.chat_key != chat or not same_window():
            return failed
        h = wintypes.HWND(hwnd)
        if user32.IsIconic(h):
            user32.ShowWindow(h, SW_RESTORE)
        if not target_is_foreground(hwnd):
            user32.SetForegroundWindow(h)
            cancel.wait(.08)
        if _wait_modifiers_released() is False or not same_window() or not target_is_foreground(hwnd):
            return failed
        if not _send_key_chord([VK_SHIFT, VK_ESCAPE]):
            return failed
        if cancel.wait(.08) or not editor_ready():
            return failed
        batch.verify()
        if not same_window():
            return failed
        seq = set_clipboard_files(batch.paths, owner_hwnd)
        if not seq or not editor_ready():
            return failed
        if seq != _sequence() or cancel.is_set():
            return PasteResult("failed", "剪贴板变更或操作取消，未粘贴")
        requested = _send_ctrl_v()
        if not requested:
            return failed
        if follow_text:
            if not editor_ready() or _sequence() != seq or cancel.is_set():
                return partial
            if not _send_unicode_text(follow_text):
                return partial
        return PasteResult("paste_requested", f"已请求粘贴 {len(batch.paths)} 张图片，请核对附件并手动确认",
                           True, bool(follow_text))
    except Exception:
        return partial if requested else PasteResult("failed", "无法核验图片或窗口，未继续输入")
    finally:
        probe.close_thread()


def apply_round_region(hwnd: int, width: int, height: int, radius: int = 20) -> None:
    """为无标题栏 overrideredirect 顶层窗口裁剪真圆角区域（兼容 Win10/Win11）。"""
    if not IS_WINDOWS or not hwnd or width <= 0 or height <= 0:
        return
    top_hwnd = resolve_toplevel_hwnd(hwnd)
    try:
        r = max(2, min(radius, width // 2, height // 2))
        hrgn = gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1, r * 2, r * 2)
        if hrgn:
            # SetWindowRgn 成功后系统接管 hrgn 生命周期，不可 DeleteObject
            if not user32.SetWindowRgn(wintypes.HWND(top_hwnd), hrgn, True):
                gdi32.DeleteObject(hrgn)
    except Exception:
        pass


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


VK_SHIFT = 0x10
VK_MENU = 0x12
VK_ESCAPE = 0x1B
VK_O = 0x4F


def _wait_modifiers_released(timeout_sec: float = 0.25) -> bool:
    """若由全局快捷键 Alt+Shift+G 触发，等待修饰键抬起再发送组合键防止串键。"""
    if not IS_WINDOWS:
        return False
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        alt_down = bool(user32.GetAsyncKeyState(VK_MENU) & 0x8000)
        shift_down = bool(user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
        ctrl_down = bool(user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
        if not alt_down and not shift_down and not ctrl_down:
            return True
        time.sleep(0.015)
    return False


def _send_key_chord(vks: list[int]) -> bool:
    """使用标准 40 字节 64 位 INPUT 结构发送组合键（依次按下，逆序抬起）。"""
    if not IS_WINDOWS or not vks:
        return False
    events: list[tuple[int, int]] = [(vk, 0) for vk in vks] + [(vk, KEYEVENTF_KEYUP) for vk in reversed(vks)]
    arr = (_INPUT * len(events))()
    for idx, (vk, flags) in enumerate(events):
        arr[idx].type = INPUT_KEYBOARD
        arr[idx].union.ki.wVk = vk
        arr[idx].union.ki.dwFlags = flags
    sent = int(user32.SendInput(len(events), ctypes.byref(arr), ctypes.sizeof(_INPUT)))
    return sent == len(events)


def _send_ctrl_v() -> bool:
    return _send_key_chord([VK_CONTROL, VK_V])


def _send_unicode_text(text: str) -> bool:
    """直接通过 Win32 SendInput(KEYEVENTF_UNICODE) 键入短文本，不覆写系统剪贴板也不受输入法干扰。"""
    if not IS_WINDOWS or not text:
        return False
    raw = text.encode("utf-16-le")
    code_units = [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]
    if not code_units:
        return False
    arr = (_INPUT * (len(code_units) * 2))()
    idx = 0
    for unit in code_units:
        arr[idx].type = INPUT_KEYBOARD
        arr[idx].union.ki.wVk = 0
        arr[idx].union.ki.wScan = unit
        arr[idx].union.ki.dwFlags = KEYEVENTF_UNICODE
        idx += 1
        arr[idx].type = INPUT_KEYBOARD
        arr[idx].union.ki.wVk = 0
        arr[idx].union.ki.wScan = unit
        arr[idx].union.ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
        idx += 1
    sent = int(user32.SendInput(idx, ctypes.byref(arr), ctypes.sizeof(_INPUT)))
    return sent == idx


def target_is_foreground(hwnd: int) -> bool:
    return bool(hwnd and user32.IsWindow(wintypes.HWND(hwnd)) and get_foreground_hwnd() == hwnd)


@_single_input((False, "其他输入操作正在进行"))
def focus_and_paste_into_gemini(
    text: str,
    gemini_hwnd: int = 0,
    *,
    paste: bool = True,
    new_chat: bool = False,
    use_clipboard: bool = True,
    before_focus=None,
    owner_hwnd: int = 0,
) -> tuple[bool, str]:
    """将文本送入 Gemini 输入框（绝不自动按回车）。

    - use_clipboard=False（用于「⚡ 贴 @」等短前缀）：绝不写入系统剪贴板，
      直接用官方原生快捷键 Shift+Esc 聚焦输入框后以 KEYEVENTF_UNICODE 键入，保留用户原剪贴板。
    - use_clipboard=True（用于长提示词/记忆注入）：写入剪贴板并 Shift+Esc + Ctrl+V 贴入。
    """
    if use_clipboard:
        seq = set_clipboard_text(text, owner_hwnd)
        if not seq:
            return False, "写入系统剪贴板失败"
        if not paste or not IS_WINDOWS:
            return True, "已复制到剪贴板"
    else:
        if not IS_WINDOWS:
            return False, "当前系统不支持直接写入输入框"
        if not paste:
            return False, "请先在设置中开启「直接聚焦并输入到 Gemini.exe」"

    hwnd = gemini_hwnd
    if not hwnd or not user32.IsWindow(wintypes.HWND(hwnd)):
        st = find_gemini_desktop_window()
        hwnd = st.hwnd if st.found else 0
    if not hwnd:
        if use_clipboard:
            return False, "已复制到剪贴板（未检测到 Gemini 桌面端窗口）"
        return False, "未检测到 Gemini 桌面端窗口（未改动剪贴板）"

    try:
        h = wintypes.HWND(hwnd)
        if user32.IsIconic(h):
            user32.ShowWindow(h, SW_RESTORE)
        if int(user32.GetForegroundWindow() or 0) != hwnd:
            user32.SetForegroundWindow(h)
            time.sleep(0.08)
        else:
            time.sleep(0.03)
        if _wait_modifiers_released() is False:
            return False, "请松开修饰键"
        if new_chat:
            # 官方快捷键 Ctrl+Shift+O：新开对话
            if not target_is_foreground(hwnd) or not _send_key_chord([VK_CONTROL, VK_SHIFT, VK_O]):
                return False, "未能在目标窗口新建对话"
            time.sleep(0.45)
        if before_focus and target_is_foreground(hwnd):
            if not before_focus():
                return False, "未确认新对话或已失焦，草稿保留在剪贴板"
        # 官方快捷键 Shift+Esc：零点击直接聚焦 Gemini 输入框（Go to prompt box）
        if not target_is_foreground(hwnd) or not _send_key_chord([VK_SHIFT, VK_ESCAPE]):
            return False, "目标窗口已失焦，未填入"
        time.sleep(0.07)
        if not target_is_foreground(hwnd):
            return False, "目标窗口已失焦，未填入"
        if not use_clipboard:
            if _send_unicode_text(text):
                return True, "已新开对话并写入 Gemini（未改动剪贴板）" if new_chat else "已自动写入输入框（未改动剪贴板）"
            return False, "写入 Gemini 输入框失败（未改动剪贴板）"
        if seq != _sequence():
            return False, "剪贴板已改变，已中止"
        if _send_ctrl_v():
            return True, "已新开对话并贴入 Gemini" if new_chat else "已自动聚焦输入框并贴入 Gemini"
        return False, "已复制到剪贴板，请手动粘贴"
    except Exception:
        if use_clipboard:
            return False, "已复制到剪贴板，请手动粘贴"
        return False, "写入 Gemini 输入框失败（未改动剪贴板）"


class SingleInstanceMutex:
    """Windows 单实例命名互斥锁，避免重复打开多个悬浮条。"""

    def __init__(self, name: str = "Local\\GeminiBridgeDesktopCompanionMutex") -> None:
        self.name = name
        self._handle = None

    def acquire(self) -> bool:
        if not IS_WINDOWS:
            return True
        handle = kernel32.CreateMutexW(None, False, self.name)
        if not handle:
            return True
        last_err = kernel32.GetLastError()
        # ERROR_ALREADY_EXISTS = 183
        if last_err == 183:
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if IS_WINDOWS and self._handle:
            try:
                kernel32.ReleaseMutex(self._handle)
            except Exception:
                pass
            try:
                kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


class GlobalHotkeyListener:
    """后台线程监听全局快捷键 Alt+Shift+G（无需外部 keyboard 库）。"""

    HOTKEY_ID = 0xB1D6

    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self._on_trigger = on_trigger
        self._thread: threading.Thread | None = None
        self._tid: int = 0
        self._stop = threading.Event()

    def start(self) -> None:
        if not IS_WINDOWS or self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="bridge-desktop-hotkey", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if IS_WINDOWS and self._tid:
            try:
                user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        self._thread = None

    def _run(self) -> None:
        self._tid = int(kernel32.GetCurrentThreadId())
        # Alt + Shift + G (0x47)
        ok = user32.RegisterHotKey(None, self.HOTKEY_ID, MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, 0x47)
        if not ok:
            return
        msg = wintypes.MSG()
        try:
            while not self._stop.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                    try:
                        self._on_trigger()
                    except Exception:
                        pass
        finally:
            try:
                user32.UnregisterHotKey(None, self.HOTKEY_ID)
            except Exception:
                pass


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
    ]


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class NativeTrayIcon:
    """零依赖 Win32 原生系统托盘图标（左键切换显隐、右键快捷菜单）。"""

    CMD_TOGGLE = 1001
    CMD_PASTE_MENTION = 1002
    CMD_OPEN_MEMORY = 1003
    CMD_OPEN_SETTINGS = 1004
    CMD_QUIT = 1005

    def __init__(
        self,
        *,
        tooltip: str,
        on_toggle: Callable[[], None],
        on_paste_mention: Callable[[], None],
        on_open_memory: Callable[[], None],
        on_open_settings: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._tooltip = tooltip[:120]
        self._on_toggle = on_toggle
        self._on_paste_mention = on_paste_mention
        self._on_open_memory = on_open_memory
        self._on_open_settings = on_open_settings
        self._on_quit = on_quit
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._wndproc_ref = None

    def start(self) -> None:
        if not IS_WINDOWS or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="bridge-desktop-tray", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if IS_WINDOWS and self._hwnd:
            try:
                user32.PostMessageW(wintypes.HWND(self._hwnd), WM_DESTROY, 0, 0)
            except Exception:
                pass
        self._thread = None

    def _show_menu(self, hwnd: int) -> None:
        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            user32.AppendMenuW(hmenu, MF_STRING, self.CMD_TOGGLE, "显示 / 隐藏桌面灵动岛")
            user32.AppendMenuW(hmenu, MF_STRING, self.CMD_PASTE_MENTION, "一键贴入 @Gemini Bridge (Alt+Shift+G)")
            user32.AppendMenuW(hmenu, MF_STRING, self.CMD_OPEN_MEMORY, "打开本地记忆文件夹")
            user32.AppendMenuW(hmenu, MF_STRING, self.CMD_OPEN_SETTINGS, "打开桌面设置")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, self.CMD_QUIT, "退出桌面灵动岛")

            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(wintypes.HWND(hwnd))
            cmd = int(
                user32.TrackPopupMenu(
                    hmenu,
                    TPM_RIGHTBUTTON | TPM_RETURNCMD,
                    pt.x,
                    pt.y,
                    0,
                    wintypes.HWND(hwnd),
                    None,
                )
            )
            if cmd == self.CMD_TOGGLE:
                self._on_toggle()
            elif cmd == self.CMD_PASTE_MENTION:
                self._on_paste_mention()
            elif cmd == self.CMD_OPEN_MEMORY:
                self._on_open_memory()
            elif cmd == self.CMD_OPEN_SETTINGS:
                self._on_open_settings()
            elif cmd == self.CMD_QUIT:
                self._on_quit()
        finally:
            user32.DestroyMenu(hmenu)

    def _run(self) -> None:
        WNDPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t

        def _proc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAY:
                ev = int(lparam) & 0xFFFF
                if ev == WM_LBUTTONUP:
                    try:
                        self._on_toggle()
                    except Exception:
                        pass
                    return 0
                if ev == WM_RBUTTONUP:
                    try:
                        self._show_menu(int(hwnd))
                    except Exception:
                        pass
                    return 0
            elif msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = WNDPROC(_proc)
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"GeminiBridgeDesktopTray_{os.getpid()}"
        wc = _WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(self._wndproc_ref, ctypes.c_void_p).value
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(0, cls_name, cls_name, 0, 0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            return
        self._hwnd = int(hwnd)

        # 使用系统应用图标（IDI_APPLICATION = 32512）
        hicon = user32.LoadIconW(None, ctypes.c_void_p(32512))
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = hicon
        nid.szTip = self._tooltip
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            try:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            except Exception:
                pass
            try:
                user32.DestroyWindow(hwnd)
            except Exception:
                pass
            self._hwnd = 0
