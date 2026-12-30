import tempfile
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge_desktop import memory_store as store, win32_dock as dock
from bridge_desktop.island_ui import restore_policy_lease


class Safety(unittest.TestCase):
    def test_migrated_checkpoint_stays_local(self):
        with tempfile.TemporaryDirectory() as td:
            original = Path(td) / "CKPT-test.md"
            original.write_text("original")
            root = Path(td) / "moved"
            root.mkdir()
            (root / original.name).write_text("copy")
            (root / "index.json").write_text(json.dumps([{"id": original.stem, "path": str(original)}]))
            self.assertEqual(store.read_checkpoint_body(store.list_checkpoints(root)[0]), "copy")
            self.assertTrue(store.delete_checkpoint_record(root, original.stem))
            self.assertEqual(original.read_text(), "original")

    def test_focus_loss_aborts_paste(self):
        with tempfile.TemporaryDirectory(), patch.object(dock.user32, "IsWindow", return_value=1), \
                patch.object(dock.user32, "IsIconic", return_value=0), \
                patch.object(dock.user32, "GetForegroundWindow", return_value=1), \
                patch.object(dock, "target_is_foreground", side_effect=[True, False]), \
                patch.object(dock, "_send_key_chord", return_value=True), \
                patch.object(dock, "_send_unicode_text") as send:
            self.assertFalse(dock.focus_and_paste_into_gemini("draft", 1, use_clipboard=False)[0])
            send.assert_not_called()

    def test_external_policy_revision_wins(self):
        with tempfile.TemporaryDirectory():
            client = Mock()
            row = {"policy": {"connectionId": "c"}, "projectId": "p", "revision": 3}
            client.get_dashboard.return_value = {"projects": [{"id": "p"}], "policies": [row],
                                                "service": {"state": "ready"}}
            restore_policy_lease(client, [dict(row, revision=2)])
            client.save_policy.assert_not_called()
            restore_policy_lease(client, [row])
            client.save_policy.assert_called_once()
