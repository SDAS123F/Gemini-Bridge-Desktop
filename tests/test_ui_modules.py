import ast
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import Mock

from bridge_desktop import island_ui, self_updater
from bridge_desktop.ui.dispatcher import Dispatcher


class IslandModules(unittest.TestCase):
    def test_dispatcher_thread_boundary(self):
        with tempfile.TemporaryDirectory():
            dispatcher = Dispatcher()
            root = Mock()
            called = []
            def worker():
                dispatcher.post(lambda: called.append(threading.get_ident()))
                try:
                    dispatcher.later(root, 1, lambda: None)
                except RuntimeError:
                    called.append("blocked")
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(2)
            self.assertEqual(called, ["blocked"])
            root.after.assert_not_called()
            dispatcher.drain(lambda: False)
            self.assertEqual(called, ["blocked", threading.get_ident()])

    def test_update_real_ui_tree(self):
        with tempfile.TemporaryDirectory() as td:
            package = Path(island_ui.__file__).parent
            source = Path(td) / "source"
            target = Path(td) / "install"
            target.mkdir()
            shutil.copytree(package, source / package.name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            self_updater._install_files(target, source)
            for module in (package / "ui").glob("*.py"):
                installed = target / package.name / "ui" / module.name
                self.assertEqual(installed.read_bytes(), module.read_bytes())
                tree = ast.parse(installed.read_text("utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom):
                        self.assertNotIn("island_ui", node.module or "")
                    if module.name != "dispatcher.py" and isinstance(node, ast.Attribute):
                        self.assertNotEqual(node.attr, "after")

    def test_parallel_monitors_filter_refresh_and_cleanup(self):
        from bridge_desktop.ui.records_window import RecordFilter
        with tempfile.TemporaryDirectory() as td:
            app = island_ui.DesktopIslandApp(config_dir=Path(td), state_dir=Path(td),
                                              force_floating=True, enable_system_hooks=False)
            app._trigger_poll_now = Mock()
            app._stop_call = Mock()
            try:
                app.activities = [dict(id="1", sessionPath="/app/a", connectionId="web", projectId="one",
                                       estTokens=11, summary="素材 one", action="read"),
                                  dict(id="2", sessionPath="/app/b", connectionId="desk", projectId="two",
                                       estTokens=22, summary="image two", action="write"),
                                  dict(id="3", sessionPath=None, estTokens=33)]
                app.dashboard = {"activeCalls":[dict(app.activities[0], id="task", stoppable=True)]}
                app._auto_mention = Mock()
                app._auto_mention.get_current_chat_key.return_value = "/app/b"
                app.active_drawer = "records"
                app._render_popup(force=True)
                panel = app._record_panel
                panel.mode.current(1)
                panel.change_mode()
                self.assertEqual(panel.rule.value, "/app/b")
                a = app.open_records_window(RecordFilter("sessionPath","/app/a"))
                b = app.open_records_window()
                self.assertEqual(len(app._record_windows), 2)
                self.assertIn("11 Token", a.panel.total.cget("text"))
                self.assertEqual(set(b.panel.rows), {"log/2"})
                self.assertFalse(b.panel.running)
                a.panel.tree.selection_set("live/task")
                a.panel.stop()
                app._stop_call.assert_called_once_with("task")
                b.panel.rule = RecordFilter("projectId", "one", "素材")
                app._push_records({})
                self.assertIn("log/1", b.panel.rows)
                b.panel.rule = RecordFilter("connectionId","desk","IMAGE")
                before = app.root.focus_displayof()
                app.activities.insert(0, dict(app.activities[1], id="4"))
                tree = b.panel.tree
                for _ in range(100):
                    app._push_records({})
                self.assertEqual(app.root.focus_displayof(), before)
                self.assertIs(tree, b.panel.tree)
                self.assertEqual(set(b.panel.rows), {"log/2","log/4"})
                b.panel.pinned.set(True)
                b.panel.toggle_pin()
                self.assertFalse(a.panel.pinned.get())
                a.close()
                self.assertFalse(a.win.winfo_exists())
                import gc
                import weakref
                refs = []
                for _ in range(12):
                    extra = app.open_records_window()
                    refs.extend([weakref.ref(extra), weakref.ref(extra.panel), weakref.ref(extra.panel.tree)])
                    extra.win.destroy()
                    del extra
                gc.collect()
                self.assertFalse(any(ref() is not None for ref in refs))
                app.show_toast("更新")
                app.approvals = [{"id":"local", "action":"read", "status":"pending"}]
                app._render_popup(force=True)
                app._push_records({})
                self.assertIs(tree, b.panel.tree)
                self.assertTrue(b.panel.pinned.get())
                app.approvals = []
                self.assertEqual(app._record_windows, {b})
                app._auto_mention = None
            finally:
                app.shutdown()
            self.assertFalse(app._record_windows)
