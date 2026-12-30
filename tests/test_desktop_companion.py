"""Gemini Bridge Desktop 单元测试套件（配置 / 提示词 / 提示音 / 窗口吸附状态机 / 双通道客户端）。"""

from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

from bridge_desktop import __version__
from bridge_desktop.bridge_client import BridgeClient, BridgeClientError
from bridge_desktop.config import DEFAULT_CONFIG, load_config, sanitize_config, save_config
from bridge_desktop.island_ui import (
    auto_approve_pending_items,
    compute_desktop_context_metrics,
    format_approval_risk,
    resolve_palette,
    summarize_tokens,
)
from bridge_desktop.memory_store import (
    build_checkpoint_injection_prompt,
    build_memories_injection_prompt,
    delete_checkpoint_record,
    delete_memory_record,
    list_checkpoints,
    list_memories,
    list_memory_projects,
    save_memory_record,
)
from bridge_desktop.prompts import (
    build_compact_prompt,
    build_memory_recall_prompt,
    build_memory_save_prompt,
    build_resume_prompt,
    mention_prefix,
)
from bridge_desktop.sound import build_chime_wav, normalize_volume
from bridge_desktop.win32_dock import (
    GeminiWindowState,
    Rect,
    compute_dock_geometry,
    should_island_be_visible,
)


class TestConfig(unittest.TestCase):
    def test_load_save_roundtrip_and_sanitize(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(load_config(root)["connectorName"], DEFAULT_CONFIG["connectorName"])

            saved = save_config(
                {
                    "connectorName": "My Local MCP",
                    "dockPosition": "top",
                    "theme": "dark",
                    "soundVolume": 150,  # 应被钳制到 100
                    "offsetX": -9999,    # 应被钳制到 -600
                    "autoHideWhenUnfocused": False,
                },
                root,
            )
            self.assertEqual(saved["connectorName"], "My Local MCP")
            self.assertEqual(saved["dockPosition"], "top")
            self.assertEqual(saved["theme"], "dark")
            self.assertEqual(saved["soundVolume"], 100)
            self.assertEqual(saved["offsetX"], -1600)
            self.assertFalse(saved["autoHideWhenUnfocused"])

            reloaded = load_config(root)
            self.assertEqual(reloaded, saved)

    def test_corrupted_json_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config.json").write_text("{broken json", encoding="utf-8")
            self.assertEqual(load_config(root), DEFAULT_CONFIG)

    def test_invalid_enum_values_ignored(self):
        cfg = sanitize_config({"dockPosition": "sideways", "theme": "neon", "soundVolume": -10})
        self.assertEqual(cfg["dockPosition"], "bottom")
        self.assertEqual(cfg["theme"], "auto")
        self.assertEqual(cfg["soundVolume"], 0)


class TestPromptsAndSound(unittest.TestCase):
    def test_prompts_contain_clean_mention_prefix(self):
        self.assertEqual(mention_prefix("@@Gemini Bridge "), "@Gemini Bridge ")
        self.assertTrue(build_compact_prompt("Gemini Bridge").startswith("@Gemini Bridge "))
        self.assertIn("CKPT-01", build_resume_prompt("Gemini Bridge", "CKPT-01"))
        self.assertIn("machine_memory_save", build_memory_save_prompt("MyBridge"))
        self.assertIn("machine_memory_recall", build_memory_recall_prompt("MyBridge"))

    def test_chime_wav_header_and_volume(self):
        self.assertEqual(normalize_volume("abc"), 80)
        self.assertEqual(normalize_volume(120), 100)
        self.assertEqual(normalize_volume(-5), 0)
        wav = build_chime_wav("high", 75)
        self.assertTrue(wav.startswith(b"RIFF"))
        self.assertIn(b"WAVE", wav[:16])
        self.assertGreater(len(wav), 2000)


class TestDockLayoutAndVisibility(unittest.TestCase):
    def test_bottom_and_top_docking_centered_and_clamped(self):
        work = Rect(0, 0, 1920, 1040)
        gemini = Rect(200, 100, 1400, 900)
        x_b, y_b = compute_dock_geometry(
            gemini_rect=gemini,
            work_area=work,
            island_width=576,
            island_height=46,
            dock_position="bottom",
            offset_x=0,
            offset_y=10,
        )
        # 居中：200 + (1200 - 576)//2 = 512；贴底：900 - 46 - 10 = 844
        self.assertEqual((x_b, y_b), (512, 844))

        x_t, y_t = compute_dock_geometry(
            gemini_rect=gemini,
            work_area=work,
            island_width=576,
            island_height=46,
            dock_position="top",
            offset_x=0,
            offset_y=10,
        )
        self.assertEqual((x_t, y_t), (512, 152))

        # Gemini 窗口拖出左边界时应钳制在工作区内部（不丢失悬浮条）
        offscreen = Rect(-500, 100, 100, 1200)
        x_c, y_c = compute_dock_geometry(
            gemini_rect=offscreen,
            work_area=work,
            island_width=576,
            island_height=46,
            dock_position="bottom",
        )
        self.assertGreaterEqual(x_c, 8)
        self.assertLessEqual(y_c, 1040 - 46 - 8)

    def test_visibility_state_machine(self):
        fg_gemini = GeminiWindowState(found=True, hwnd=100, rect=Rect(0, 0, 1200, 800), minimized=False, is_foreground=True)
        bg_gemini = GeminiWindowState(found=True, hwnd=100, rect=Rect(0, 0, 1200, 800), minimized=False, is_foreground=False)
        min_gemini = GeminiWindowState(found=True, hwnd=100, rect=Rect(0, 0, 0, 0), minimized=True, is_foreground=False)

        # Gemini 前台 -> 显示
        self.assertTrue(
            should_island_be_visible(
                gemini=fg_gemini,
                dock_position="bottom",
                auto_hide_when_unfocused=True,
                has_pending_approval=False,
                drawer_open=False,
                own_is_foreground=False,
                manually_hidden=False,
            )
        )
        # Gemini 切后台且无审批 -> 自动隐藏
        self.assertFalse(
            should_island_be_visible(
                gemini=bg_gemini,
                dock_position="bottom",
                auto_hide_when_unfocused=True,
                has_pending_approval=False,
                drawer_open=False,
                own_is_foreground=False,
                manually_hidden=False,
            )
        )
        # 哪怕 Gemini 最小化且手动隐藏，只要来了待审批必须强制弹出！
        self.assertTrue(
            should_island_be_visible(
                gemini=min_gemini,
                dock_position="bottom",
                auto_hide_when_unfocused=True,
                has_pending_approval=True,
                drawer_open=False,
                own_is_foreground=False,
                manually_hidden=True,
            )
        )
        # 开启自动隐藏时，即使处于悬浮模式、Gemini 切后台也应自动隐藏，不串到别的软件上
        self.assertFalse(
            should_island_be_visible(
                gemini=bg_gemini,
                dock_position="floating",
                auto_hide_when_unfocused=True,
                has_pending_approval=False,
                drawer_open=False,
                own_is_foreground=False,
                manually_hidden=False,
            )
        )
        # 显式关闭自动隐藏的全局常驻悬浮模式 -> 即使 Gemini 在后台也常驻显示
        self.assertTrue(
            should_island_be_visible(
                gemini=bg_gemini,
                dock_position="floating",
                auto_hide_when_unfocused=False,
                has_pending_approval=False,
                drawer_open=False,
                own_is_foreground=False,
                manually_hidden=False,
            )
        )


class TestBridgeClientAndHelpers(unittest.TestCase):
    def test_inproc_mock_dispatch_client(self):
        seen: list[dict] = []

        def fake_dispatch(req, directory=None):
            seen.append(dict(req))
            op = req["op"]
            if op == "dashboard.get":
                return {"ok": True, "data": {"service": {"state": "ready"}, "projects": []}}
            if op == "approvals.decide":
                return {"ok": True, "data": {"id": req["id"], "decision": req["decision"]}}
            return {"ok": False, "error": {"code": "unsupported", "message": "bad op"}}

        client = BridgeClient(prefer_inproc=False)
        client._dispatch_fn = fake_dispatch
        self.assertEqual(client.transport_mode, "inproc")

        dash = client.get_dashboard()
        self.assertEqual(dash["service"]["state"], "ready")
        res = client.decide_approval("apr-1", "allow_once")
        self.assertEqual(res["decision"], "allow_once")

        # 测试完全自动审批批量放行（仅放行 pending 项）
        remaining, approved = auto_approve_pending_items(
            client,
            [
                {"id": "apr-2", "status": "pending", "summary": "写文件"},
                {"id": "apr-3", "status": "approved", "summary": "已处理"},
                {"id": "apr-4", "status": "pending", "summary": "跑命令"},
            ],
        )
        self.assertEqual(remaining, [])
        self.assertEqual([x["id"] for x in approved], ["apr-2", "apr-4"])

        with self.assertRaises(BridgeClientError):
            client.request("unknown.op")
        self.assertEqual(
            [x["op"] for x in seen],
            ["dashboard.get", "approvals.decide", "approvals.decide", "approvals.decide", "unknown.op"],
        )

    def test_ui_helpers(self):
        self.assertEqual(__version__, "0.1.5")
        self.assertEqual(resolve_palette("light")["dark"], False)
        self.assertEqual(resolve_palette("dark")["dark"], True)
        self.assertEqual(format_approval_risk({"action": "machine_write"})[1], "danger")
        self.assertEqual(format_approval_risk({"action": "read_file"})[1], "warn")
        self.assertEqual(summarize_tokens([{"estTokens": 1200}, {"estTokens": 300}]), "1.5K")
        self.assertEqual(summarize_tokens([{"est_tokens": 420}]), "420")
        cm = compute_desktop_context_metrics(
            [{"seq": 1, "estTokens": 50000}, {"seq": 2, "estTokens": 120000}],
            limit_tokens=256000,
            baseline_seq=0,
        )
        self.assertEqual(cm["toolCalls"], 2)
        self.assertEqual(cm["level"], "warn")
        cm_reset = compute_desktop_context_metrics(
            [{"seq": 1, "estTokens": 50000}, {"seq": 2, "estTokens": 120000}],
            limit_tokens=256000,
            baseline_seq=2,
        )
        self.assertEqual(cm_reset["toolCalls"], 0)
        self.assertEqual(cm_reset["level"], "ok")

    def test_win32_sendinput_struct_size_on_64bit(self):
        import ctypes
        from bridge_desktop.win32_dock import IS_WINDOWS, _INPUT

        if IS_WINDOWS and ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(_INPUT), 40, "64 位 Windows 上 INPUT 结构体必须为 40 字节，否则 SendInput 会静默失败")

    def test_move_window_fast_moves_real_tk_toplevel(self):
        import ctypes
        from ctypes import wintypes
        import tkinter as tk
        from bridge_desktop.win32_dock import (
            IS_WINDOWS,
            apply_floating_window_style,
            apply_round_region,
            move_window_fast,
            resolve_toplevel_hwnd,
        )

        if not IS_WINDOWS:
            return
        r = tk.Tk()
        try:
            r.overrideredirect(True)
            r.geometry("240x40+180+600")
            r.update()
            wid = int(r.winfo_id())
            top = resolve_toplevel_hwnd(wid)
            apply_floating_window_style(wid, no_activate=True, always_on_top=True)
            apply_round_region(wid, 240, 40, radius=20)
            # 模拟点击贴顶/贴底即时跳变：直接 SetWindowPos 必须立刻到位
            move_window_fast(wid, 260, 180)
            rc = wintypes.RECT()
            ctypes.windll.user32.GetWindowRect(top, ctypes.byref(rc))
            self.assertEqual((rc.left, rc.top), (260, 180))
        finally:
            r.destroy()

    def test_tk_ui_renders_all_drawers_and_approval_without_tcl_error(self):
        from bridge_desktop.island_ui import DesktopIslandApp

        with tempfile.TemporaryDirectory() as td:
            app = DesktopIslandApp(config_dir=Path(td), force_floating=True, enable_system_hooks=False)
            try:
                app.dashboard = {
                    "service": {"state": "ready"},
                    "projects": [{"id": "demo", "isDefault": True}],
                    "policies": [{"projectId": "demo", "revision": 1, "policy": {"read": "allow", "write": "ask", "plugins": {"machine_ops": "allow", "web": "allow"}}}],
                    "activeCalls": [{"id": "c1", "action": "machine_exec", "summary": "running test"}],
                    "memoryInfo": {"enabled": True, "memoryCount": 12, "checkpointCount": 3, "memoryDir": "D:\\mem", "latestCheckpointId": "CKPT-1"},
                }
                app.activities = [{"id": "a1", "action": "machine_read", "status": "succeeded", "summary": "ok", "estTokens": 120}]
                app.show_toast("测试提示", "ok", 2.0)
                for tab in ("context", "records", "permissions", "memory", "workspace", "subagent", "settings"):
                    app.active_drawer = tab
                    app._render_popup(force=True)
                app.active_drawer = "context"
                for pmode in ("resume", "save", "recall"):
                    app._set_ctx_picker(pmode)
                app._set_ctx_picker(None)
                app.active_drawer = "settings"
                app._update_info = {
                    "hasUpdate": True,
                    "latestVersion": "0.1.1",
                    "downloadUrl": "https://github.com/SDAS123F/Gemini-Bridge-Desktop/releases/download/v0.1.1/demo.zip",
                    "releaseUrl": "https://github.com/SDAS123F/Gemini-Bridge-Desktop/releases/tag/v0.1.1",
                }
                app._update_bar_visuals()
                self.assertTrue(bool(app._bar_widgets["update_btn"].winfo_manager()))
                app._render_popup(force=True)
                app.active_drawer = None
                app.approvals = [{
                    "id": "apr-1",
                    "action": "machine_write",
                    "impact": "high",
                    "summary": "覆写文件",
                    "targets": ["D:\\demo\\a.txt"],
                    "allowOptions": [{"decision": "allow_once", "label": "允许一次"}, {"decision": "allow_all", "label": "允许全部"}],
                }]
                app._render_popup(force=True)
                app.open_memory_studio()
                self.assertIsNotNone(app._memory_studio)
                app._memory_studio.win.update_idletasks()
            finally:
                app.shutdown()

    def test_memory_store_crud_checkpoints_and_injection_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            mdir = Path(td) / "mem"
            cdir = Path(td) / "ckpt"
            cdir.mkdir(parents=True, exist_ok=True)

            rec1 = save_memory_record(
                mdir,
                title="UI 图标资源规范",
                content="保持 2048px 透明通道，禁止覆盖原始矢量工程。",
                kind="pin",
                project_display="DemoProject",
                tags="ui,资产",
                refs=["D:\\DemoProject\\icon.png"],
            )
            rec2 = save_memory_record(
                mdir,
                title="不要删软链目录",
                content="缓存目录存在符号链接引用，严禁整删。",
                kind="pitfall",
                project_display="DemoProject",
            )
            self.assertEqual(len(list_memories(mdir)), 2)
            self.assertEqual(len(list_memories(mdir, query="软链")), 1)
            self.assertEqual(list_memory_projects(mdir), [("DemoProject", 2)])

            prompt = build_memories_injection_prompt("Gemini Bridge", [rec1, rec2])
            self.assertTrue(prompt.startswith("@Gemini Bridge "))
            self.assertIn("UI 图标资源规范", prompt)
            self.assertIn("不要删软链目录", prompt)

            self.assertTrue(delete_memory_record(mdir, rec2.id))
            self.assertEqual(len(list_memories(mdir)), 1)

            # 检查点读取、注入与删除
            ckpt_md = cdir / "CKPT-demo.md"
            ckpt_md.write_text("# 进度\n已完成核心界面开发，下一步打包测试。", encoding="utf-8")
            (cdir / "index.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "CKPT-demo",
                            "title": "界面开发阶段交接",
                            "workspace": "D:\\DemoProject",
                            "created_at": "2026-12-20 22:00:00",
                            "created_ts": 1797775200.0,
                            "chars": 24,
                            "path": str(ckpt_md),
                            "preview": "已完成核心界面开发",
                            "auto": False,
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            ckpts = list_checkpoints(cdir)
            self.assertEqual(len(ckpts), 1)
            ck_prompt = build_checkpoint_injection_prompt("Gemini Bridge", ckpts[0])
            self.assertIn("已完成核心界面开发", ck_prompt)
            self.assertTrue(delete_checkpoint_record(cdir, "CKPT-demo"))
            self.assertEqual(list_checkpoints(cdir), [])


class TestSelfUpdaterAndDoneChime(unittest.TestCase):
    def test_version_comparison_and_url_whitelist(self):
        from bridge_desktop.self_updater import _validate_download_url, compare_versions

        self.assertGreater(compare_versions("0.1.1", "0.1.0"), 0)
        self.assertGreater(compare_versions("0.1.0-plus.1", "0.1.0"), 0)
        self.assertLess(compare_versions("0.1.0-rc1", "0.1.0"), 0)
        self.assertEqual(compare_versions("v0.1.0", "0.1.0"), 0)

        _validate_download_url("https://github.com/SDAS123F/Gemini-Bridge-Desktop/releases/download/v0.1.1/pkg.zip")
        with self.assertRaises(ValueError):
            _validate_download_url("https://github.com/evil/repo/releases/download/v1.0/pkg.zip")
        with self.assertRaises(ValueError):
            _validate_download_url("https://github.com/SDAS123F/Gemini-Bridge-Desktop/releases/download/../evil.zip")

    def test_check_update_cache_and_apply_with_rollback_safety(self):
        import zipfile
        from bridge_desktop.self_updater import apply_desktop_update, check_desktop_update

        calls = {"n": 0}

        def fake_fetcher():
            calls["n"] += 1
            return {
                "tag_name": "v0.1.2",
                "name": "Gemini Bridge Desktop v0.1.2",
                "html_url": "https://github.com/SDAS123F/Gemini-Bridge-Desktop/releases/tag/v0.1.2",
                "body": "新增实时更新提醒按钮",
                "assets": [
                    {
                        "name": "Gemini-Bridge-Desktop-v0.1.2.zip",
                        "browser_download_url": "https://github.com/SDAS123F/Gemini-Bridge-Desktop/releases/download/v0.1.2/Gemini-Bridge-Desktop-v0.1.2.zip",
                    }
                ],
            }

        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td) / "cfg"
            r1 = check_desktop_update(cfg_dir, force=False, current_version="0.1.0", fetcher=fake_fetcher)
            self.assertTrue(r1["hasUpdate"])
            self.assertEqual(r1["latestVersion"], "0.1.2")
            self.assertFalse(r1["cached"])
            # 第二次命中缓存不重发网络请求
            r2 = check_desktop_update(cfg_dir, force=False, current_version="0.1.0", fetcher=fake_fetcher)
            self.assertTrue(r2["cached"])
            self.assertEqual(calls["n"], 1)

            # 模拟原地安全更新（验证不触碰用户无关文件）
            inst = Path(td) / "install"
            (inst / "bridge_desktop").mkdir(parents=True)
            (inst / "bridge_desktop" / "__init__.py").write_text('__version__ = "0.1.0"\n', encoding="utf-8")
            (inst / "user_keep.txt").write_text("keep-me", encoding="utf-8")

            def fake_downloader(_url: str, dst: Path) -> None:
                with zipfile.ZipFile(dst, "w") as zf:
                    zf.writestr("Gemini-Bridge-Desktop-v0.1.2/bridge_desktop/__init__.py", '__version__ = "0.1.2"\n')
                    zf.writestr("Gemini-Bridge-Desktop-v0.1.2/README.md", "# updated\n")

            upd = apply_desktop_update(inst, r1["downloadUrl"], downloader=fake_downloader)
            self.assertTrue(upd["updated"])
            self.assertEqual(upd["version"], "0.1.2")
            self.assertIn("0.1.2", (inst / "bridge_desktop" / "__init__.py").read_text(encoding="utf-8"))
            self.assertEqual((inst / "user_keep.txt").read_text(encoding="utf-8"), "keep-me")

    def test_done_chime_wav_valid(self):
        wav = build_chime_wav("done", 75)
        self.assertTrue(wav.startswith(b"RIFF"))
        self.assertGreater(len(wav), 1000)

    def test_isolated_browser_open_and_clear_state(self):
        from bridge_desktop.browser_helper import (
            COOKIE_CLEAR_MARKER,
            COOKIE_SYNC_FILE,
            browser_profile_dir,
            clear_isolated_browser_state,
            get_isolated_browser_info,
            open_isolated_browser,
        )

        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td) / "state"
            fake_exe = Path(td) / "chrome.exe"
            fake_exe.write_bytes(b"MZ")
            launched: list[list[str]] = []

            info0 = get_isolated_browser_info(state_dir)
            self.assertFalse(info0["exists"])

            res = open_isolated_browser(state_dir, executable=fake_exe, launcher=lambda cmd: launched.append(cmd))
            self.assertTrue(res["opened"])
            self.assertEqual(len(launched), 1)
            self.assertIn(f"--user-data-dir={browser_profile_dir(state_dir)}", launched[0])
            self.assertTrue(launched[0][-1].endswith("welcome.html"))
            self.assertTrue((browser_profile_dir(state_dir) / "welcome.html").is_file())

            # 模拟已有登录态与同步 cookie，并确认清理不会影响 state_dir 下其他文件
            pdir = browser_profile_dir(state_dir)
            (pdir / "Default" / "Network").mkdir(parents=True, exist_ok=True)
            (pdir / "Default" / "Network" / "Cookies").write_bytes(b"demo-cookie")
            (pdir / COOKIE_SYNC_FILE).write_text('{"count": 3, "cookies": [1, 2, 3]}', encoding="utf-8")
            keep_other = state_dir / "control.sqlite3"
            keep_other.write_bytes(b"sqlite-keep")

            info1 = get_isolated_browser_info(state_dir)
            self.assertTrue(info1["hasLocalProfile"])
            self.assertTrue(info1["hasSyncedCookies"])

            clr = clear_isolated_browser_state(state_dir)
            self.assertTrue(clr["cleared"])
            self.assertFalse((pdir / "Default" / "Network" / "Cookies").exists())
            self.assertFalse((pdir / COOKIE_SYNC_FILE).exists())
            self.assertTrue((pdir / COOKIE_CLEAR_MARKER).is_file())
            self.assertTrue(keep_other.is_file())

    def test_import_cookies_filters_google_and_supports_json_and_netscape(self):
        from bridge_desktop.browser_helper import (
            COOKIE_SYNC_FILE,
            browser_profile_dir,
            import_cookies_to_isolated_browser,
        )

        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td) / "state"
            sample_json = json.dumps([
                {"name": "SESSDATA", "value": "abc", "domain": ".bilibili.com", "path": "/", "secure": True, "httpOnly": True},
                {"name": "SID", "value": "secret", "domain": ".google.com", "path": "/", "secure": True},
                {"name": "YSC", "value": "yt", "domain": ".youtube.com", "path": "/"},
            ])
            r1 = import_cookies_to_isolated_browser(state_dir, sample_json)
            self.assertEqual(r1["imported"], 1)
            self.assertEqual(r1["skippedGoogle"], 2)
            saved = json.loads((browser_profile_dir(state_dir) / COOKIE_SYNC_FILE).read_text(encoding="utf-8"))
            self.assertEqual([c["domain"] for c in saved["cookies"]], [".bilibili.com"])

            sample_txt = (
                "# Netscape HTTP Cookie File\n"
                ".github.com\tTRUE\t/\tTRUE\t1893456000\tlogged_in\tyes\n"
                ".accounts.google.com\tTRUE\t/\tTRUE\t1893456000\tHSID\tblocked\n"
            )
            r2 = import_cookies_to_isolated_browser(state_dir, sample_txt)
            self.assertEqual(r2["imported"], 1)
            self.assertEqual(r2["skippedGoogle"], 1)


class TestDirectMentionInput(unittest.TestCase):
    def test_focus_and_paste_without_clipboard_preserves_user_clipboard(self):
        from unittest.mock import patch
        import bridge_desktop.win32_dock as wd

        typed: list[str] = []
        chords: list[list[int]] = []

        with (
            patch.object(wd, "IS_WINDOWS", True),
            patch.object(wd, "set_clipboard_text", side_effect=AssertionError("不得覆写系统剪贴板")),
            patch.object(wd, "_wait_modifiers_released", return_value=None),
            patch.object(wd, "_send_key_chord", side_effect=lambda vks: chords.append(list(vks)) or True),
            patch.object(wd, "_send_unicode_text", side_effect=lambda txt: typed.append(txt) or True),
            patch.object(wd.user32, "IsWindow", return_value=1),
            patch.object(wd.user32, "IsIconic", return_value=0),
            patch.object(wd.user32, "GetForegroundWindow", return_value=12345),
        ):
            ok, msg = wd.focus_and_paste_into_gemini(
                "@Gemini Bridge ",
                gemini_hwnd=12345,
                paste=True,
                new_chat=False,
                use_clipboard=False,
            )
            self.assertTrue(ok)
            self.assertIn("未改动剪贴板", msg)
            self.assertEqual(typed, ["@Gemini Bridge "])
            self.assertEqual(chords, [[wd.VK_SHIFT, wd.VK_ESCAPE]])


class TestAutoMentionStateMachine(unittest.TestCase):
    def test_activate_auto_reinject_and_manual_delete_suppression(self):
        from bridge_desktop.auto_mention import (
            AutoMentionStateMachine,
            ComposerSnapshot,
            normalize_chat_key,
        )

        self.assertEqual(normalize_chat_key("https://gemini.google.com/app/abc123?hl=zh"), "/app/abc123")

        with tempfile.TemporaryDirectory() as td:
            store = Path(td) / "activated_chats.json"
            sm = AutoMentionStateMachine(store_path=store)

            # 1. 未激活对话不自动插入
            blank_snap = ComposerSnapshot(
                available=True,
                chat_key="https://gemini.google.com/app/chat01",
                editor_found=True,
                editor_focused=True,
                editor_blank=True,
                editor_text="",
                has_mention=False,
                is_generating=False,
            )
            ok, reason = sm.evaluate(
                blank_snap,
                enabled=True,
                all_chats=False,
                is_foreground=True,
                has_active_calls=False,
                has_pending_approvals=False,
                connector_name="Gemini Bridge",
                now=10.0,
            )
            self.assertFalse(ok)
            self.assertEqual(reason, "not_activated")

            # 2. 用户点击 ⚡ 贴 @ 激活该对话并持久化
            sm.mark_manual_mention(now=11.0)
            self.assertTrue(sm.is_chat_activated("/app/chat01"))
            self.assertTrue(store.is_file())

            # 3. 若用户紧接着把刚贴上的纯 @ 前缀手动退格删空 -> 识别为手动删除并静默退避，绝不鬼畜塞回
            ok, reason = sm.evaluate(
                blank_snap,
                enabled=True,
                all_chats=False,
                is_foreground=True,
                has_active_calls=False,
                has_pending_approvals=False,
                connector_name="Gemini Bridge",
                now=15.0,
            )
            self.assertFalse(ok)
            self.assertEqual(reason, "user_cleared")

            # 4. 用户发了实质消息并触发生成 -> 生成中不插入
            gen_snap = ComposerSnapshot(
                available=True,
                chat_key="/app/chat01",
                editor_found=True,
                editor_focused=True,
                editor_blank=True,
                is_generating=True,
            )
            ok, reason = sm.evaluate(
                gen_snap,
                enabled=True,
                all_chats=False,
                is_foreground=True,
                has_active_calls=False,
                has_pending_approvals=False,
                connector_name="Gemini Bridge",
                now=16.0,
            )
            self.assertFalse(ok)
            self.assertEqual(reason, "busy")

            # 5. 生成结束且输入框聚焦为空 -> 自动补挂 @Gemini Bridge
            ok, reason = sm.evaluate(
                blank_snap,
                enabled=True,
                all_chats=False,
                is_foreground=True,
                has_active_calls=False,
                has_pending_approvals=False,
                connector_name="Gemini Bridge",
                now=18.0,
            )
            self.assertTrue(ok)
            self.assertEqual(reason, "auto_inject")

            # 6. 冷却期内防双插
            ok, reason = sm.evaluate(
                blank_snap,
                enabled=True,
                all_chats=False,
                is_foreground=True,
                has_active_calls=False,
                has_pending_approvals=False,
                connector_name="Gemini Bridge",
                now=18.5,
            )
            self.assertFalse(ok)

            # 7. 重新加载持久化已激活对话列表 & 新对话开启 all_chats 自动触发
            sm2 = AutoMentionStateMachine(store_path=store)
            self.assertTrue(sm2.is_chat_activated("/app/chat01"))
            other_snap = ComposerSnapshot(
                available=True,
                chat_key="https://gemini.google.com/app/newchat99",
                editor_found=True,
                editor_focused=True,
                editor_blank=True,
                is_generating=False,
            )
            ok2, reason2 = sm2.evaluate(
                other_snap,
                enabled=True,
                all_chats=True,
                is_foreground=True,
                has_active_calls=False,
                has_pending_approvals=False,
                connector_name="Gemini Bridge",
                now=30.0,
            )
            self.assertTrue(ok2)
            self.assertEqual(reason2, "auto_inject")


class TestPolicyTargetsForNewWorkspace(unittest.TestCase):
    def test_mixed_connections_exclude_revoked_history(self):
        from bridge_desktop.ui.policy import displayed_decision, resolve_project_policy_targets

        dash = {"projects": [{"id": "demo"}], "connections": [{"id": "old"}, {"id": "new"}],
                "policies": [{"projectId": "demo", "revision": 1,
                              "policy": {"connectionId": "old", "read": "allow", "plugins": {"web": "allow"}}}]}
        targets = resolve_project_policy_targets(dash, "demo")
        self.assertIsNone(displayed_decision(targets, "read"))
        self.assertIsNone(displayed_decision(targets, "plugin:web"))
        self.assertEqual(displayed_decision(targets, "delete"), "deny")
        dash["connections"] = [{"id": "new"}]
        targets = resolve_project_policy_targets(dash, "demo")
        self.assertEqual([row["connectionId"] for row in targets], ["new"])
        self.assertEqual(displayed_decision(targets, "read"), "deny")
        dash["connections"] = []
        self.assertFalse(resolve_project_policy_targets(dash, "demo"))

    def test_new_workspace_uses_revision_zero_and_all_plugins_not_fallback_old_project(self):
        from bridge_desktop.island_ui import (
            _loaded_plugin_keys,
            _policy_needs_auto_allow,
            resolve_project_policy_targets,
        )

        dash = {
            "service": {"state": "ready"},
            "capabilities": {"command": True},
            "connections": [{"id": "conn_a"}, {"id": "conn_b"}],
            "plugins": [
                {"permissionKey": "machine"},
                {"permissionKey": "machine_ops"},
                {"permissionKey": "web"},
            ],
            "projects": [
                {"id": "old-ws", "path": "D:\\Old", "isDefault": False},
                {"id": "project1", "path": "D:\\New", "isDefault": True},
            ],
            "policies": [
                {
                    "projectId": "old-ws",
                    "revision": 4,
                    "policy": {
                        "connectionId": "conn_a",
                        "read": "allow",
                        "write": "allow",
                        "delete": "allow",
                        "push": "allow",
                        "power": "allow",
                        "command": "allow",
                        "commandAllowPrefixes": [],
                        "tasks": {},
                        "plugins": {"machine": "allow", "machine_ops": "allow", "web": "allow"},
                    },
                }
            ],
        }
        p1_targets = resolve_project_policy_targets(dash, "project1")
        self.assertEqual(len(p1_targets), 2)
        self.assertTrue(all(t["projectId"] == "project1" and t["revision"] == 0 for t in p1_targets))
        self.assertEqual(p1_targets[0]["policy"]["plugins"]["machine"], "deny")
        self.assertEqual(p1_targets[0]["policy"]["plugins"]["machine_ops"], "deny")
        self.assertTrue(_policy_needs_auto_allow(p1_targets[0], _loaded_plugin_keys(dash), has_command=True))

        all_targets = resolve_project_policy_targets(dash, None)
        self.assertEqual(len(all_targets), 4)  # 2 projects x 2 connections
        old_a = next(t for t in all_targets if t["projectId"] == "old-ws" and t["connectionId"] == "conn_a")
        self.assertEqual(old_a["revision"], 4)
        self.assertFalse(_policy_needs_auto_allow(old_a, _loaded_plugin_keys(dash), has_command=True))


class TestLauncherAndThreadSafety(unittest.TestCase):
    def test_bat_launcher_uses_crlf_and_no_bom(self):
        repo_root = Path(__file__).resolve().parent.parent
        bat_path = repo_root / "启动桌面灵动岛.bat"
        raw = bat_path.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "批处理文件不得包含 UTF-8 BOM")
        self.assertIn(b"\r\n", raw, "批处理文件必须使用 CRLF 换行符以兼容 cmd.exe + chcp 65001")
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), "批处理文件不得混入裸 LF 换行符")
        gitattributes = (repo_root / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("*.bat text eol=crlf", gitattributes)

    def test_auto_mention_watcher_no_ab_ba_deadlock_under_concurrency(self):
        import queue as _queue
        import threading as _threading
        from bridge_desktop.auto_mention import AutoMentionWatcher, ComposerSnapshot

        with tempfile.TemporaryDirectory() as td:
            ui_q: _queue.SimpleQueue = _queue.SimpleQueue()
            watcher_ref: list[AutoMentionWatcher] = []
            errors: list[Exception] = []

            def on_change():
                # 模拟回调内再次访问 watcher 状态（若在锁内回调会立刻死锁）
                try:
                    w = watcher_ref[0]
                    _ = w.is_current_chat_activated()
                    _ = w.get_current_chat_key()
                    ui_q.put_nowait(lambda: w.is_current_chat_activated())
                except Exception as exc:
                    errors.append(exc)

            watcher = AutoMentionWatcher(
                store_path=Path(td) / "activated.json",
                get_context=lambda: {},
                on_state_change=on_change,
            )
            watcher_ref.append(watcher)

            def worker(tid: int):
                try:
                    for i in range(60):
                        snap = ComposerSnapshot(
                            available=True,
                            chat_key=f"https://gemini.google.com/app/chat_{tid}_{i % 5}",
                            editor_found=True,
                            editor_focused=True,
                            editor_blank=True,
                        )
                        changed = False
                        with watcher._lock:
                            watcher.state.evaluate(
                                snap,
                                enabled=True,
                                all_chats=False,
                                is_foreground=True,
                                has_active_calls=False,
                                has_pending_approvals=False,
                                connector_name="Gemini Bridge",
                                now=float(i),
                            )
                            changed = watcher._check_changed_locked()
                        if changed:
                            watcher._fire_state_change()
                        if i % 3 == 0:
                            watcher.mark_manual_mention()
                        elif i % 3 == 1:
                            watcher.toggle_current_chat()
                        else:
                            _ = watcher.is_current_chat_activated()
                except Exception as exc:
                    errors.append(exc)

            threads = [_threading.Thread(target=worker, args=(k,)) for k in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)
                self.assertFalse(t.is_alive(), "检测到 AutoMentionWatcher 并发死锁")

            # 主线程消费全部入队回调
            drained = 0
            while True:
                try:
                    fn = ui_q.get_nowait()
                except _queue.Empty:
                    break
                fn()
                drained += 1

            self.assertEqual(errors, [])
            self.assertGreater(drained, 0)


class TestWorkspacePickerHelpers(unittest.TestCase):
    def test_workspace_kickoff_prompt_prioritizes_workspace_and_allows_external(self):
        from bridge_desktop.prompts import build_workspace_kickoff_prompt
        from bridge_desktop.island_ui import DesktopIslandApp

        prompt = build_workspace_kickoff_prompt("Gemini Bridge", "rp1", "D:\\rp1")
        self.assertTrue(prompt.startswith("@Gemini Bridge "))
        self.assertIn("rp1", prompt)
        self.assertIn("D:\\rp1", prompt)
        self.assertIn("优先", prompt)
        self.assertIn("工作区以外", prompt)

        self.assertEqual(DesktopIslandApp._workspace_display_name({"id": "project-abc", "path": "D:\\项目\\rp1"}), "rp1")
        self.assertEqual(DesktopIslandApp._workspace_display_name({"id": "demo", "path": ""}), "demo")

    def test_cursor_trace_settings_persistence(self):
        from bridge_desktop.browser_helper import (
            CURSOR_SETTINGS_FILE,
            browser_profile_dir,
            get_cursor_trace_enabled,
            set_cursor_trace_enabled,
        )

        with tempfile.TemporaryDirectory() as td:
            self.assertTrue(get_cursor_trace_enabled(td))
            res_off = set_cursor_trace_enabled(td, False)
            self.assertFalse(res_off["enabled"])
            self.assertTrue((browser_profile_dir(td) / CURSOR_SETTINGS_FILE).is_file())
            self.assertFalse(get_cursor_trace_enabled(td))
            res_on = set_cursor_trace_enabled(td, True)
            self.assertTrue(res_on["enabled"])
            self.assertTrue(get_cursor_trace_enabled(td))

    def test_subagent_queue_lifecycle_and_prompts(self):
        from bridge_desktop.subagent_helper import (
            build_review_prompt,
            build_worker_prompt,
            claim_subagent_task,
            clear_finished_subagent_tasks,
            delete_subagent_task,
            enqueue_subagent_task,
            list_subagent_tasks,
        )

        with tempfile.TemporaryDirectory() as td:
            enq = enqueue_subagent_task(
                td,
                title="修复按钮样式",
                instructions="修改 login.css 按钮圆角并跑测试",
                target_model="helium",
                from_model="neon",
                workspace="rp1",
                workspace_path="D:\\rp1",
            )
            task = enq["task"]
            self.assertEqual(task["status"], "pending")
            self.assertEqual(enq["counts"]["pending"], 1)

            wp = build_worker_prompt(task, "Gemini Bridge")
            self.assertTrue(wp.startswith("@Gemini Bridge "))
            self.assertIn("subagent_report", wp)
            self.assertIn(task["id"], wp)

            claimed = claim_subagent_task(td, task["id"])
            self.assertTrue(claimed["claimed"])
            self.assertEqual(claimed["task"]["status"], "running")

            # Simulate worker report by updating shared JSON
            task_done = dict(claimed["task"], status="done", summary="已修复并测试通过", artifacts=["D:\\rp1\\login.css"])
            rp = build_review_prompt(task_done, "Gemini Bridge")
            self.assertIn("已完成", rp)
            self.assertIn("login.css", rp)

            listed = list_subagent_tasks(td)
            self.assertEqual(len(listed["tasks"]), 1)
            self.assertEqual(delete_subagent_task(td, task["id"])["deleted"], True)
            self.assertEqual(clear_finished_subagent_tasks(td)["cleared"], 0)

            from bridge_desktop.subagent_helper import get_subagent_settings, set_subagent_settings

            self.assertFalse(get_subagent_settings(td)["orchestratorEnabled"])
            s = set_subagent_settings(td, {"orchestratorEnabled": True, "delegateHeavy": False})
            self.assertTrue(s["orchestratorEnabled"])
            self.assertTrue(s["delegateBrowser"])
            self.assertFalse(s["delegateHeavy"])

            from bridge_desktop.auto_mention import is_new_chat_home_key

            self.assertFalse(is_new_chat_home_key(""))
            self.assertTrue(is_new_chat_home_key("/app"))
            self.assertTrue(is_new_chat_home_key("https://gemini.google.com/u/0/app"))
            self.assertFalse(is_new_chat_home_key("https://gemini.google.com/app/abc123"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
