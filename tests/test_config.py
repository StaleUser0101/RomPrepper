import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from romprepper.config import Preferences, SettingsStore
from romprepper.platform import AppPaths


class ConfigTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "config" / "settings.json"

    def test_xdg_defaults_and_relative_values(self):
        with patch.dict(os.environ, {"HOME": str(self.root), "XDG_CONFIG_HOME": "relative"}, clear=True):
            paths = AppPaths.from_environment()
        self.assertEqual(paths.config, self.root / ".config/romprepper")
        self.assertEqual(paths.lists, self.root / ".local/share/romprepper/lists")
        self.assertEqual(paths.state, self.root / ".local/state/romprepper")

    def test_xdg_overrides(self):
        overrides = {
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
        }
        with patch.dict(os.environ, overrides):
            paths = AppPaths.from_environment()
        self.assertEqual(paths.config, self.root / "config/romprepper")
        self.assertEqual(paths.lists, self.root / "data/romprepper/lists")
        self.assertEqual(paths.state, self.root / "state/romprepper")

    def test_defaults_do_not_create_files(self):
        store = SettingsStore(self.path)
        self.assertEqual(store.preferences, Preferences())
        store.save()
        self.assertFalse(self.path.parent.exists())

    def test_persistence_and_no_rewrite(self):
        store = SettingsStore(self.path)
        store.preferences.appearance = "Dark"
        store.preferences.list_directory = str(self.root / "lists")
        store.preferences.window_size = [1100, 760]
        store.save()
        inode = self.path.stat().st_ino
        reopened = SettingsStore(self.path)
        self.assertEqual(reopened.preferences, store.preferences)
        reopened.save()
        self.assertEqual(self.path.stat().st_ino, inode)

    def test_invalid_original_is_preserved(self):
        self.path.parent.mkdir()
        original = b'{"schema_version": 1, "startup_tool": []}'
        self.path.write_bytes(original)
        store = SettingsStore(self.path)
        self.assertTrue(store.warning)
        self.assertEqual(store.preferences, Preferences())
        store.save()
        self.assertEqual(self.path.read_bytes(), original)
        store.preferences.appearance = "Light"
        store.save()
        backup, = self.path.parent.glob("settings.invalid-*.json")
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(SettingsStore(self.path).preferences.appearance, "Light")

    def test_unsupported_schema_is_read_only(self):
        self.path.parent.mkdir()
        original = b'{"schema_version": 9, "appearance": "Light"}'
        self.path.write_bytes(original)
        store = SettingsStore(self.path)
        store.preferences.appearance = "Dark"
        with self.assertRaises(OSError):
            store.save()
        self.assertEqual(self.path.read_bytes(), original)

    def test_atomic_replace_failure_leaves_existing_file(self):
        store = SettingsStore(self.path)
        store.preferences.appearance = "Light"
        store.save()
        old = self.path.read_bytes()
        store.preferences.appearance = "Dark"
        with patch("romprepper.config.os.replace", side_effect=OSError("denied")):
            with self.assertRaises(OSError):
                store.save()
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(list(self.path.parent.glob(".settings-*.json")), [])
        store.save()
        self.assertEqual(json.loads(self.path.read_bytes())["appearance"], "Dark")

    def test_failed_invalid_reset_can_retry_without_losing_backup_or_unknown_keys(self):
        self.path.parent.mkdir()
        original = b'{"schema_version": 1, "startup_tool": [], "future_setting": {"keep": true}}'
        self.path.write_bytes(original)
        store = SettingsStore(self.path)
        with patch("romprepper.config.os.replace", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                store.save(reset=True)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertTrue(store.warning)
        self.assertFalse(list(self.path.parent.glob(".settings-*.json")))
        store.save(reset=True)
        backup, = self.path.parent.glob("settings.invalid-*.json")
        self.assertEqual(backup.read_bytes(), original)
        self.assertFalse(store.warning)
        current = json.loads(self.path.read_bytes())
        self.assertEqual(current["future_setting"], {"keep": True})
        self.assertEqual(current["startup_tool"], "extract")

    def test_sync_failure_keeps_preferences_and_removes_temporary_file(self):
        store = SettingsStore(self.path)
        store.preferences.appearance = "Light"
        store.save()
        original = self.path.read_bytes()
        store.preferences.appearance = "Dark"
        with patch("romprepper.config.os.fsync", side_effect=OSError("sync failed")):
            with self.assertRaises(OSError):
                store.save()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(list(self.path.parent.glob(".settings-*.json")))
        store.save()
        self.assertEqual(SettingsStore(self.path).preferences.appearance, "Dark")

    def test_concurrent_session_cannot_clobber_preferences(self):
        first = SettingsStore(self.path)
        second = SettingsStore(self.path)
        first.preferences.appearance = "Dark"
        first.save()
        second.preferences.appearance = "Light"
        with self.assertRaises(OSError):
            second.save()
        self.assertEqual(SettingsStore(self.path).preferences.appearance, "Dark")
