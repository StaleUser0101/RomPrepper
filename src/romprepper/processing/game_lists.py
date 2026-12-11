"""Read-only filename previews and verified CSV publication."""

import codecs
import csv
import hashlib
import io
import os
import re
import stat
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .files import (
    FileStamp, UnsafePath, absolute, create_destination_directory, directory_identity,
    free_bytes, is_operation_temporary, open_directory, publish_output, stamp_at,
)
from .game_folders import inspect_playlist, is_game_folder
from .plans import Plan
from .replacement import Replacement, capture_replacement, is_recovery_directory

EXTENSION = re.compile(r"\.?[^\W_][\w+-]*")
REPLACEMENT_NOTICE = "This CSV exists. Confirm replacement to preserve the previous file for recovery, or choose another filename."


class FilterMode(StrEnum):
    OFF = "No filter"
    INCLUDE = "Include"
    EXCLUDE = "Exclude"


def parse_extensions(text):
    tokens = [token.strip() for token in text.split(",")]
    if not all(EXTENSION.fullmatch(token) for token in tokens):
        raise UnsafePath("Enter comma-separated extensions such as .zip, .chd.")
    return frozenset("." + token.lstrip(".").casefold() for token in tokens)


def output_name(source, custom):
    name = custom or (Path(source).name or "games")
    if (not name.strip() or name in (".", "..") or "/" in name or "\\" in name
            or any(ord(character) < 32 or ord(character) == 127 for character in name)):
        raise UnsafePath("Enter a CSV filename without path separators, traversal, or control characters.")
    name = name if name.lower().endswith(".csv") else name + ".csv"
    try:
        size = len(name.encode("utf-8"))
    except UnicodeError as error:
        raise UnsafePath("Choose a filename that can be encoded in UTF-8.") from error
    if size > 255:
        raise UnsafePath("Choose a CSV filename of at most 255 UTF-8 bytes.")
    return name


@dataclass(frozen=True)
class ListOptions:
    source: Path
    directory: Path
    filename: str = ""
    recursive: bool = False
    include_extensions: bool = True
    remove_duplicates: bool = False
    filter_mode: FilterMode = FilterMode.OFF
    filters: str = ""

    @property
    def output(self):
        return absolute(self.directory) / output_name(absolute(self.source), self.filename)

    def extensions(self):
        if not isinstance(self.filter_mode, FilterMode):
            raise UnsafePath("Choose a supported extension filter.")
        return frozenset() if self.filter_mode is FilterMode.OFF else parse_extensions(self.filters)


@dataclass(frozen=True)
class OutputLocation:
    anchor: Path
    identity: tuple[int, int]
    existing: FileStamp | None


def inspect_output(output, *, directory_only=False):
    directories = (output, *output.parents) if directory_only else output.parents
    for directory in directories:
        try:
            with open_directory(directory) as fd:
                if not os.access(".", os.W_OK | os.X_OK, dir_fd=fd, effective_ids=True):
                    raise UnsafePath("The output folder or its nearest existing parent is not writable.")
                return OutputLocation(directory, directory_identity(fd),
                                      stamp_at(fd, output.name) if not directory_only and directory == output.parent else None)
        except FileNotFoundError:
            continue
        except OSError as error:
            raise UnsafePath(f"Could not open the output folder {directory}: {error.strerror}") from error
        except UnsafePath as error:
            raise UnsafePath(f"Invalid output location {output}: {error}") from error
    raise UnsafePath("Could not find an existing parent of the output folder.")


@dataclass
class Discovery:
    records: list
    root_identity: tuple[int, int]
    discovered: int
    filtered: int
    skipped: int
    warnings: tuple[str, ...]


def scan_files(options, cancellation, report=lambda _count: None):
    """Gather eligible basenames and metadata from a symlink-free traversal."""
    source, output = absolute(options.source), options.output
    extensions = options.extensions()
    records, warnings = [], []
    discovered = filtered = skipped = total_seen = warning_count = 0

    def skip(message):
        nonlocal skipped, warning_count
        skipped += 1
        warning_count += 1
        if len(warnings) < 12:
            warnings.append(message)

    with open_directory(source) as root:
        root_identity = directory_identity(root)
    directories = [(source, root_identity)]
    def add_game(folder, identity):
        nonlocal discovered, filtered
        discovered += 1
        try:
            folder.name.encode("utf-8")
            playlist = inspect_playlist(folder, cancellation)
            with open_directory(folder) as fd:
                if directory_identity(fd) != identity:
                    raise UnsafePath("Game folder changed during scanning")
        except (OSError, UnsafePath, UnicodeError) as error:
            skip(f"Invalid game folder {folder}: {error}")
            return
        if ((options.filter_mode is FilterMode.INCLUDE and ".m3u" not in extensions)
                or (options.filter_mode is FilterMode.EXCLUDE and ".m3u" in extensions)):
            filtered += 1
            return
        records.append((str(folder.relative_to(source)), folder.name, (identity, playlist)))

    if is_game_folder(source.name):
        add_game(source, root_identity)
        directories.clear()
    output_parent, output_filename = output.parent, output.name
    while directories:
        cancellation.check()
        directory, expected = directories.pop()
        prefix = "" if directory == source else f"{directory.relative_to(source)}/"
        contains_output = directory == output_parent
        try:
            with open_directory(directory) as fd, os.scandir(fd) as children:
                if directory_identity(fd) != expected:
                    raise UnsafePath(f"Source folder changed during scanning: {directory}")
                for item in children:
                    cancellation.check()
                    total_seen += 1
                    if total_seen % 256 == 0:
                        report(discovered)
                    if is_operation_temporary(item.name):
                        continue
                    try:
                        metadata = item.stat(follow_symlinks=False)
                    except OSError as error:
                        skip(f"Could not inspect {directory / item.name}: {error.strerror}")
                        continue
                    if stat.S_ISDIR(metadata.st_mode):
                        identity = metadata.st_dev, metadata.st_ino
                        if is_game_folder(item.name):
                            add_game(directory / item.name, identity)
                        elif options.recursive and not is_recovery_directory(item.name):
                            directories.append((directory / item.name, identity))
                        continue
                    if not stat.S_ISREG(metadata.st_mode):
                        skip(f"Skipped symbolic link or non-regular entry: {directory / item.name}")
                        continue
                    discovered += 1
                    if contains_output and item.name == output_filename:
                        skipped += 1
                        continue
                    stem, suffix = os.path.splitext(item.name)
                    match = suffix.casefold() in extensions
                    if ((options.filter_mode is FilterMode.INCLUDE and not match)
                            or (options.filter_mode is FilterMode.EXCLUDE and match)):
                        filtered += 1
                        continue
                    try:
                        item.name.encode("utf-8")
                    except UnicodeError:
                        skip(f"Skipped filename that cannot be represented in UTF-8: {str(directory / item.name)!r}")
                        continue
                    row = item.name if options.include_extensions else stem
                    records.append((prefix + item.name, row, FileStamp.from_stat(metadata)))
        except OSError as error:
            if directory == source:
                raise
            skip(f"Could not scan {directory}: {error.strerror}")
    with open_directory(source) as fd:
        if directory_identity(fd) != root_identity:
            raise UnsafePath("The source folder changed during scanning.")
    cancellation.check()
    if warning_count > len(warnings):
        warnings.append(f"{warning_count - len(warnings)} additional skipped entries had warnings.")
    report(discovered)
    return Discovery(records, root_identity, discovered, filtered, skipped, tuple(warnings))


def _fingerprint(scan, cancellation):
    digest = hashlib.sha256()
    scan.records.sort(key=lambda entry: entry[0])
    for record in scan.records:
        cancellation.check()
        digest.update(repr(record).encode("utf-8", errors="backslashreplace"))
        digest.update(b"\n")
    return digest.digest()


@dataclass(frozen=True, kw_only=True)
class ListPlan(Plan):
    options: ListOptions
    location: OutputLocation
    source_identity: tuple[int, int]
    fingerprint: bytes
    rows: tuple[str, ...]
    discovered: int
    filtered: int
    skipped: int
    duplicates: int
    removed: int
    warnings: tuple[str, ...]
    replacement: Replacement | None

    @property
    def output(self):
        return self.options.output

    def approve_replacement(self):
        return (self.id, self.replacement) if self.replacement is not None else None

    def revalidate(self, cancellation, authorization=None, *, available_dependencies=frozenset()):
        cancellation.check()
        if self.replacement is not None and authorization != self.approve_replacement():
            raise UnsafePath("CSV replacement requires explicit confirmation for this preview.")
        if inspect_output(self.output) != self.location:
            raise UnsafePath("The output location changed. Preview the list again or select a new filename.")


def prepare_list(options, cancellation, report=lambda _count: None):
    output = options.output
    location = inspect_output(output)
    replacement = (capture_replacement(output, location.existing, cancellation)
                   if location.existing is not None else None)
    scan = scan_files(options, cancellation, report)
    fingerprint = _fingerprint(scan, cancellation)
    rows = tuple(sorted((record[1] for record in scan.records), key=lambda name: (name.casefold(), name)))
    cancellation.check()
    unique = tuple(dict.fromkeys(rows))
    duplicates = len(rows) - len(unique)
    return ListPlan(
        root=absolute(options.directory), entries=(), options=options, location=location, replacement=replacement,
        source_identity=scan.root_identity, fingerprint=fingerprint,
        rows=unique if options.remove_duplicates else rows,
        discovered=scan.discovered, filtered=scan.filtered, skipped=scan.skipped,
        duplicates=duplicates, removed=duplicates if options.remove_duplicates else 0, warnings=scan.warnings,
    )


def _write_and_verify(stream, rows, cancellation, report):
    stream.write(codecs.BOM_UTF8)
    text = io.TextIOWrapper(stream, encoding="utf-8", newline="")
    try:
        writer = csv.writer(text)
        for index, row in enumerate(rows, 1):
            cancellation.check()
            writer.writerow((row,))
            if index % 256 == 0:
                report("Writing CSV", index, len(rows) * 2)
        text.flush()
    finally:
        text.detach()
    stream.seek(0)
    _verify_csv(stream, rows, cancellation, report)


def _verify_csv(stream, rows, cancellation, report):
    if stream.read(len(codecs.BOM_UTF8)) != codecs.BOM_UTF8:
        raise UnsafePath("CSV verification failed: missing UTF-8 BOM.")
    text = io.TextIOWrapper(stream, encoding="utf-8", newline="")
    try:
        reader = csv.reader(text, strict=True)
        for index, expected in enumerate(rows, 1):
            cancellation.check()
            if next(reader, None) != [expected]:
                raise UnsafePath(f"CSV verification failed at row {index}.")
            if index % 256 == 0:
                report("Verifying CSV", len(rows) + index, len(rows) * 2)
        if next(reader, None) is not None:
            raise UnsafePath("CSV verification failed: extra rows.")
        cancellation.check()
    except (csv.Error, UnicodeError) as error:
        raise UnsafePath(f"CSV verification failed: {error}") from error
    finally:
        text.detach()


def create_list(plan, cancellation, report=lambda _phase, _items, _total: None, *,
                authorization=None, on_recovery=lambda _path: None):
    plan.revalidate(cancellation, authorization)
    live = scan_files(plan.options, cancellation, lambda count: report("Checking source", count, None))
    if (live.root_identity != plan.source_identity or _fingerprint(live, cancellation) != plan.fingerprint
            or (live.discovered, live.filtered, live.skipped) != (plan.discovered, plan.filtered, plan.skipped)):
        raise UnsafePath("The source changed after preview. Preview the list again.")
    plan.revalidate(cancellation, authorization)
    output, location = plan.output, plan.location
    needed = len(codecs.BOM_UTF8)
    for row in plan.rows:
        cancellation.check()
        needed += len(row.encode("utf-8")) + 2
        if any(char in row for char in ',"\r\n'):
            needed += 2 + row.count('"')
    with open_directory(location.anchor) as ancestor:
        if directory_identity(ancestor) != location.identity:
            raise UnsafePath("The output folder changed. Preview the list again.")
        if free_bytes(ancestor) < needed:
            raise UnsafePath("Insufficient storage for the game list.")
    identity = location.identity
    if output.parent != location.anchor:
        identity = create_destination_directory(location.anchor, output.parent, cancellation,
                                                root_identity=location.identity)
    report("Writing CSV", 0, len(plan.rows) * 2)
    recovery = publish_output(output, location.existing, identity, cancellation,
                              lambda stream: _write_and_verify(stream, plan.rows, cancellation, report),
                              replacement=authorization is not None, approval=plan.replacement)
    if recovery is not None:
        on_recovery(recovery)
    report("Saved verified CSV", len(plan.rows) * 2, len(plan.rows) * 2)
    return output
