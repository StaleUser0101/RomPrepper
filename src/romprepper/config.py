"""Validated preferences with atomic, conflict-aware writes."""

import fcntl
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .catalog import TOOLS
from .dependencies import UTILITY_KEYS
from .systems import (
    SystemDefinitionError, UnsupportedSchema, default_systems, encode_systems,
    read_import, review_native,
)

SCHEMA_VERSION = 1
APPEARANCES = ("System", "Light", "Dark")
DEFAULT_SIZE = (1100, 760)
MINIMUM_SIZE = (900, 600)


def absolute_path(value, allow_empty=True):
    return isinstance(value, str) and (
        (allow_empty and not value) or (value.startswith("/") and "\0" not in value)
    )


@dataclass
class Preferences:
    appearance: str = "System"
    remember_folders: bool = True
    remember_size: bool = True
    remember_tool: bool = False
    startup_tool: str = "extract"
    source_directory: str = ""
    destination_directory: str = ""
    list_directory: str = ""
    last_folders: dict[str, str] = field(default_factory=dict)
    last_tool: str = "extract"
    window_size: list[int] = field(default_factory=list)
    executable_paths: dict[str, str] = field(default_factory=dict)
    game_systems: dict | None = None

    def systems(self):
        if self.game_systems is None:
            return default_systems()
        return review_native(self.game_systems).require_valid()


def decode_settings(data):
    size = data.get("window_size", [])
    folders = data.get("last_folders", {})
    executables = data.get("executable_paths", {})
    boolean_keys = ("remember_folders", "remember_size", "remember_tool")
    path_keys = ("source_directory", "destination_directory", "list_directory")
    defaults = asdict(Preferences())
    tools = {key: data.get(key, defaults[key]) for key in ("startup_tool", "last_tool")}
    # Obsolete workspace choices fall back independently. The original document
    # and unknown keys are preserved until the normal atomic settings save.
    for key, tool in tools.items():
        if tool == "history":
            tools[key] = defaults[key]
    if (
        data.get("appearance", "System") not in APPEARANCES
        or any(not isinstance(tool, str) or tool not in TOOLS for tool in tools.values())
        or any(type(data.get(key, defaults[key])) is not bool for key in boolean_keys)
        or any(not absolute_path(data.get(key, "")) for key in path_keys)
        or not isinstance(folders, dict)
        or not all(absolute_path(value, False) for value in folders.values())
        or not isinstance(executables, dict)
        or any(key not in UTILITY_KEYS or not absolute_path(path, False)
               for key, path in executables.items())
        or not isinstance(size, list)
        or (size and (
            len(size) != 2
            or not all(type(value) is int and 1 <= value <= 16384 for value in size)
        ))
    ):
        raise ValueError("Invalid preference values")
    if data.get("game_systems") is not None:
        review_native(data["game_systems"]).require_valid()
    values = {item.name: data[item.name] for item in fields(Preferences) if item.name in data}
    return Preferences(**(values | tools))


class SettingsStore:
    def __init__(self, path: Path):
        self.path = path
        self.preferences = Preferences()
        self.warning = ""
        self._raw = None
        self._document = {}
        self._safe_to_write = True
        self._invalid = False
        self._backed_up = False
        try:
            self._raw = self._read()
            if self._raw is not None:
                self._load(self._raw)
        except OSError:
            self._safe_to_write = False
            self.warning = "Preferences could not be read. Changes will only apply to this session."
        except (ValueError, RecursionError):
            self._invalid = True
            self.warning = "Preferences are invalid. Using defaults. The original will be backed up before saving."
        self._initial = asdict(self.preferences)

    def _read(self):
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def _load(self, raw):
        data = json.loads(raw)
        if not isinstance(data, dict) or type(data.get("schema_version")) is not int:
            raise ValueError("Invalid preference schema")
        if data["schema_version"] != SCHEMA_VERSION:
            self._safe_to_write = False
            self.warning = "This preference version is unsupported. Changes will only apply to this session."
            return
        self._document = data
        try:
            self.preferences = decode_settings(data)
        except UnsupportedSchema:
            self.preferences = decode_settings({**data, "game_systems": None})
            self._safe_to_write = False
            self.warning = "The saved game systems require a different app version. Settings are read-only."
        except SystemDefinitionError:
            self.preferences = decode_settings({**data, "game_systems": None})
            self._invalid = True
            self.warning = "Saved game systems are invalid. Defaults are shown. The original settings will be backed up before recovery."

    def migrate_legacy_systems(self, path):
        """Import a complete development INI once, using the normal settings transaction."""
        if path is None or self.preferences.game_systems is not None or self.warning:
            return False
        try:
            review = read_import(path)
        except FileNotFoundError:
            return False
        except (OSError, ValueError) as error:
            self.warning = f"Legacy game systems could not be migrated. {error}"
            return False
        if review.issues:
            preview = "\n".join(review.issues[:3])
            self.warning = ("Legacy game systems need review. The original INI is unchanged. "
                            "Open Game Systems → Import for the full report.\n" + preview)
            return False
        self.preferences.game_systems = encode_systems(review.systems)
        try:
            self.save()
        except OSError as error:
            self.preferences.game_systems = None
            self.warning = f"Legacy game systems could not be saved. {error}"
            return False
        return True

    def save(self, *, reset=False):
        current = asdict(self.preferences)
        if current == self._initial and not (reset and self._invalid):
            return
        if not self._safe_to_write:
            raise OSError("The existing preferences cannot be safely updated.")
        decode_settings(current)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = self.path.with_name(".settings.lock")
        with lock.open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            if self._read() != self._raw:
                raise OSError("Preferences changed in another session. Reopen RomPrepper before saving.")
            if self._invalid and not self._backed_up:
                self._write_temporary(self._raw, "settings.invalid-")
                self._backed_up = True
            document = {**self._document, **current, "schema_version": SCHEMA_VERSION}
            payload = (json.dumps(document, indent=2, ensure_ascii=True) + "\n").encode()
            temporary = self._write_temporary(payload, ".settings-")
            try:
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
            self._document = document
            self._raw = payload
            self._initial = current
            self._invalid = False
            self.warning = ""

    def _write_temporary(self, payload, prefix):
        with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=prefix, suffix=".json", delete=False) as stream:
            path = Path(stream.name)
            try:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            except OSError:
                path.unlink(missing_ok=True)
                raise
        return path
