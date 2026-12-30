from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock
from bridge_desktop import bridge_client, self_updater, browser_helper


class RuntimeLimits(unittest.TestCase):
    def test_nonblocking_close_and_readonly_retry(self):
        with tempfile.TemporaryDirectory() as td:
            client = bridge_client.BridgeClient(td, prefer_inproc=False)
            client.pipe_timeout = .05
            wait = threading.Event()
            try:
                with patch.object(client, "_ensure_proc_locked", return_value=Mock()), patch.object(
                        client, "_exchange", side_effect=lambda *a: wait.wait(2)) as exchange:
                    for op, calls in (("dashboard.get", 2), ("settings.set", 1)):
                        with self.assertRaises(bridge_client.BridgeClientError):
                            client.request(op)
                        self.assertEqual(exchange.call_count, calls)
                        exchange.reset_mock()
                    with client._lock:
                        client.close()
            finally:
                wait.set()

    def test_nested_install_rollback_and_bat(self):
        with tempfile.TemporaryDirectory() as td:
            root, src = Path(td) / "root", Path(td) / "src"
            pkg = Path("bridge_desktop")
            (root / pkg).mkdir(parents=True)
            (src / pkg / "ui").mkdir(parents=True)
            old = root / pkg / "__init__.py"
            old.write_text("old")
            (src / pkg / "__init__.py").write_text("new")
            nested = pkg / "ui" / "dispatcher.py"
            (src / nested).write_text("module")
            monitor = nested.with_name("records_window.py")
            (src / monitor).write_text("monitor")
            visual = [pkg / "visual_contract.py", pkg / "visual_helper.py", nested.with_name("visuals.py")]
            for module in visual:
                (src / module).write_text("visual")
            bat = src / self_updater.UPDATABLE_TOP_FILES[0]
            bat.write_bytes(b"bad\n")
            with self.assertRaises(ValueError):
                self_updater._install_files(root, src)
            self.assertEqual(old.read_text(), "old")
            bat.write_bytes(b"ok\r\n")
            copy = self_updater._atomic_copy
            def fail(source, target):
                if source == bat:
                    raise OSError
                copy(source, target)
            with patch.object(self_updater, "_atomic_copy", fail):
                with self.assertRaises(RuntimeError):
                    self_updater._install_files(root, src)
            self.assertEqual(old.read_text(), "old")
            self.assertFalse((root / nested).parent.exists())
            self.assertFalse(any((root / module).exists() for module in visual))
            self_updater._install_files(root, src)
            self.assertEqual((root / nested).read_text(), "module")
            self.assertEqual((root / monitor).read_text(), "monitor")
            (src / monitor).write_text("new monitor")
            for module in visual:
                self.assertEqual((root / module).read_text(), "visual")
                (src / module).write_text("changed")
            with patch.object(self_updater, "_atomic_copy", fail):
                with self.assertRaises(RuntimeError):
                    self_updater._install_files(root, src)
            self.assertEqual((root / monitor).read_text(), "monitor")
            for module in visual:
                self.assertEqual((root / module).read_text(), "visual")
            with self.assertRaises(ValueError):
                browser_helper.read_cookie_source(bat, "", limit=1)
