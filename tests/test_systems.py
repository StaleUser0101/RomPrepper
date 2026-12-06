import configparser
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from romprepper.config import SettingsStore
from romprepper.systems import (
    ArchiveMethod, SystemDefinitionError, collection_conflicts, default_systems, encode_systems,
    export_systems, read_import, review_legacy, review_native, validate_system,
)

class SystemModelTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.path = self.root / "settings.json"
        self.legacy = self.root / "emu_rom_processor.ini"
        # Build a migration fixture from the public system catalog.
        ini = configparser.ConfigParser(interpolation=None)
        for index, system in enumerate(default_systems()):
            ini[f"system.{index}"] = {
                "name": system.name,
                "destination": system.destination,
                "preferred_types": ",".join(system.extensions) if system.destination != "saturn" else "",
                "special_instructions": "no_extract" if system.method is ArchiveMethod.KEEP else "",
            }
        with self.legacy.open("w", encoding="utf-8") as stream:
            ini.write(stream)

    def test_all_defaults_are_exact_and_identities_stable(self):
        ini = configparser.ConfigParser(interpolation=None)
        ini.read(self.legacy, encoding="utf-8")
        systems = default_systems()
        self.assertEqual(len(systems), 27)
        self.assertEqual(len({s.id for s in systems}), 27)
        legacy_systems = read_import(self.legacy).require_valid()
        self.assertEqual(next(s.extensions for s in legacy_systems if s.destination == "saturn"), ())
        expected_defaults = tuple(
            replace(system, extensions=(".chd",)) if system.destination == "saturn" else system
            for system in legacy_systems
        )
        self.assertEqual(systems, expected_defaults)
        for section, system in zip(ini.sections(), systems):
            expected = ini[section]
            self.assertEqual(system.name, expected["name"])
            self.assertEqual(system.destination, expected["destination"])
            expected_formats = ".chd" if system.destination == "saturn" else expected["preferred_types"]
            self.assertEqual(",".join(system.extensions), expected_formats)
            self.assertEqual(system.method, ArchiveMethod.KEEP if expected["special_instructions"] else ArchiveMethod.EXTRACT)
        by_folder = {s.destination: s.extensions for s in systems}
        self.assertEqual([by_folder[key] for key in ("dreamcast", "ngpc", "ps2", "saturn")],
                         [(".chd",), (".ngc",), (".chd",), (".chd",)])

    def test_saved_saturn_formats_survive_reopening(self):
        for extensions in ((), (".cue",)):
            with self.subTest(extensions=extensions):
                store = SettingsStore(self.path)
                systems = tuple(
                    replace(system, extensions=extensions) if system.destination == "saturn" else system
                    for system in default_systems()
                )
                store.preferences.game_systems = encode_systems(systems)
                store.save()
                saved = self.path.read_bytes()
                self.assertEqual(SettingsStore(self.path).preferences.systems(), systems)
                self.assertEqual(self.path.read_bytes(), saved)

    def test_validation_and_non_mutating_destination_preparation(self):
        reference = default_systems()[0]
        for folder in ("", "/tmp", "../roms", "..", "foo/bar", r"foo\bar", "bad\nfolder", "Ｃ：", " ／ "):
            with self.subTest(folder=folder):
                with self.assertRaises(SystemDefinitionError):
                    validate_system(replace(reference, destination=folder))
        for name in ("", " ", "tab\tname"):
            with self.assertRaises(SystemDefinitionError):
                validate_system(replace(reference, name=name))
        for extensions in (("zip",), (".a/..",), ("",), (".a b",)):
            with self.assertRaises(SystemDefinitionError):
                validate_system(replace(reference, extensions=extensions))
        with self.assertRaises(SystemDefinitionError):
            validate_system(replace(reference, method="extract"))
        valid = replace(reference, name="ゲーム", destination="ゲーム", extensions=(".ZIP", ".tar.gz"))
        absolute = valid.destination_under(self.root)
        self.assertEqual(absolute, self.root / "ゲーム")
        self.assertFalse(absolute.exists())
        self.assertEqual(valid.matching_extensions, (".zip", ".tar.gz"))
        self.assertEqual(valid.extensions, (".ZIP", ".tar.gz"))

    def test_conflicts_are_reported_without_merging(self):
        first, second = default_systems()[:2]
        other = replace(second, name=first.name.upper(), destination=first.destination.upper())
        issues = collection_conflicts((first, other))
        self.assertEqual(len(issues), 2)
        self.assertIn("Duplicate system name", issues[0])
        self.assertIn("Conflicting destination folder", issues[1])
        with self.assertRaises(SystemDefinitionError):
            encode_systems((first, other))

    def test_native_round_trip_and_export_replacement_control(self):
        exported = self.root / "systems.json"
        systems = default_systems()[::-1]
        self.assertTrue(export_systems(systems, exported, confirm_replace=lambda _: False))
        self.assertEqual(read_import(exported).require_valid(), systems)
        original = exported.read_bytes()
        self.assertFalse(export_systems((), exported, confirm_replace=lambda _: False))
        self.assertEqual(exported.read_bytes(), original)
        self.assertTrue(export_systems((), exported, confirm_replace=lambda p: p == exported))
        self.assertEqual(read_import(exported).require_valid(), ())

    def test_native_invalid_entries_and_duplicate_keys(self):
        raw = encode_systems(default_systems()[:2])
        raw["systems"][0]["method"] = "shell command"
        report = review_native(raw)
        self.assertEqual((len(report.systems), report.invalid_count), (1, 1))
        self.assertIn("Unsupported processing method", report.issues[0])
        duplicate = self.root / "duplicate.json"
        duplicate.write_text('{"schema_version": 1, "systems": [], "systems": [42]}')
        with self.assertRaisesRegex(SystemDefinitionError, "Duplicate JSON"):
            read_import(duplicate)

    def test_legacy_migration_saves_order_idempotently_and_keeps_original(self):
        with self.legacy.open("a", encoding="utf-8") as stream:
            stream.write("\n[system.40]\nname=User Game System\ndestination=extras\n"
                         "preferred_types=.ZIP\nspecial_instructions=NO_EXTRACT\n")
        original = self.legacy.read_bytes()
        store = SettingsStore(self.path)
        store.preferences.appearance = "Dark"
        store.save()
        self.assertTrue(store.migrate_legacy_systems(self.legacy))
        stored = SettingsStore(self.path)
        self.assertEqual(stored.preferences.systems(), read_import(self.legacy).require_valid())
        self.assertEqual(stored.preferences.systems()[-1].extensions, (".ZIP",))
        self.assertEqual(stored.preferences.systems()[-1].method, ArchiveMethod.KEEP)
        self.assertEqual(stored.preferences.appearance, "Dark")
        stored.preferences.game_systems = encode_systems(())
        stored.save()
        reopened = SettingsStore(self.path)
        self.assertFalse(reopened.migrate_legacy_systems(self.legacy))
        self.assertEqual(reopened.preferences.systems(), ())
        self.assertEqual(self.legacy.read_bytes(), original)

    def test_unknown_instruction_and_malformed_ini_block_migration(self):
        unsupported = self.legacy.read_text().replace("no_extract", "unknown action", 1)
        review = review_legacy(unsupported)
        self.assertEqual(len(review.systems), 26)
        self.assertEqual(review.invalid_count, 1)
        self.assertIn("unknown action", review.issues[0])
        for data in (unsupported, "[unclosed\nname=value"):
            with self.subTest(data=data[:20]):
                self.legacy.write_text(data)
                store = SettingsStore(self.path)
                self.assertFalse(store.migrate_legacy_systems(self.legacy))
                self.assertTrue(store.warning)
                self.assertFalse(self.path.exists())
                self.assertEqual(self.legacy.read_text(), data)
                self.assertEqual(store.preferences.systems(), default_systems())

    def test_invalid_systems_recovery_preserves_other_preferences_and_backup(self):
        original = b'{"schema_version":1,"appearance":"Dark","game_systems":{"schema_version":1,"systems":[23]}}'
        self.path.write_bytes(original)
        store = SettingsStore(self.path)
        self.assertEqual(store.preferences.appearance, "Dark")
        self.assertFalse(store.migrate_legacy_systems(self.legacy))
        self.assertEqual(store.preferences.systems(), default_systems())
        store.preferences.game_systems = encode_systems(default_systems())
        store.save()
        backup, = self.root.glob("settings.invalid-*")
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(SettingsStore(self.path).preferences.appearance, "Dark")

    def test_future_version_cannot_be_overwritten(self):
        original = b'{"schema_version":1,"appearance":"Dark","game_systems":{"schema_version":99,"systems":[]}}'
        self.path.write_bytes(original)
        store = SettingsStore(self.path)
        self.assertFalse(store.migrate_legacy_systems(self.legacy))
        store.preferences.game_systems = encode_systems(())
        with self.assertRaisesRegex(OSError, "safely"):
            store.save()
        self.assertEqual(self.path.read_bytes(), original)

    def test_atomic_failure_and_concurrent_edit_protect_systems(self):
        store = SettingsStore(self.path)
        self.assertTrue(store.migrate_legacy_systems(self.legacy))
        concurrent = SettingsStore(self.path)
        original = self.path.read_bytes()
        store.preferences.game_systems = encode_systems(())
        with patch("romprepper.config.os.replace", side_effect=OSError("injected replace failure")):
            with self.assertRaises(OSError):
                store.save()
        self.assertEqual(self.path.read_bytes(), original)
        store.save()
        concurrent.preferences.game_systems = encode_systems(default_systems()[::-1])
        with self.assertRaisesRegex(OSError, "another session"):
            concurrent.save()
        self.assertEqual(SettingsStore(self.path).preferences.systems(), ())
