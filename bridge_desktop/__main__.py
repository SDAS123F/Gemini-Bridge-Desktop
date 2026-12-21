"""Gemini Bridge Desktop 命令行与单实例启动入口。"""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .island_ui import DesktopIslandApp
from .win32_dock import SingleInstanceMutex


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gemini-bridge-desktop",
        description="Gemini Bridge Desktop — 面向官方 Gemini Windows 桌面端的独立随动灵动岛伴侣",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--floating", action="store_true", help="以自由置顶悬浮模式启动（不自动贴合 Gemini 窗口）")
    parser.add_argument("--state-dir", default="", help="指定本机 Gemini Bridge 状态目录（默认自动识别）")
    parser.add_argument("--no-hooks", action="store_true", help="禁用系统托盘与全局快捷键（用于调试）")
    args = parser.parse_args(argv)

    mutex = SingleInstanceMutex()
    if not mutex.acquire():
        # 已在运行中时静默退出，避免出现双悬浮条
        return 0

    try:
        app = DesktopIslandApp(
            state_dir=args.state_dir or None,
            force_floating=bool(args.floating),
            enable_system_hooks=not args.no_hooks,
        )
        app.run()
        return 0
    finally:
        mutex.release()


if __name__ == "__main__":
    raise SystemExit(main())
