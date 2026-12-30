"""Tests for Desktop Island Visual Attach queue, CF_HDROP struct, and drawer UI."""
from __future__ import annotations

import base64
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bridge_desktop import island_ui, visual_helper, win32_dock
from bridge_desktop.state_io import atomic_json

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


class VisualAttachTests(unittest.TestCase):
    def test_dropfiles_struct_size_is_20_bytes(self) -> None:
        import ctypes

        self.assertEqual(ctypes.sizeof(win32_dock._DROPFILES), 20)

    def test_visual_queue_lifecycle_and_safe_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            caps = state / "visual_captures"
            caps.mkdir(parents=True)
            user_img = root / "user_render.png"
            user_img.write_bytes(PNG_1X1)
            from bridge_desktop.visual_contract import inspect_file, proof, registry
            import uuid
            managed_img = caps / ("vq_" + uuid.uuid4().hex + ".png")
            managed_img.write_bytes(PNG_1X1)
            def item(path, key, managed):
                return dict(inspect_file(path), id=key, tool="read_image", managedCapture=managed,
                            status="pending", createdAt=1.0, label=path.name, source="desktop")
            generated = dict(item(managed_img, "vq-1", True), status="paste_requested")
            original = item(user_img, "vq-2", False)
            atomic_json(registry(state)[0], {"vq-1": proof(generated)})
            atomic_json(state / "visual_queue.json", dict(version=1, updatedAt=1.0, items=[generated, original]))

            listed = visual_helper.list_visual_items(state)
            self.assertEqual(listed["pendingCount"], 2)

            prompt = visual_helper.build_visual_followup_prompt(listed["items"], "Gemini Bridge")
            self.assertTrue(prompt.startswith("@Gemini Bridge "))
            self.assertIn("真实视觉画面", prompt)

            marked = visual_helper.mark_visual_attached(state, ["vq-1"])
            self.assertEqual(marked["updated"], 1)
            self.assertEqual(visual_helper.list_visual_items(state)["pendingCount"], 1)

            cleared = visual_helper.clear_visual_queue(state)
            self.assertEqual(cleared["cleared"], 2)
            self.assertFalse(managed_img.exists(), "Managed capture should be deleted on clear")
            self.assertTrue(user_img.exists(), "Original user project image must NEVER be deleted")

    def test_forged_ownership_and_mixed_groups(self):
        from bridge_desktop.visual_contract import inspect_file
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            caps = state / "visual_captures"
            caps.mkdir()
            import uuid
            p = caps / ("vq_" + uuid.uuid4().hex + ".png")
            p.write_bytes(PNG_1X1)
            a = dict(inspect_file(p), id="one", status="pending", managedCapture=True,
                     tool="read_image", createdAt=1.0, sessionPath="/app/a", connectionId="a")
            b = dict(a, id="two", connectionId="b")
            for chat in ("", "/app/a", "/app/b"):
                self.assertFalse(visual_helper.groups([a,b], chat)[2])
            self.assertEqual(visual_helper.groups([a,b], "", visual_helper.group(b))[2], [b])
            atomic_json(state / "visual_queue.json", dict(version=1, updatedAt=1.0, items=[a]))
            with self.assertLogs(level="WARNING"):
                visual_helper.clear_visual_queue(state)
            self.assertTrue(p.exists())

    def test_visuals_drawer_renders_and_paste_guard_aborts_on_focus_loss(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = root / "shot.png"
            img.write_bytes(PNG_1X1)
            from unittest.mock import Mock
            import threading
            with patch.object(win32_dock, "gemini_pid", return_value=99), \
                 patch.object(win32_dock, "_send_ctrl_v") as paste:
                result = win32_dock.focus_and_paste_files_into_gemini(
                    Mock(), 123, owner_hwnd=1, pid=1, chat="/app/a", connector="", cancel=threading.Event())
                self.assertEqual(result.status, "failed")
                paste.assert_not_called()

            app = island_ui.DesktopIslandApp(
                config_dir=root, state_dir=root / "state", force_floating=True, enable_system_hooks=False
            )
            try:
                from unittest.mock import Mock
                from bridge_desktop.visual_contract import inspect_file
                items = []
                for i, chat in enumerate(("/app/a", "/app/a", "/app/b")):
                    file = root / f"测试 {i}.png"
                    file.write_bytes(PNG_1X1)
                    items.append(dict(inspect_file(file), id=f"vq-{i}", sessionPath=chat, projectId="one",
                                      source="desktop", connectionId="test", callId=str(i), tabKey="",
                                      tool="read_image", label=file.name, filename=file.name, status="pending",
                                      createdAt=1.0, managedCapture=False))
                atomic_json(root / "state" / "visual_queue.json", dict(version=1, items=items, updatedAt=1.0))
                app._auto_mention = Mock()
                app._auto_mention.get_current_chat_key.return_value = "/app/a"
                app.active_drawer = "visuals"
                import time
                app._poll_visual(force=True)
                deadline = time.monotonic() + 4
                while app._visual_inflight and time.monotonic() < deadline:
                    app._dispatcher.drain(lambda: False)
                    time.sleep(.01)
                self.assertEqual(len(app._visual_items), 3)
                with patch.object(Path, "is_file", side_effect=AssertionError), \
                     patch.object(visual_helper, "resource_lock", side_effect=AssertionError):
                    app._render_popup(force=True)
                def labels(parent):
                    for child in parent.winfo_children():
                        if "text" in child.keys():
                            yield child.cget("text")
                        yield from labels(child)
                texts = list(labels(app.popup))
                self.assertEqual(texts.count("📎 贴入"), 2)
                self.assertEqual(texts.count("移除"), 2)
                self.assertIn("📎 贴 2 张", texts)
                self.assertIn("🧹 清空", texts)
                self.assertNotIn("测试 2.png", " ".join(texts))
                app._update_bar_visuals()
                self.assertTrue(app._bar_widgets["vis_btn"].winfo_manager())
                app._auto_mention = None
            finally:
                app.shutdown()


if __name__ == "__main__":
    unittest.main()
