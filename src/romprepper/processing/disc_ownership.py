"""Conservative, recursive disc reference evidence within an approved directory."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .disc_images import _lines
from .files import (
    UnsafePath, absolute, contained, directory_identity, is_operation_temporary,
    open_directory, regular_reader, snapshot,
)
from .replacement import is_recovery_directory
from .source_recovery import capture_original

DESCRIPTORS = frozenset({".cue", ".gdi"})
CUE_DIRECTIVES = frozenset({
    "TRACK", "INDEX", "PREGAP", "POSTGAP", "REM", "TITLE", "PERFORMER", "SONGWRITER",
    "ISRC", "CATALOG", "FLAGS",
})


def reserved(name):
    return (is_recovery_directory(name) or is_operation_temporary(name)
            or re.fullmatch(r"\.romprepper-(?:chd|extract|iso)-[a-z0-9_]{8}", name) is not None)


def source_boundary(folder, image):
    root = absolute(folder or (image.parent if image else ""))
    if image:
        contained(root, image)
    return root


def _reference_names(path, stamp):
    with regular_reader(path, stamp) as (stream, _):
        lines = _lines(stream)
    paths = []
    if path.suffix.casefold() == ".cue":
        for line in lines:
            name, *parts = line.split(maxsplit=1)
            name = name.upper()
            if name == "FILE":
                match = re.fullmatch(r'(?:"([^"]+)"|([^\s"]+))\s+\S+', parts[0] if parts else "")
                if not match:
                    raise UnsafePath("Unrecognized CUE FILE reference")
                paths.append(match[1] or match[2])
            elif name == "CDTEXTFILE":
                match = re.fullmatch(r'(?:"([^"]+)"|([^\s"]+))', parts[0] if parts else "")
                if not match:
                    raise UnsafePath("Unrecognized CUE CDTEXTFILE reference")
                paths.append(match[1] or match[2])
            elif name not in CUE_DIRECTIVES:
                raise UnsafePath(f"Unrecognized CUE reference directive: {name}")
    else:
        if not lines or not re.fullmatch(r"[1-9][0-9]?", lines[0]) or int(lines[0]) != len(lines) - 1:
            raise UnsafePath("Unrecognized GDI track count")
        for line in lines[1:]:
            match = re.fullmatch(r'\d+\s+\d+\s+\d+\s+\d+\s+(?:"([^"]+)"|([^\s"]+))\s+\d+', line)
            if not match:
                raise UnsafePath("Unrecognized GDI track reference")
            paths.append(match[1] or match[2])
    if not paths:
        raise UnsafePath("No track references could be established")
    return paths


def _target(root, descriptor, name):
    if any(ord(char) < 32 or char in '\\:"' for char in name) or Path(name).is_absolute():
        raise UnsafePath(f"Ambiguous or absolute reference: {name}")
    # Walk each component, even when a later ".." backs out of it. A
    # symlink followed by ".." has different semantics from lexical collapse.
    path = descriptor.parent
    parts = name.split("/")
    for index, part in enumerate(parts):
        if part == "..":
            if path == root:
                raise UnsafePath(f"Reference escapes source boundary: {name}")
            path = path.parent
        elif part not in {"", "."}:
            path /= part
        if index < len(parts) - 1:
            with open_directory(path):
                pass
    contained(root, path)
    if any(reserved(part) for part in path.relative_to(root).parts):
        raise UnsafePath("Track reference enters private application storage")
    stamp = snapshot(path)
    if stamp is None:
        raise UnsafePath(f"Missing or ambiguous track reference: {name}")
    return path, stamp


@dataclass(frozen=True)
class Ownership:
    directories: tuple
    descriptors: tuple
    issues: tuple[str, ...]

    def originals(self, root, image, inputs, cancellation):
        if self.issues:
            raise UnsafePath(self.issues[0])
        identities = {stamp.identity for _, stamp in inputs}
        for descriptor, stamp, tracks in self.descriptors:
            if descriptor != image and (stamp.identity in identities
                                        or any(track.identity in identities for _, track in tracks)):
                raise UnsafePath(f"Shared source reference: {descriptor}")
        return tuple(capture_original(root, path, stamp, cancellation) for path, stamp in inputs)

    def revalidate(self, root, cancellation, *, removed, created):
        current = scan_ownership(root, cancellation)
        if current.issues:
            raise UnsafePath(current.issues[0])
        expected = tuple(entry for entry in self.descriptors if entry[0] not in removed)
        old_directories = dict(self.directories)
        new_directories = dict(current.directories)
        if (current.descriptors != expected
                or any(new_directories.get(path) != identity
                       for path, identity in self.directories)
                or any(path not in old_directories and created.get(path) != identity
                       for path, identity in current.directories)):
            raise UnsafePath("Ownership boundary or descriptor references changed after preview. Refresh the preview.")


def scan_ownership(root, cancellation):
    """Read all descriptor references, including non-convertible CUE/GDI layouts."""
    pending, directories, descriptors, issues, seen = [root], [], [], [], set()
    while pending:
        cancellation.check()
        folder = pending.pop()
        try:
            with open_directory(folder) as handle, os.scandir(handle) as entries:
                identity = directory_identity(handle)
                if identity in seen:
                    raise UnsafePath("Repeated source directory identity")
                seen.add(identity)
                directories.append((folder, identity))
                for entry in entries:
                    cancellation.check()
                    if reserved(entry.name):
                        continue
                    path = folder / entry.name
                    try:
                        if entry.is_symlink():
                            # A directory alias could hide descriptors. Do not follow it.
                            raise UnsafePath("Symbolic link makes ownership uncertain")
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(path)
                        elif path.suffix.casefold() in DESCRIPTORS:
                            stamp = snapshot(path)
                            if stamp is None:
                                raise UnsafePath("Descriptor disappeared during scanning")
                            tracks = tuple(_target(root, path, name) for name in _reference_names(path, stamp))
                            descriptors.append((path, stamp, tracks))
                    except (OSError, UnsafePath) as error:
                        issues.append(f"Ownership scan incomplete at {path}: {error}")
        except (OSError, UnsafePath) as error:
            issues.append(f"Ownership scan incomplete at {folder}: {error}")
    return Ownership(tuple(sorted(directories)), tuple(sorted(descriptors)), tuple(sorted(issues)))
