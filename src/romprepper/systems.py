"""Game system schema, validation, and read-only import review."""

import configparser
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from enum import StrEnum
from importlib.resources import files
from pathlib import Path
from unicodedata import category, normalize
from uuid import NAMESPACE_URL, UUID, uuid5

from .processing.cancellation import Cancellation
from .processing.files import (
    absolute, contained, directory_identity, open_directory, publish_output, regular_reader, stamp_at,
)

SCHEMA_VERSION = 1
MAX_IMPORT_BYTES = 4 * 1024 * 1024
EXTENSION = re.compile(r"\.[a-zA-Z0-9][a-zA-Z0-9_+-]*(?:\.[a-zA-Z0-9][a-zA-Z0-9_+-]*)*")
LEGACY_KEYS = {"name", "destination", "preferred_types", "special_instructions"}


class SystemDefinitionError(ValueError):
    """The collection cannot be used safely."""


class UnsupportedSchema(SystemDefinitionError):
    """An incompatible system document is read-only."""


class ArchiveMethod(StrEnum):
    EXTRACT = "extract"
    KEEP = "keep_intact"

    @property
    def label(self):
        return "Extract archives" if self is ArchiveMethod.EXTRACT else "Keep archives intact"


@dataclass(frozen=True)
class GameSystem:
    id: str
    name: str
    destination: str
    extensions: tuple[str, ...]
    method: ArchiveMethod

    @property
    def search_text(self):
        return match_key(" ".join((self.name, self.destination, *self.extensions, self.method.label)))

    @property
    def matching_extensions(self):
        return tuple(extension.lower() for extension in self.extensions)

    def destination_under(self, root):
        validate_system(self)
        return contained(root, Path(root) / self.destination)


def match_key(value):
    return normalize("NFKC", value).casefold()


def split_extensions(value):
    return tuple(part.strip() for part in value.split(",")) if value.strip() else ()


def _unsafe_characters(value, *, folder=False):
    forbidden = {"Cc", "Cs", "Zl", "Zp"}
    if folder:
        forbidden.add("Cf")
    return any(category(char) in forbidden for char in value)


def validate_system(system):
    try:
        if str(UUID(system.id)) != system.id:
            raise ValueError
    except (AttributeError, TypeError, ValueError) as error:
        raise SystemDefinitionError("System identity must be a canonical UUID.") from error
    if not isinstance(system.name, str) or not system.name.strip() or _unsafe_characters(system.name):
        raise SystemDefinitionError("Enter a nonempty system name without control characters.")
    folder = system.destination
    if not isinstance(folder, str) or _unsafe_characters(folder, folder=True):
        raise SystemDefinitionError("Destination folder contains unsafe characters.")
    normalized_folder = match_key(folder)
    if (not folder or folder != folder.strip() or normalized_folder.strip() in ("", ".", "..")
            or any(char in normalized_folder for char in "/\\:") or len(folder.encode("utf-8")) > 255):
        raise SystemDefinitionError("Enter one relative folder name without slashes, traversal, or surrounding spaces.")
    if not isinstance(system.extensions, tuple) or any(
        not isinstance(extension, str) or not EXTENSION.fullmatch(extension)
        for extension in system.extensions
    ):
        raise SystemDefinitionError("Enter comma-separated extensions beginning with a dot, such as .zip, .7z.")
    if not isinstance(system.method, ArchiveMethod):
        raise SystemDefinitionError("Select a supported processing method.")


def collection_conflicts(systems):
    issues = []
    for field, title, key in (("id", "Duplicate system identity", str),
                              ("name", "Duplicate system name", lambda s: match_key(s.strip())),
                              ("destination", "Conflicting destination folder", match_key)):
        counts = Counter(key(getattr(system, field)) for system in systems)
        reported = set()
        for system in systems:
            value = getattr(system, field)
            normalized = key(value)
            if counts[normalized] > 1 and normalized not in reported:
                issues.append(f"{title} — {value}")
                reported.add(normalized)
    return tuple(issues)


@dataclass(frozen=True)
class Review:
    systems: tuple[GameSystem, ...]
    issues: tuple[str, ...] = ()
    invalid_count: int = 0

    def require_valid(self):
        if self.issues:
            raise SystemDefinitionError("\n".join(self.issues))
        return self.systems


def _decode_entry(entry):
    if not isinstance(entry, dict) or set(entry) != {"id", "name", "destination", "extensions", "method"}:
        raise SystemDefinitionError("Expected id, name, destination, extensions, and method.")
    if not isinstance(entry["extensions"], list):
        raise SystemDefinitionError("Extensions must be a JSON array.")
    try:
        method = ArchiveMethod(entry["method"])
    except (TypeError, ValueError) as error:
        raise SystemDefinitionError(f"Unsupported processing method {entry['method']!r}.") from error
    return GameSystem(entry["id"], entry["name"], entry["destination"], tuple(entry["extensions"]), method)


def _review_entries(entries):
    systems, issues = [], []
    for title, create in entries:
        try:
            system = create()
            validate_system(system)
        except SystemDefinitionError as error:
            issues.append(f"{title} — {error}")
        else:
            systems.append(system)
    return Review(tuple(systems), (*issues, *collection_conflicts(systems)), len(issues))


def review_native(document):
    if not isinstance(document, dict) or type(document.get("schema_version")) is not int:
        raise SystemDefinitionError("Expected a versioned game systems document.")
    if document["schema_version"] != SCHEMA_VERSION:
        raise UnsupportedSchema("This game systems schema version is unsupported.")
    if set(document) != {"schema_version", "systems"} or not isinstance(document["systems"], list):
        raise SystemDefinitionError("Expected a systems array.")
    return _review_entries((f"Item {index}", lambda entry=entry: _decode_entry(entry))
                           for index, entry in enumerate(document["systems"], 1))


def encode_systems(systems):
    systems = tuple(systems)
    for system in systems:
        validate_system(system)
    conflicts = collection_conflicts(systems)
    if conflicts:
        raise SystemDefinitionError("\n".join(conflicts))
    entries = []
    for system in systems:
        entry = asdict(system)
        entry["extensions"] = list(system.extensions)
        entry["method"] = system.method.value
        entries.append(entry)
    return {"schema_version": SCHEMA_VERSION, "systems": entries}


def _legacy_entry(section):
    if set(section) != LEGACY_KEYS:
        raise SystemDefinitionError("Expected name, destination, preferred_types, and special_instructions.")
    instruction = section["special_instructions"]
    if instruction.casefold() not in ("", "no_extract"):
        raise SystemDefinitionError(f"Unsupported legacy instruction {instruction!r}. It remains in the original INI.")
    name, destination = section["name"], section["destination"]
    identity = uuid5(NAMESPACE_URL, f"romprepper:legacy:{name}\0{destination}")
    return GameSystem(str(identity), name, destination, split_extensions(section["preferred_types"]),
                      ArchiveMethod.KEEP if instruction else ArchiveMethod.EXTRACT)


def review_legacy(text):
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error as error:
        raise SystemDefinitionError(f"Invalid legacy INI — {error}") from error
    if parser.defaults() or not parser.sections():
        raise SystemDefinitionError("Expected legacy system sections without inherited defaults.")

    def decode(name):
        if not re.fullmatch(r"system\.\d+", name):
            raise SystemDefinitionError("Unsupported legacy section name.")
        return _legacy_entry(parser[name])

    return _review_entries((name, lambda name=name: decode(name)) for name in parser.sections())


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SystemDefinitionError(f"Duplicate JSON field {key!r}.")
        result[key] = value
    return result


def read_import(path):
    # Read one selected regular file without loading an unbounded document.
    try:
        with regular_reader(absolute(path)) as (stream, stamp):
            if stamp.size > MAX_IMPORT_BYTES:
                raise SystemDefinitionError("The system definition file exceeds 4 MiB.")
            data = stream.read(MAX_IMPORT_BYTES + 1)
        if len(data) > MAX_IMPORT_BYTES:
            raise SystemDefinitionError("The system definition file exceeds 4 MiB.")
        source = data.decode("utf-8-sig")
        return review_legacy(source) if Path(path).suffix.casefold() == ".ini" else review_native(json.loads(source, object_pairs_hook=_unique_object))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise SystemDefinitionError(f"Could not read system definitions — {error}") from error


def default_systems():
    resource = files("romprepper").joinpath("default-systems.json")
    return review_native(json.loads(resource.read_text(encoding="utf-8"))).require_valid()


def export_systems(systems, path, *, confirm_replace, on_recovery=lambda _path: None):
    from .processing.replacement import capture_replacement

    path = absolute(path)
    if path.suffix.casefold() != ".json":
        raise SystemDefinitionError("System exports require a .json file.")
    payload = (json.dumps(encode_systems(systems), ensure_ascii=False, indent=2) + "\n").encode()
    if len(payload) > MAX_IMPORT_BYTES:
        raise SystemDefinitionError("The collection exceeds the 4 MiB export limit.")
    with open_directory(path.parent) as parent:
        identity = directory_identity(parent)
        previous = stamp_at(parent, path.name)
    token = Cancellation()
    approval = capture_replacement(path, previous, token) if previous is not None else None
    if approval is not None and not confirm_replace(path):
        return False
    def write_verified(stream):
        stream.write(payload)
        stream.seek(0)
        if stream.read(len(payload) + 1) != payload:
            raise SystemDefinitionError("Export verification failed.")

    recovery = publish_output(path, previous, identity, token, write_verified,
                              replacement=approval is not None, approval=approval)
    if recovery is not None:
        on_recovery(recovery)
    return True


def development_legacy_path():
    """Only auto-discover the INI beside this source checkout."""
    root = Path(__file__).resolve().parents[2]
    if (root / ".git").exists() and (root / "pyproject.toml").is_file() and (root / "rom_processor.py").is_file():
        return root / "emu_rom_processor.ini"
    return None
