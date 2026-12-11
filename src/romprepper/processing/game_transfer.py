"""Read-only CSV transfer planning and source-preserving execution."""

import csv
import io
import os
import secrets
import shutil
import stat
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from .cancellation import Cancelled
from .files import (
    FileStamp, PublishedOutputError, UnsafePath, _filesystem_type, _validate_destination_name, _validate_destination_size,
    absolute, directory_identity, is_operation_temporary, open_directory, publish_output, rename_noreplace,
    regular_reader, snapshot,
)
from .game_folders import GameTree, inspect_playlist, inspect_tree, is_game_folder
from .game_lists import _write_and_verify, inspect_output
from .operations import Progress, Result, State
from .plans import Action, Entry, Plan, Request, execute_copy
from .replacement import RECOVERY_RESERVE, Replacement, capture_replacement, is_recovery_directory

LEGACY_HEADERS = frozenset({
    "filename", "file", "name", "basename", "file_name", "file name", "filename without extension",
})


@dataclass(frozen=True)
class TransferOptions:
    csv_path: Path
    source: Path
    destination: Path
    recursive: bool = True
    preserve: bool = False
    verify: bool = True
    replace_existing: bool = False


def read_requests(path, cancellation):
    rows = []
    with regular_reader(path) as (stream, stamp):
        text = io.TextIOWrapper(stream, encoding="utf-8-sig", newline="")
        try:
            reader = csv.reader(text, strict=True)
            width, column = 1, 0
            first = True
            for row in reader:
                cancellation.check()
                if not row or not any(row):
                    continue
                if first and len(row) > 1:
                    headers = [index for index, value in enumerate(row) if value.strip().casefold() in LEGACY_HEADERS]
                    if len(headers) != 1:
                        raise UnsafePath("Expected one filename per row, or one recognized legacy filename column.")
                    width, column = len(row), headers[0]
                    first = False
                    continue
                first = False
                if len(row) != width:
                    raise UnsafePath(f"CSV line {reader.line_num}: expected {width} column(s).")
                name = row[column]
                if not name:
                    continue
                if "/" in name or "\0" in name or name in (".", ".."):
                    raise UnsafePath(f"CSV line {reader.line_num}: enter a filename without a directory path.")
                rows.append(name)
        except (UnicodeError, csv.Error) as error:
            raise UnsafePath(f"Invalid UTF-8 CSV at line {reader.line_num}: {error}") from error
        finally:
            text.detach()
    return tuple(rows), stamp


def _stem(name):
    return os.path.splitext(name)[0].casefold()


def _reserved(name):
    return is_recovery_directory(name) or is_operation_temporary(name)


def _source_index(options, keys, cancellation, report):
    with open_directory(options.source) as folder:
        root = directory_identity(folder)
    pending = [(options.source, root)]
    directories = {root}
    found, warnings = defaultdict(list), []
    skipped = scanned = 0
    if is_game_folder(options.source.name):
        found[options.source.name.casefold()].append((options.source, None))
        pending.clear()
    while pending:
        cancellation.check()
        path, expected = pending.pop()
        try:
            with open_directory(path) as folder, os.scandir(folder) as listing:
                if directory_identity(folder) != expected:
                    raise UnsafePath(f"Source directory changed: {path}")
                for item in listing:
                    cancellation.check()
                    scanned += 1
                    if scanned % 256 == 0:
                        report(Progress("Indexing source", items=scanned))
                    if _reserved(item.name) or path / item.name == options.csv_path:
                        continue
                    try:
                        if item.is_dir(follow_symlinks=False):
                            if is_game_folder(item.name):
                                if item.name.casefold() in keys:
                                    found[item.name.casefold()].append((path / item.name, None))
                            elif options.recursive:
                                info = item.stat(follow_symlinks=False)
                                identity = info.st_dev, info.st_ino
                                if identity not in directories:
                                    directories.add(identity)
                                    pending.append((path / item.name, identity))
                        elif item.is_file(follow_symlinks=False):
                            key = _stem(item.name)
                            if key in keys:
                                found[key].append((path / item.name, FileStamp.from_stat(item.stat(follow_symlinks=False))))
                        else:
                            skipped += 1
                    except (OSError, UnsafePath) as error:
                        skipped += 1
                        if len(warnings) < 10:
                            warnings.append(f"{path / item.name}: {error}")
        except OSError as error:
            if path == options.source:
                raise
            skipped += 1
            if len(warnings) < 10:
                warnings.append(f"{path}: {error}")
    if skipped:
        warnings.append(f"{skipped:,} source entries or folders skipped.")
    return found, root, tuple(warnings), directories


def _matches(found, name):
    exact = dict(found.get(name.casefold(), ()))
    folders = {path: stamp for path, stamp in exact.items() if stamp is None}
    if folders:
        return folders
    exact.update((path, stamp) for path, stamp in found.get(_stem(name), ()) if stamp is not None)
    return exact


def _case_check(path, anchor, cancellation, cache):
    """Check the existing anchor for aliases of the first planned component."""
    component = path.relative_to(anchor).parts[0]
    names = cache.get(anchor)
    if names is None:
        names = defaultdict(set)
        with open_directory(anchor) as folder, os.scandir(folder) as listing:
            for entry in listing:
                cancellation.check()
                names[entry.name.casefold()].add(entry.name)
        cache[anchor] = names
    variants = names.get(component.casefold(), set())
    if variants - {component}:
        raise UnsafePath(f"Destination case conflict for {anchor / component}")


def _capacity(anchor):
    with open_directory(anchor) as fd:
        info = os.fstatvfs(fd)
    return info.f_bavail * info.f_frsize, info.f_frsize


@dataclass(frozen=True)
class Candidate:
    entry: Entry
    anchor: Path
    replacement: Replacement | None
    device: int
    allocated: int
    groups: tuple[int, ...] = ()
    conflict: bool = False
    tree: GameTree | None = None

    @property
    def size(self):
        return self.entry.estimated_bytes

    @property
    def path(self):
        return self.entry.request.destination

    @property
    def key(self):
        return tuple(part.casefold() for part in self.path.parts)


@dataclass(frozen=True, kw_only=True)
class TransferPlan(Plan):
    options: TransferOptions
    csv_stamp: FileStamp
    source_identity: tuple[int, int]
    requests: tuple[str, ...]
    matches: tuple[tuple[int, ...], ...]
    candidates: tuple[Candidate, ...]
    capacity: tuple[tuple[int, int], ...]
    duplicates: int
    warnings: tuple[str, ...]

    @property
    def missing(self):
        return tuple(name for name, matches in zip(self.requests, self.matches) if not matches)

    @property
    def initial_selection(self):
        return {index for index, row in enumerate(self.candidates)
                if not row.entry.issue and not row.conflict and all(len(self.matches[g]) == 1 for g in row.groups)}

    def shortage(self, indices, capacity=None):
        free = dict(self.capacity) if capacity is None else capacity
        needed = Counter()
        for index in indices:
            row = self.candidates[index]
            needed[row.device] += row.allocated
        return any(required > free.get(device, 0) for device, required in needed.items())

    def revalidate(self, cancellation, authorization=None, *, available_dependencies=frozenset()):
        cancellation.check()
        with open_directory(self.options.source) as folder:
            if directory_identity(folder) != self.source_identity:
                raise UnsafePath("Source directory changed. Preview the transfer again.")
        if snapshot(self.options.csv_path) != self.csv_stamp:
            raise UnsafePath("Game list changed. Preview the transfer again.")


def _candidate(options, source, stamp, cancellation, names, storage, directories):
    relative = source.relative_to(options.source)
    target = options.destination / (relative if options.preserve and relative.parts else source.name)
    if stamp is None:
        return _folder_candidate(options, source, target, cancellation, names, storage, directories)
    request = Request(Action.COPY, source, target, stamp.size)
    location = None
    approval = None
    issue = ""
    allocated = stamp.size
    try:
        if target == options.csv_path:
            raise UnsafePath("Destination is the input game list")
        location = inspect_output(target)
        if location.identity in directories:
            raise UnsafePath("Destination aliases a source directory")
        _case_check(target, location.anchor, cancellation, names)
        existing = location.existing
        if existing and existing.identity == stamp.identity:
            raise UnsafePath("Source and destination are the same file")
        if existing and not options.replace_existing:
            raise UnsafePath("Existing file protected")
        if existing and existing.links != 1:
            raise UnsafePath("Replacement requires a destination without other hard links")
        if existing:
            approval = capture_replacement(target, existing, cancellation)
        if location.anchor not in storage:
            storage[location.anchor] = _capacity(location.anchor)
        _, block = storage[location.anchor]
        allocated = ((stamp.size + block - 1) // block) * block + (RECOVERY_RESERVE if existing else 0)
    except (OSError, UnsafePath) as error:
        issue = str(error)
    identity = location.identity if location else None
    return Candidate(
        Entry(request, stamp, location.existing if location else None, identity, stamp.size, issue),
        location.anchor if location else options.destination, approval, identity[0] if identity else -1, allocated,
    )


def _folder_candidate(options, source, target, cancellation, names, storage, directories):
    location = tree = None
    issue = ""
    size = allocated = 0
    try:
        inspect_playlist(source, cancellation)
        tree = inspect_tree(source, cancellation)
        size = tree.size
        if options.csv_path.is_relative_to(source):
            raise UnsafePath("The game folder contains the input CSV")
        # inspect_output also refuses an existing non-regular entry without following it.
        location = inspect_output(target)
        if location.existing is not None:
            raise UnsafePath("Existing destination protected; select a different destination")
        if location.identity in directories or location.identity in dict(tree.directories).values():
            raise UnsafePath("Destination aliases a source directory")
        _case_check(target, location.anchor, cancellation, names)
        paths = [path for path, _ in (*tree.directories, *tree.files) if path.parts]
        folded = {tuple(part.casefold() for part in path.parts) for path in paths}
        if len(folded) != len(paths):
            raise UnsafePath("Game folder contains case-conflicting names")
        with open_directory(location.anchor) as parent:
            filesystem = _filesystem_type(parent)
            for name in (*target.relative_to(location.anchor).parts, *(path.name for path in paths)):
                cancellation.check()
                _validate_destination_name(filesystem, name)
            for _, stamp in tree.files:
                _validate_destination_size(filesystem, stamp.size)
        if location.anchor not in storage:
            storage[location.anchor] = _capacity(location.anchor)
        _, block = storage[location.anchor]
        allocated = (sum((stamp.size + block - 1) // block for _, stamp in tree.files)
                     + len(tree.directories)) * block
    except (OSError, UnsafePath) as error:
        issue = str(error)
    identity = location.identity if location else None
    request = Request(Action.COPY, source, target, size)
    entry = Entry(request, parent_identity=identity, estimated_bytes=size, issue=issue)
    return Candidate(entry, location.anchor if location else options.destination, None,
                     identity[0] if identity else -1, allocated, tree=tree)


def conflicting_paths(paths):
    paths = tuple(paths)
    keys = [tuple(part.casefold() for part in path.parts) for path in paths]
    counts = Counter(keys)
    conflicts = {key for key, count in counts.items() if count > 1}
    for key in counts:
        for length in range(1, len(key)):
            if key[:length] in counts:
                conflicts.update((key, key[:length]))
    spellings = defaultdict(set)
    for path, key in zip(paths, keys):
        for length in range(1, len(key)):
            spellings[key[:length]].add(path.parts[:length])
    return {key for key in keys if key in conflicts
            or any(len(spellings[key[:length]]) > 1 for length in range(1, len(key)))}


def prepare_transfer(options, cancellation, report=lambda _progress: None):
    options = replace(options, csv_path=absolute(options.csv_path),
                      source=absolute(options.source), destination=absolute(options.destination))
    if any(_reserved(part) for part in options.source.parts):
        raise UnsafePath("Choose a source outside RomPrepper recovery and temporary directories.")
    if options.source.is_relative_to(options.destination) or options.destination.is_relative_to(options.source):
        raise UnsafePath("Choose separate, non-nested source and destination folders.")
    requests, csv_stamp = read_requests(options.csv_path, cancellation)
    keys = {key for name in requests for key in (name.casefold(), _stem(name))}
    found, root, warnings, directories = _source_index(options, keys, cancellation, report)
    # Also refuse aliases of the source through a separately mounted destination.
    probe = inspect_output(options.destination, directory_only=True)
    if probe.identity in directories:
        raise UnsafePath("Source and destination refer to the same directory.")
    matches, rows, lookup, groups = [], [], {}, defaultdict(list)
    names, storage = {}, {}
    seen = set()
    duplicates = 0
    available, _ = _capacity(probe.anchor)
    capacity = {probe.identity[0]: available}
    for group, name in enumerate(requests):
        cancellation.check()
        key = name.casefold()
        # The whole entry may be an extensionless stem containing periods.
        candidates = _matches(found, name)
        indices = []
        for source, stamp in sorted(candidates.items()):
            cancellation.check()
            if source not in lookup:
                lookup[source] = len(rows)
                row = _candidate(options, source, stamp, cancellation, names, storage, directories)
                rows.append(row)
                if row.anchor in storage:
                    available, _ = storage[row.anchor]
                    capacity[row.device] = min(available, capacity.get(row.device, available))
            index = lookup[source]
            groups[index].append(group)
            indices.append(index)
        signature = tuple(indices) or (key,)
        if signature in seen:
            duplicates += 1
        seen.add(signature)
        matches.append(tuple(indices))
    conflicts = conflicting_paths(row.path for row in rows if not row.entry.issue)
    rows = tuple(replace(row, groups=tuple(groups[i]), conflict=row.key in conflicts)
                 for i, row in enumerate(rows))
    return TransferPlan(root=options.destination, entries=tuple(row.entry for row in rows), options=options,
                        csv_stamp=csv_stamp, source_identity=root, requests=requests, matches=tuple(matches),
                        candidates=rows, capacity=tuple(capacity.items()), duplicates=duplicates, warnings=warnings)


def _directory_parent(row, cancellation, created):
    """Create missing descendants while refusing any unexpected directory."""
    path = row.path.parent
    with open_directory(row.anchor) as anchor:
        if directory_identity(anchor) != row.entry.parent_identity:
            raise UnsafePath("Destination ancestor changed")
        fd = os.dup(anchor)
        current = row.anchor
        try:
            for part in path.relative_to(row.anchor).parts:
                cancellation.check()
                current /= part
                if current not in created:
                    _case_check(current, current.parent, cancellation, {})
                    os.mkdir(part, 0o700, dir_fd=fd)
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
                identity = directory_identity(fd)
                if current in created and created[current] != identity:
                    raise UnsafePath("Created destination directory changed")
                created[current] = identity
            return directory_identity(fd)
        finally:
            os.close(fd)


def _copy_game_folder(row, identity, cancellation, progress):
    source = row.entry.request.source
    name = f".romprepper-{secrets.token_hex(16)}.tmp"
    stage = row.path.parent / name
    with open_directory(row.path.parent) as parent:
        if directory_identity(parent) != identity:
            raise UnsafePath("Destination parent changed")
        os.mkdir(name, 0o700, dir_fd=parent)
        staged = os.stat(name, dir_fd=parent, follow_symlinks=False)
        published = False
        try:
            if staged.st_uid != os.geteuid() or staged.st_mode & 0o022:
                raise UnsafePath("Mount options must allow private game staging directories")
            with open_directory(stage) as fd:
                if directory_identity(fd) != (staged.st_dev, staged.st_ino):
                    raise UnsafePath("Game staging directory changed")
            identities = {}
            for relative, _ in row.tree.directories:
                cancellation.check()
                folder = stage / relative
                if relative.parts:
                    with open_directory(folder.parent) as ancestor:
                        if directory_identity(ancestor) != identities[relative.parent]:
                            raise UnsafePath("Game staging directory changed")
                        os.mkdir(relative.name, 0o700, dir_fd=ancestor)
                with open_directory(folder) as fd:
                    identities[relative] = directory_identity(fd)
            copied = 0
            outputs = {}
            for relative, stamp in row.tree.files:
                entry = Entry(Request(Action.COPY, source / relative, stage / relative, stamp.size),
                              stamp, parent_identity=identities[relative.parent], estimated_bytes=stamp.size)
                execute_copy(Plan(stage, (entry,)), 0, cancellation,
                             progress=lambda count, _: progress(copied + count, row.size))
                outputs[relative] = snapshot(stage / relative)
                copied += stamp.size
            expected = GameTree(tuple(identities.items()), tuple(outputs.items()))
            if inspect_tree(stage, cancellation) != expected:
                raise UnsafePath("Verified game staging contents changed")
            if inspect_tree(source, cancellation) != row.tree:
                raise UnsafePath("Game folder contents changed before publication")
            for relative, _ in reversed(row.tree.directories):
                with open_directory(stage / relative) as fd:
                    if directory_identity(fd) != identities[relative]:
                        raise UnsafePath("Game staging directory changed")
                    os.fsync(fd)
            with open_directory(row.path.parent) as current:
                if directory_identity(current) != identity:
                    raise UnsafePath("Destination parent changed")
                _case_check(row.path, row.path.parent, cancellation, {})
                remaining = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if (remaining.st_dev, remaining.st_ino) != (staged.st_dev, staged.st_ino):
                    raise UnsafePath("Game staging directory changed")
                cancellation.check()
                rename_noreplace(parent, name, current, row.path.name)
                published = True
                try:
                    os.fsync(current)
                except OSError as error:
                    raise PublishedOutputError(f"Game folder published but could not be synchronized: {error}") from error
        finally:
            if not published:
                try:
                    remaining = os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    if (remaining.st_dev, remaining.st_ino) == (staged.st_dev, staged.st_ino):
                        shutil.rmtree(name, dir_fd=parent)


@dataclass(frozen=True)
class TransferResult(Result):
    recoveries: tuple[str, ...] = ()


def execute_transfer(plan, indices, cancellation, report, *, authorization=None):
    plan.revalidate(cancellation)
    selected = tuple(sorted(set(indices)))
    if not selected or any(index < 0 or index >= len(plan.candidates) for index in selected):
        raise UnsafePath("Select at least one valid file.")
    rows = tuple(plan.candidates[index] for index in selected)
    if any(row.entry.issue for row in rows) or conflicting_paths(row.path for row in rows):
        raise UnsafePath("Resolve invalid or conflicting selections before transferring.")
    paths = {row.path for row in rows if row.replacement is not None}
    if paths and (authorization is None or authorization.plan_id != plan.id or authorization.replacements != paths):
        raise UnsafePath("Confirm the selected replacements for this preview.")
    keys = {key for name in plan.requests for key in (name.casefold(), _stem(name))}
    live, identity, _, directories = _source_index(plan.options, keys, cancellation, report)
    expected = {row.entry.request.source: row.entry.source for row in plan.candidates}
    matching = {path: stamp for name in plan.requests for path, stamp in _matches(live, name).items()}
    if identity != plan.source_identity or matching != expected:
        raise UnsafePath("Matching source files changed. This preview is stale. Preview again.")
    free, names, sampled = {}, {}, set()
    for row in rows:
        cancellation.check()
        location = inspect_output(row.path)
        source = row.entry.request.source
        if row.tree:
            inspect_playlist(source, cancellation)
            unchanged = inspect_tree(source, cancellation) == row.tree
        else:
            unchanged = snapshot(source) == row.entry.source
        if (not unchanged or location.anchor != row.anchor
                or location.identity in directories or location.identity != row.entry.parent_identity
                or location.existing != row.entry.destination):
            raise UnsafePath(f"Transfer preview is stale for {row.path}. Preview again.")
        _case_check(row.path, row.anchor, cancellation, names)
        if row.anchor not in sampled:
            available, _ = _capacity(row.anchor)
            free[row.device] = min(available, free.get(row.device, available))
            sampled.add(row.anchor)
    if plan.shortage(selected, free):
        raise UnsafePath("Insufficient destination storage. Select fewer files.")

    completed, skipped, warnings, errors, recovery = [], [], list(plan.warnings), [], []
    verified = unverified = processed = 0
    total = sum(row.size for row in rows)
    created = {}
    cancelled = False
    for index, row in enumerate(rows):
        file_bytes = 0

        def progress(count, _total):
            nonlocal file_bytes
            file_bytes = count
            report(Progress(row.path.name, index, len(rows), processed + count, total, estimate_remaining=False))

        try:
            cancellation.check()
            identity = _directory_parent(row, cancellation, created)
            entry = replace(row.entry, parent_identity=identity)
            local = Plan(plan.root, (entry,), id=plan.id)
            room, _ = _capacity(row.path.parent)
            if room < row.allocated:
                raise UnsafePath("Insufficient storage for this file")
            report(Progress(row.path.name, index, len(rows), processed, total, estimate_remaining=False))
            if row.tree:
                _copy_game_folder(row, identity, cancellation, progress)
                receipt = None
            else:
                receipt = execute_copy(
                    local, 0, cancellation, authorization=authorization, verify=plan.options.verify,
                    replacement_snapshot=row.replacement,
                    progress=progress,
                )
            completed.append(str(row.path))
            if row.tree or plan.options.verify or row.replacement:
                verified += 1
            else:
                unverified += 1
            if receipt is not None:
                recovery.append(str(receipt))
        except Cancelled as error:
            cancelled = True
            if str(error) != "Operation cancelled":
                warnings.append(str(error))
            skipped.extend(f"Cancelled: {item.path}" for item in rows[index:])
            break
        except PublishedOutputError as error:
            if row.tree:
                completed.append(str(row.path))
                verified += 1
            errors.append(f"{row.path}: {error}")
        except (OSError, UnsafePath) as error:
            errors.append(f"{row.path}: {error}")
        processed += file_bytes
        report(Progress(row.path.name, index + 1, len(rows), processed, total, estimate_remaining=False))

    selected_set = set(selected)
    for name, candidates in zip(plan.requests, plan.matches):
        if not candidates:
            skipped.append(f"Missing: {name}")
        elif selected_set.isdisjoint(candidates):
            if len(candidates) > 1:
                reason = "Unresolved ambiguity"
            elif plan.candidates[candidates[0]].entry.issue:
                reason = plan.candidates[candidates[0]].entry.issue
            elif plan.candidates[candidates[0]].conflict:
                reason = "Destination conflict"
            else:
                reason = "Unselected"
            skipped.append(f"{reason}: {name}")
    for index, row in enumerate(plan.candidates):
        if index not in selected_set and all(not selected_set.isdisjoint(plan.matches[group]) for group in row.groups):
            skipped.append(f"Candidate not selected: {row.entry.request.source}")
    if skipped:
        warnings.append(f"{len(skipped):,} unresolved or skipped request(s) or file(s).")
    if unverified:
        warnings.append(f"{unverified:,} file(s) copied without content verification.")
    summary = (f"{len(completed):,} copied · {verified:,} verified · {unverified:,} unverified · "
               f"{len(errors):,} failed · {len(plan.missing):,} missing · {len(skipped):,} skipped")
    if recovery:
        summary += "\n" + "\n".join(f"Previous file preserved at {path}" for path in recovery)
    state = State.COMPLETED
    if cancelled:
        state = State.CANCELLED
    elif errors:
        state = State.FAILED
    elif warnings:
        state = State.WARNINGS
    return TransferResult(tuple(completed), tuple(skipped), tuple(warnings), tuple(errors), summary, state,
                          committed=bool(completed), recoveries=tuple(recovery))


def export_missing(plan, path, cancellation, *, confirm_replace, on_recovery):
    path = absolute(path)
    options = plan.options
    if path.is_relative_to(options.source) or path == options.csv_path:
        raise UnsafePath("Choose a report filename outside the source and separate from the input list.")
    location = inspect_output(path)
    if location.anchor != path.parent:
        raise UnsafePath("Choose an existing report directory.")
    approved = (capture_replacement(path, location.existing, cancellation) if location.existing else None)
    if approved is not None and not confirm_replace(path):
        return False
    recovery = publish_output(path, location.existing, location.identity, cancellation,
                              lambda stream: _write_and_verify(stream, plan.missing, cancellation, lambda *_: None),
                              replacement=approved is not None, approval=approved)
    if recovery is not None:
        on_recovery(recovery)
    return True
