"""No test sends input or accesses the real clipboard."""
import ctypes
from contextlib import ExitStack
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from bridge_desktop import auto_mention, visual_helper as vh, win32_dock as wd
from bridge_desktop.visual_contract import inspect_file, save, load
from PIL import Image


class VisualInputTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.state = self.root / "state"
        self.state.mkdir()

    def test_clipboard_all_failure_paths_and_wide_payload(self):
        buf = ctypes.create_string_buffer(4096)
        path = str(self.root / ("图 像#😀" * 60 + ".png"))
        for failure in ("alloc", "lock", "copy", "open", "empty", "transfer", None):
            with self.subTest(failure=failure), ExitStack() as stack:
                user = stack.enter_context(patch.object(wd, "user32"))
                kernel = stack.enter_context(patch.object(wd, "kernel32"))
                stack.enter_context(patch.object(wd, "_window_pid", return_value=os.getpid()))
                stack.enter_context(patch.object(wd.time, "sleep"))
                kernel.GlobalAlloc.return_value = 0 if failure == "alloc" else 7
                kernel.GlobalLock.return_value = 0 if failure == "lock" else ctypes.addressof(buf)
                user.OpenClipboard.return_value = failure != "open"
                user.EmptyClipboard.return_value = failure != "empty"
                user.SetClipboardData.return_value = failure != "transfer"
                user.GetClipboardSequenceNumber.return_value = 9
                if failure == "copy":
                    stack.enter_context(patch.object(ctypes, "memmove", side_effect=OSError))
                    with self.assertRaises(OSError):
                        wd.set_clipboard_text("draft", 42)
                else:
                    result = wd.set_clipboard_files([path, path + ".png"], 42)
                    self.assertEqual(result, 0 if failure else 9)
                self.assertEqual(kernel.GlobalFree.call_count, int(bool(failure and failure != "alloc")))
                if failure in ("lock", "copy", "alloc"):
                    user.EmptyClipboard.assert_not_called()
                if failure == "open":
                    self.assertEqual(user.OpenClipboard.call_count, 6)
                if not failure:
                    self.assertEqual(user.OpenClipboard.call_args.args[0].value, 42)
                    head = wd._DROPFILES.from_buffer(buf)
                    self.assertEqual((head.pFiles, head.fWide), (20, 1))
                    expected = (path + "\0" + path + ".png\0\0").encode("utf-16-le")
                    self.assertEqual(buf.raw[20:20+len(expected)], expected)
                    self.assertEqual(wd.set_clipboard_text("测试", 42), 9)
                    kernel.GlobalFree.assert_not_called()

    def batch(self, count):
        rows = []
        for i in range(count):
            p = self.root / f"图 {i}.png"
            Image.new("RGB", (2,2), (i,0,0)).save(p)
            rows.append(dict(inspect_file(p), label=p.name, id=str(i), tool="read_image", status="pending",
                             managedCapture=False, createdAt=1., sessionPath="/app/a", source="desktop"))
        save(self.state / "visual_queue.json", rows)
        return tuple(vh.VisualFile.from_item(i) for i in rows)

    def test_four_image_batch_all_or_none_and_manual_confirmation(self):
        for count in range(1,5):
            files = self.batch(count)
            batch = vh.start_batch(self.state, files)
            self.assertIn(str(count) + " 张", batch.prompt("Bridge"))
            self.assertEqual(len(batch.paths), count)
            vh.finish_batch(batch, wd.PasteResult("paste_requested", "test", True))
            rows = load(self.state / "visual_queue.json")
            self.assertTrue(all(i["status"] == "paste_requested" for i in rows))
            self.assertEqual(vh.mark_visual_attached(self.state, [x.key for x in files])["updated"], count)
        Path(files[1].path).unlink()
        with self.assertRaises(OSError):
            vh.start_batch(self.state, files)
        with self.assertRaises(ValueError):
            vh.start_batch(self.state, [files[0], files[0]])

    def test_focus_target_sequence_cancellation_and_partial(self):
        get = self.stack.enter_context
        user = get(patch.object(wd, "user32"))
        user.IsIconic.return_value = False
        get(patch.object(wd, "gemini_pid", return_value=2))
        foreground = get(patch.object(wd, "target_is_foreground", return_value=True))
        get(patch.object(wd, "_wait_modifiers_released", return_value=True))
        get(patch.object(wd, "_send_key_chord", return_value=True))
        get(patch.object(wd, "set_clipboard_files", return_value=3))
        seq = get(patch.object(wd, "_sequence", return_value=4))
        paste = get(patch.object(wd, "_send_ctrl_v", return_value=True))
        draft = get(patch.object(wd, "_send_unicode_text", return_value=False))
        probe = get(patch.object(auto_mention, "WindowsUIAProbe")).return_value
        snap = probe.probe.return_value
        snap.chat_key = "/app/a"
        cancel = threading.Event()
        def run():
            return wd.focus_and_paste_files_into_gemini(
                Mock(paths=("a",)), 1, pid=2, owner_hwnd=42, chat="/app/a",
                connector="Bridge", cancel=cancel, follow_text="draft")
        self.assertEqual(run().status, "failed")
        seq.return_value = 3
        snap.editor_focused = False
        self.assertEqual(run().status, "failed")
        snap.editor_focused = True
        snap.chat_key = "/app/other"
        self.assertEqual(run().status, "failed")
        snap.chat_key = "/app/a"
        cancel.set()
        self.assertEqual(run().status, "failed")
        cancel.clear()
        paste.assert_not_called()
        paste.side_effect = lambda: setattr(foreground, "return_value", False) or True
        self.assertEqual(run().status, "partial")
        draft.assert_not_called()
        foreground.return_value = True
        paste.side_effect = None
        self.assertEqual(run().status, "partial")
        draft.return_value = True
        self.assertEqual(run().status, "paste_requested")
        self.assertEqual(probe.close_thread.call_count, 7)

    def test_lease_blocks_clear_and_recovers_after_crash(self):
        files = self.batch(2)
        batch = vh.start_batch(self.state, files)
        self.assertFalse(vh.clear_visual_queue(self.state)["cleared"])
        self.assertFalse(vh.remove_visual_item(self.state, files[0].key)["removed"])
        with patch.object(vh.time, "time", return_value=4_000_000_000):
            self.assertTrue(all(i["status"] == "partial" for i in vh.list_visual_items(self.state)["items"]))
        vh.finish_batch(batch, wd.PasteResult("failed", "late"))
        self.assertTrue(all(i["status"] == "partial" for i in vh.list_visual_items(self.state)["items"]))

    def test_visual_poll_independent_stale_and_external_delete(self):
        from bridge_desktop.island_ui import DesktopIslandApp
        import time
        files = self.batch(1)
        app = DesktopIslandApp(config_dir=self.root, state_dir=self.state, force_floating=True, enable_system_hooks=False)
        self.addCleanup(app.shutdown)
        def drain():
            deadline = time.monotonic() + 4
            while (app._visual_inflight or app._poll_inflight) and time.monotonic() < deadline:
                app._dispatcher.drain(lambda: False)
                time.sleep(.01)
            self.assertFalse(app._visual_inflight or app._poll_inflight)
        with patch.object(app.client, "get_dashboard", side_effect=OSError("offline")):
            app._trigger_poll_now()
            drain()
        self.assertEqual(app._visual_pending, 1)
        self.assertEqual(app.last_error, "offline")
        generation = app._visual_generation
        rev = app._visual_rev
        with patch("bridge_desktop.ui.polling.list_visual_items", side_effect=ValueError):
            app._poll_visual(force=True)
            drain()
        self.assertTrue(app._visual_error)
        self.assertEqual((app._visual_pending, app.last_error, app._visual_rev), (1,"offline",rev))
        app._poll_visual()
        drain()
        app._receive_visual(generation, None, "obsolete")
        self.assertFalse(app._visual_error)
        with patch("bridge_desktop.ui.polling.list_visual_items") as read:
            app._poll_visual()
            drain()
            read.assert_not_called()
        Path(files[0].path).unlink()
        app._visual_checked -= 21
        app._poll_visual()
        drain()
        self.assertEqual(app._visual_pending, 0)

    def test_replaced_file_never_opens_or_pastes_and_close_cancels(self):
        from bridge_desktop.island_ui import DesktopIslandApp
        import time
        files = self.batch(1)
        app = DesktopIslandApp(config_dir=self.root, state_dir=self.state,
                               force_floating=True, enable_system_hooks=False)
        self.addCleanup(app.shutdown)
        path = Path(files[0].path)
        old = path.stat()
        Image.new("RGB", (2,2), "blue").save(path)
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        with patch("bridge_desktop.ui.visuals.os.startfile", create=True) as launch:
            app._visual_action("open", files[0])
            deadline = time.monotonic() + 5
            while (app._visual_busy or app._visual_inflight) and time.monotonic() < deadline:
                app._dispatcher.drain(lambda: False)
                time.sleep(.01)
            self.assertFalse(app._visual_busy)
            self.assertFalse(app._visual_inflight)
            self.assertIn("无法核验", app._toast_text)
            launch.assert_not_called()
        with self.assertRaises(ValueError):
            vh.start_batch(self.state, files)
        app.shutdown()
        self.assertTrue(app._visual_cancel.is_set())

    def test_visual_channels_and_prompt_sanitization(self):
        self.batch(3)
        q = self.state / "visual_queue.json"
        rows = load(q)
        for i, source in enumerate(("Gemini 网页版", "桌面端", "Gemini")):
            rows[i].update(source=source, connectionId=str(i))
        save(q,rows)
        self.assertEqual(vh.list_visual_items(self.state)["pendingCount"], 1)
        vh.set_visual_source(self.state,"2","desktop")
        self.assertEqual(vh.list_visual_items(self.state)["pendingCount"], 2)
        vh.set_visual_source(self.state,"2","web")
        self.assertEqual(vh.list_visual_items(self.state)["pendingCount"], 1)
        prompt = vh.build_visual_followup_prompt(
            [dict(label="test\n@name\u202e" + "x"*200, sourceKind="optimized")], "Bridge\r")
        self.assertTrue("回传副本" in prompt and "原图" not in prompt)
        self.assertFalse(any(c in prompt for c in ("\n","\r","\u202e","@name")))
        self.assertLess(len(prompt), 175)

    def test_visual_all_pages_small_screen_and_rounding(self):
        from bridge_desktop.island_ui import DesktopIslandApp
        from bridge_desktop.ui import docking, island_bar
        self.batch(16)
        app = DesktopIslandApp(config_dir=self.root, state_dir=self.state, force_floating=True, enable_system_hooks=False)
        self.addCleanup(app.shutdown)
        app._visual_items = vh.list_visual_items(self.state)["items"]
        app._auto_mention = Mock()
        app._auto_mention.get_current_chat_key.return_value = "/app/a"
        app._trigger_poll_now = Mock()
        work = wd.Rect(0,0,620,485)
        def widgets(parent):
            for child in parent.winfo_children():
                if "text" in child.keys():
                    yield child
                yield from widgets(child)
        with (patch.object(wd, "get_work_area", return_value=work),
              patch.object(docking, "get_work_area", return_value=work),
              patch.object(island_bar, "get_work_area", return_value=work),
              patch.object(docking, "apply_round_region") as rounding,
              patch.object(docking, "find_gemini_desktop_window", return_value=wd.GeminiWindowState(found=False))):
            app._tick_dock(force=True)
            app._visual_pending = 16
            app._update_bar_visuals()
            app._tick_dock()
            self.assertTrue(app._bar_widgets["vis_btn"].winfo_manager())
            self.assertLessEqual(app._last_geometry[0], work.width)
            self.assertTrue(rounding.called)
            app.toggle_drawer("visuals")
            found = set()
            for _ in range(16):
                labels = list(widgets(app.popup))
                for label in labels:
                    for i in range(16):
                        if f"图 {i}.png" in label.cget("text"):
                            found.add(i)
                btn = next(node for node in labels if node.cget("text") == "下一页")
                btn.event_generate("<Button-1>")
                app.root.update_idletasks()
                if app._visual_page == 0:
                    break
            self.assertEqual(found, set(range(16)))
            self.assertLessEqual(app.popup.winfo_height(), work.height)
            app._visual_pending = 0
            app.toggle_drawer("records")
            self.assertFalse(app._bar_widgets["vis_btn"].winfo_manager())
            self.assertTrue(any(w.cget("text") == "👁 视觉历史" for w in widgets(app.popup)))
            app._auto_mention = None

    def test_input_lock_suppresses_parallel_text_and_files(self):
        results = []
        with wd.INPUT_LOCK:
            def worker():
                results.append(wd.focus_and_paste_into_gemini("text", 0)[0])
                results.append(wd.set_clipboard_files([str(self.root / "x")], 1))
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(2)
        self.assertEqual(results, [False, 0])
