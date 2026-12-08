"""Read-only system extraction plans and verified member-by-member publication."""

import errno
import json
import os
import re
import tempfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from ..dependencies import Availability, UTILITIES, detect
from ..systems import ArchiveMethod, GameSystem
from .cancellation import Cancelled
from .files import (
    CHUNK_SIZE, FileStamp, PublishedOutputError, UnsafePath, _filesystem_type,
    _validate_destination_name, _validate_destination_size, absolute, directory_identity,
    is_operation_temporary, open_directory, publish_output, snapshot, stamp_at, stream_hash,
)
from .game_lists import inspect_output
from .game_transfer import Candidate, _capacity, _case_check, _directory_parent, conflicting_paths
from .operations import Progress, Result, State
from .plans import Action, Entry, Plan, Request, execute_copy
from .processes import ProcessFailure, archive_worker_command, run_process
from .replacement import (
    RECOVERY_RESERVE, capture_replacement, check_replacement_capabilities, is_recovery_directory,
)

from .source_deletion import DeletionApproval, DeletionCancelled, delete_original
from .source_recovery import (
    Original, RecoveryInterrupted, SourceApproval, VerifiedOutput, capture_original, recover_original,
    verify_published,
)

ARCHIVES = {".zip", ".7z"}


@dataclass(frozen=True)
class ExtractOptions:
    source: Path
    destination: Path
    system: GameSystem
    individual: Path | None = None
    recursive: bool = False
    preserve: bool = True
    include_roms: bool = True
    exclude_txt: bool = True
    replace_existing: bool = False
    sevenzip_path: str = ""
    move_sources: bool = False
    delete_sources: bool = False


@dataclass(frozen=True)
class ExtractItem:
    source: Path
    stamp: FileStamp
    action: str
    outputs: tuple[Candidate, ...] = ()
    manifest: tuple[tuple, ...] = ()
    members: tuple[int, ...] = ()
    excluded: tuple[str, ...] = ()
    warning: str = ""
    issue: str = ""
    original: Original | None = None
    recovery_issue: str = ""

    @property
    def allocated(self):
        return sum(output.allocated for output in self.outputs)

    @property
    def expanded(self):
        return sum(self.manifest[index][1] for index in self.members)


@dataclass(frozen=True, kw_only=True)
class ExtractPlan(Plan):
    options: ExtractOptions
    source_identity: tuple[int, int]
    candidates: tuple[ExtractItem, ...]
    capacity: tuple[tuple[int, int], ...]
    staging_capacity: tuple[int, int, int]
    warnings: tuple[str, ...] = ()
    backend: str = ""
    sevenzip: str = ""

    @property
    def initial_selection(self):
        return {index for index, item in enumerate(self.candidates) if not item.issue}

    def source_approval(self, indices):
        """Build the exact scope to present before executing the current preview."""
        selected = tuple(sorted(set(indices)))
        if not set(selected) <= self.initial_selection:
            raise UnsafePath("Select eligible inputs before confirming source recovery")
        approval = DeletionApproval if self.options.delete_sources else SourceApproval
        return approval(self.id, selected, tuple(
            item.original for index in selected if (item := self.candidates[index]).original is not None
        ))

    def shortage(self, indices):
        needed, free = Counter(), dict(self.capacity)
        items = [self.candidates[index] for index in indices]
        for item in items:
            for output in item.outputs:
                needed[output.device] += output.allocated
        device, available, block = self.staging_capacity
        _reserve_staging(items, needed, free, device, available, block)
        return any(size > free[volume] for volume, size in needed.items())

    def revalidate(self, cancellation, authorization=None, *, available_dependencies=frozenset()):
        cancellation.check()
        with open_directory(self.options.source) as source:
            if directory_identity(source) != self.source_identity:
                raise UnsafePath("Source folder changed after preview")


@dataclass(frozen=True)
class ExtractResult(Result):
    recoveries: tuple[str, ...] = ()
    source_recoveries: tuple[str, ...] = ()
    deleted_sources: tuple[str, ...] = ()
    deleted_source_bytes: int = 0


def _archive(source, cancellation, stage=None):
    arguments = archive_worker_command(str(source))
    if stage is not None:
        arguments.append(str(stage))
    # The worker inherits the pinned staging directory as /proc/self/fd/<fd>.
    descriptors = () if stage is None else (int(stage.name),)
    response = run_process(arguments, cancellation, timeout=125, output_limit=8 * 1024**2,
                           check=False, pass_fds=descriptors)
    if response.returncode or response.truncated:
        raise UnsafePath(response.stderr.strip()[:600] or "Archive reader refused the format or resource limit")
    try:
        return json.loads(response.stdout)
    except ValueError as error:
        raise UnsafePath("Archive reader returned invalid metadata") from error


def _reserved(name):
    return (is_recovery_directory(name) or is_operation_temporary(name)
            or re.fullmatch(r"\.romprepper-extract-[a-z0-9_]{8}", name) is not None)


def _discover(options, cancellation, report):
    if options.individual is not None:
        stamp = snapshot(options.individual)
        if stamp is None:
            raise UnsafePath("Selected archive is missing")
        with open_directory(options.individual.parent) as folder:
            identity = directory_identity(folder)
        return [(options.individual, stamp)], (), {identity}
    paths, pending, visited, warnings = [], [options.source], set(), []
    scanned = 0
    while pending:
        cancellation.check()
        folder = pending.pop()
        try:
            with open_directory(folder) as fd, os.scandir(fd) as entries:
                identity = directory_identity(fd)
                if identity in visited:
                    continue
                visited.add(identity)
                for entry in entries:
                    cancellation.check()
                    scanned += 1
                    if scanned % 256 == 0:
                        report(Progress("Scanning files", items=scanned, estimate_remaining=False))
                    if _reserved(entry.name):
                        continue
                    path = folder / entry.name
                    try:
                        if options.recursive and entry.is_dir(follow_symlinks=False):
                            pending.append(path)
                        elif entry.is_symlink():
                            if len(warnings) < 20:
                                warnings.append(f"Skipped symbolic link: {path}")
                        elif entry.is_file(follow_symlinks=False) and (
                            path.suffix.casefold() in ARCHIVES or (options.include_roms and _preferred(path, options))
                        ):
                            paths.append((path, FileStamp.from_stat(entry.stat(follow_symlinks=False))))
                    except (OSError, UnsafePath) as error:
                        if len(warnings) < 20:
                            warnings.append(f"Skipped {path}: {error}")
        except OSError as error:
            if folder == options.source:
                raise
            if len(warnings) < 20:
                warnings.append(f"Skipped {folder}: {error}")
    return sorted(paths), tuple(warnings), visited


def _preferred(path, options):
    extensions = options.system.matching_extensions
    return not extensions or any(path.name.casefold().endswith(extension) for extension in extensions)


def _output(source, stamp, path, size, options, cancellation, names, storage, source_directories):
    location = inspect_output(path)
    nested_individual = (options.individual is not None and options.system.method is ArchiveMethod.EXTRACT
                         and location.anchor != path.parent
                         and location.anchor in (options.source, options.individual.parent))
    if location.identity in source_directories and not nested_individual:
        raise UnsafePath("Output directory aliases the source")
    _case_check(path, location.anchor, cancellation, names)
    request = Request(Action.COPY, source, path, size)
    existing = location.existing
    if existing and not options.replace_existing:
        raise UnsafePath(f"Protected: {path}")
    if existing and (existing.links != 1 or existing.identity == stamp.identity):
        raise UnsafePath(f"Unsafe replacement target: {path}")
    approved = capture_replacement(path, existing, cancellation) if existing else None
    if location.anchor not in storage:
        storage[location.anchor] = _capacity(location.anchor)
    _, block = storage[location.anchor]
    allocated = ((size + block - 1) // block) * block + (RECOVERY_RESERVE if approved else 0)
    return Candidate(Entry(request, stamp, existing, location.identity, size), location.anchor,
                     approved, location.identity[0], allocated)


def _prepare_original(options, item, cancellation):
    if item.source.suffix.casefold() not in ARCHIVES:
        return item
    reason = item.issue or item.warning
    if not reason and item.action == "Extract":
        if item.excluded:
            reason = "TXT members would be excluded."
        elif not options.preserve:
            reason = "Archive member paths must be preserved."
        elif any(directory for _, _, directory in item.manifest):
            reason = "Explicit archive directory entries are not fully preserved."
    if reason:
        return replace(item, recovery_issue=reason)
    try:
        original = capture_original(options.source, item.source, item.stamp, cancellation)
    except (OSError, UnsafePath) as error:
        return replace(item, recovery_issue=str(error))
    return replace(item, original=original)


def prepare_extract(options, cancellation, report=lambda _progress: None):
    individual = absolute(options.individual) if options.individual is not None else None
    options = replace(options, source=absolute(options.source), destination=absolute(options.destination),
                      individual=individual)
    root = options.system.destination_under(options.destination)
    nested_allowed = individual is not None and options.system.method is ArchiveMethod.EXTRACT
    if (options.source.is_relative_to(root) or (not nested_allowed and root.is_relative_to(options.source))
            or any(_reserved(part) for part in options.source.parts)):
        raise UnsafePath("Choose separate source and system destination folders")
    if individual and (not individual.is_relative_to(options.source) or individual.suffix.casefold() not in ARCHIVES
                       or any(_reserved(part) for part in individual.parts)):
        raise UnsafePath("Choose a ZIP or 7z archive inside the source folder")
    with open_directory(options.source) as folder:
        identity = directory_identity(folder)
    location = inspect_output(root, directory_only=True)
    if location.identity == identity and not (nested_allowed and location.anchor == options.source):
        raise UnsafePath("Destination aliases the source directory")
    sources, warnings, source_directories = _discover(options, cancellation, report)
    source_directories.add(identity)
    sevenzip = ""
    backend = "ZIP member reader and libarchive 7z decoder"
    items, names, storage, capacity = [], {}, {}, {}
    for source, stamp in sources:
        cancellation.check()
        archive = source.suffix.casefold() in ARCHIVES
        extracting = archive and options.system.method is ArchiveMethod.EXTRACT
        action = "Extract" if extracting else ("Keep intact" if archive else "Copy ROM")
        parent = root / source.parent.relative_to(options.source) if options.preserve else root
        item = ExtractItem(source, stamp, action)
        try:
            if extracting:
                report(Progress(f"Inspecting {source.name}", items=len(items), total_items=len(sources),
                                estimate_remaining=False))
                manifest = tuple(map(tuple, _archive(source, cancellation)))
                if snapshot(source) != stamp:
                    raise UnsafePath("Archive changed during inspection")
                excluded = tuple(name for name, _, directory in manifest
                                 if not directory and options.exclude_txt and Path(name).suffix.casefold() == ".txt")
                omitted = set(excluded)
                members = tuple(i for i, (name, _, directory) in enumerate(manifest) if not directory and name not in omitted)
                item = replace(item, manifest=manifest, members=members, excluded=excluded)
                if not members:
                    raise UnsafePath("Archive has no publishable files")
                planned = [(parent / (Path(manifest[i][0]) if options.preserve else Path(manifest[i][0]).name),
                            manifest[i][1]) for i in members]
                if options.system.extensions and not any(_preferred(path, options) for path, _ in planned):
                    item = replace(item, warning="No preferred format in planned output")
            else:
                planned = [(parent / source.name, stamp.size)]
            if conflicting_paths(path for path, _ in planned):
                raise UnsafePath("Conflicting output paths within archive")
            for path, _ in planned:
                if not nested_allowed and path.is_relative_to(options.source):
                    raise UnsafePath("Output would enter the source folder")
            outputs = tuple(_output(source, stamp, path, size, options, cancellation, names, storage, source_directories)
                            for path, size in planned)
            for output in outputs:
                available, _ = storage[output.anchor]
                capacity[output.device] = min(available, capacity.get(output.device, available))
            item = replace(item, outputs=outputs)
        except (OSError, UnsafePath, ProcessFailure) as error:
            item = replace(item, issue=str(error))
        items.append(item)
    conflicts = conflicting_paths(output.path for item in items for output in item.outputs)
    items = tuple(replace(item, issue="Conflicting destinations across selected source files")
                  if any(output.key in conflicts for output in item.outputs) else item for item in items)
    if options.move_sources and options.delete_sources:
        raise UnsafePath("Choose one source policy")
    if options.move_sources or options.delete_sources:
        items = tuple(_prepare_original(options, item, cancellation) for item in items)
    if any(item.members and item.original is not None and not item.issue for item in items):
        utility, = detect({"sevenzip": options.sevenzip_path}, cancellation, utilities=(UTILITIES[0],))
        if utility.status is Availability.AVAILABLE:
            sevenzip = utility.path
            backend += " · Supplemental 7-Zip check before source removal"
    temporary = Path(tempfile.gettempdir())
    with open_directory(temporary) as descriptor:
        stage_device = directory_identity(descriptor)[0]
    stage_free, stage_block = _capacity(temporary)
    return ExtractPlan(root=root, entries=tuple(output.entry for item in items for output in item.outputs),
                       options=options, source_identity=identity, candidates=items,
                       capacity=tuple(capacity.items()), staging_capacity=(stage_device, stage_free, stage_block),
                       warnings=warnings, backend=backend, sevenzip=sevenzip)


def _destination_stage(item):
    return all(output.device == item.outputs[0].device for output in item.outputs)


def _reserve_staging(items, needed, free, temporary_device, available, block):
    extra = Counter()
    for item in items:
        if not item.members:
            continue
        if _destination_stage(item):
            # Staged members become the new files. Protected replacement still uses a copy.
            device = item.outputs[0].device
            copies = sum(output.allocated - RECOVERY_RESERVE for output in item.outputs if output.replacement)
        else:
            device = temporary_device
            copies = sum(((item.manifest[i][1] + block - 1) // block) * block for i in item.members)
            free[device] = min(free.get(device, available), available)
        extra[device] = max(extra[device], copies)
    needed.update(extra)


@contextmanager
def _archive_stage(anchor, identity):
    with open_directory(anchor) as parent:
        if identity is not None and directory_identity(parent) != identity:
            raise UnsafePath("Destination ancestor changed before staging")
        folder = Path(tempfile.mkdtemp(prefix=".romprepper-extract-", dir=f"/proc/self/fd/{parent}"))
        fd = os.open(folder.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        stage = Path(f"/proc/self/fd/{fd}")
        private = False
        try:
            metadata = os.fstat(fd)
            private = metadata.st_uid == os.geteuid() and not metadata.st_mode & 0o022
            if not private:
                raise UnsafePath("The destination cannot protect staged output from other writers.")
            yield fd, stage
        finally:
            try:
                if private:
                    # The decoder creates only files. Never recursively remove unexpected entries.
                    for member in stage.iterdir():
                        os.unlink(member.name, dir_fd=fd)
                current = os.stat(folder.name, dir_fd=parent, follow_symlinks=False)
                if (current.st_dev, current.st_ino) == directory_identity(fd):
                    os.rmdir(folder.name, dir_fd=parent)
            finally:
                os.close(fd)


def _write_member(directory, name, digest, stream, cancellation):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as member:
        FileStamp.from_stat(os.fstat(member.fileno()))
        while block := member.read(CHUNK_SIZE):
            cancellation.check()
            stream.write(block)
    stream.flush()
    stream.seek(0)
    if stream_hash(stream, cancellation) != digest:
        raise UnsafePath("Staged archive member failed SHA-256 verification")


def execute_extract(plan, indices, cancellation, report, *, authorization=None, source_approval=None):
    plan.revalidate(cancellation)
    selected = tuple(sorted(set(indices)))
    eligible = plan.initial_selection
    if not selected or any(index not in eligible for index in selected):
        raise UnsafePath("Select eligible files from the current preview")
    rows = tuple(plan.candidates[index] for index in selected)
    expected_approval = plan.source_approval(selected)
    if ((expected_approval.originals and source_approval != expected_approval)
            or (source_approval is not None and source_approval != expected_approval)):
        raise UnsafePath("Source deletion authorization must match the current preview and selection")
    outputs = [output for item in rows for output in item.outputs]
    targets = {output.path for output in outputs if output.replacement}
    if targets and (authorization is None or authorization.plan_id != plan.id or authorization.replacements != targets):
        raise UnsafePath("Confirm exact replacement paths for this preview")
    report(Progress("Checking selected sources and destinations", total_items=len(outputs),
                    estimate_remaining=False, immediate=True))
    needed, free, names, storage = Counter(), {}, {}, {}
    temporary = Path(tempfile.gettempdir())
    with open_directory(temporary) as descriptor:
        stage_device = directory_identity(descriptor)[0]
    stage_free, stage_block = _capacity(temporary)
    for item in rows:
        cancellation.check()
        if snapshot(item.source) != item.stamp:
            raise UnsafePath(f"Source changed after preview: {item.source}")
    checked_replacement_parents = set()
    for output in outputs:
        cancellation.check()
        current = inspect_output(output.path)
        if (current.anchor != output.anchor or current.identity != output.entry.parent_identity
                or current.existing != output.entry.destination):
            raise UnsafePath(f"Destination changed after preview: {output.path}")
        if output.replacement and output.path.parent not in checked_replacement_parents:
            with open_directory(output.path.parent) as descriptor:
                if directory_identity(descriptor) != current.identity:
                    raise UnsafePath(f"Destination changed after preview: {output.path}")
                check_replacement_capabilities(descriptor, cancellation)
            checked_replacement_parents.add(output.path.parent)
        _case_check(output.path, output.anchor, cancellation, names)
        needed[output.device] += output.allocated
        if output.anchor not in storage:
            storage[output.anchor], _ = _capacity(output.anchor)
        free[output.device] = min(free.get(output.device, storage[output.anchor]), storage[output.anchor])
    _reserve_staging(rows, needed, free, stage_device, stage_free, stage_block)
    if any(size > free[device] for device, size in needed.items()):
        raise UnsafePath("Insufficient storage for staged and published output")

    created, completed, recovery, errors = {}, [], [], []
    warnings = list(plan.warnings)
    skipped = [f"{item.source.name}: {item.issue or 'Not selected'}"
               for index, item in enumerate(plan.candidates) if index not in selected]
    extracted = intact = roms = excluded = 0
    cancelled = False
    verified = {}
    source_recovery = []
    deleted = []
    deleted_bytes = 0
    permanent = plan.options.delete_sources

    def progress(current):
        report(Progress(current, items=len(completed), total_items=len(outputs),
                        estimate_remaining=False, immediate=True))

    for number, item in enumerate(rows):
        item_outputs = []

        def publish(stage_fd=None, digests=None):
            for index, output in enumerate(item.outputs):
                cancellation.check()
                _recheck_source(item)
                current = f"Publishing {output.path.name}"
                progress(current)
                parent = _directory_parent(output, cancellation, created)
                try:
                    if stage_fd is None:
                        if output.allocated > _capacity(output.anchor)[0]:
                            raise UnsafePath("Insufficient destination storage before publication")
                        local = Plan(plan.root, (replace(output.entry, parent_identity=parent),), id=plan.id)
                        receipt = execute_copy(local, 0, cancellation, authorization=authorization,
                                               replacement_snapshot=output.replacement)
                    else:
                        key = str(item.members[index])
                        member_stamp = stamp_at(stage_fd, key)
                        if member_stamp is None or member_stamp.size != output.entry.estimated_bytes:
                            raise UnsafePath("Staged member is missing or has the wrong length")
                        arguments = dict(replacement=output.replacement is not None, approval=output.replacement,
                                         recheck=lambda: _recheck_source(item), expected_size=member_stamp.size)

                        def copy_member(stream):
                            _write_member(stage_fd, key, digests[key], stream, cancellation)

                        prepared = None
                        if not output.replacement and member_stamp.device == parent[0]:
                            prepared = (stage_fd, key, digests[key])
                        if prepared is not None:
                            try:
                                receipt = publish_output(output.path, None, parent, cancellation, copy_member,
                                                         prepared=prepared, **arguments)
                            except OSError as error:
                                if error.errno != errno.EXDEV:
                                    raise
                                prepared = None
                        if prepared is None:
                            if output.allocated > _capacity(output.anchor)[0]:
                                raise UnsafePath("Insufficient destination storage before publication")
                            receipt = publish_output(output.path, output.entry.destination, parent, cancellation,
                                                     copy_member, **arguments)
                except PublishedOutputError as error:
                    completed.append(str(output.path))
                    progress(current)
                    if error.recovery:
                        recovery.append(str(error.recovery))
                    raise
                completed.append(str(output.path))
                progress(current)
                if receipt is not None:
                    recovery.append(str(receipt))
                if item.original is not None:
                    output_stamp = snapshot(output.path)
                    if output_stamp is None or output_stamp.size != output.entry.estimated_bytes:
                        raise UnsafePath(f"Published output is missing or changed: {output.path}")
                    digest = item.original.digest if stage_fd is None else digests[key]
                    item_outputs.append(VerifiedOutput(output.path, output_stamp, digest))

        try:
            cancellation.check()
            if item.warning:
                warnings.append(f"{item.source.name}: {item.warning}")
            if item.excluded:
                excluded += len(item.excluded)
                skipped.extend(f"Excluded TXT: {item.source.name} / {name}" for name in item.excluded)
            if item.members:
                for output in item.outputs:
                    with open_directory(output.anchor) as descriptor:
                        if directory_identity(descriptor) != output.entry.parent_identity:
                            raise UnsafePath(f"Destination changed after preview: {output.path}")
                        filesystem = _filesystem_type(descriptor)
                        for part in output.path.relative_to(output.anchor).parts:
                            _validate_destination_name(filesystem, part)
                        _validate_destination_size(filesystem, output.entry.estimated_bytes)
                if plan.sevenzip and item.original is not None:
                    progress(f"Checking archive before source removal: {item.source.name}")
                    run_process(archive_worker_command("--test-tool", plan.sevenzip, str(item.source)),
                                cancellation, timeout=125)
                    _recheck_source(item)
                progress(f"Validating and staging {item.source.name}")
                anchor, identity = temporary, None
                if _destination_stage(item):
                    first = item.outputs[0]
                    anchor, identity = first.anchor, first.entry.parent_identity
                if _capacity(anchor)[0] < item.expanded:
                    raise UnsafePath("Insufficient archive staging storage")
                with _archive_stage(anchor, identity) as (stage_fd, stage):
                    keys = [str(index) for index in item.members]
                    (stage / "manifest.json").write_text(json.dumps({"members": item.manifest, "selected": keys}))
                    digests = _archive(item.source, cancellation, stage)
                    if set(digests) != set(keys) or {member.name for member in stage.iterdir()} != set(keys) | {"manifest.json"}:
                        raise UnsafePath("Unexpected or missing staged archive output")
                    _recheck_source(item)
                    publish(stage_fd, digests)
                extracted += 1
            else:
                publish()
                if item.action == "Keep intact":
                    intact += 1
                else:
                    roms += 1
            if item.original is not None:
                verified[item.source] = tuple(item_outputs)
        except Cancelled as error:
            cancelled = True
            if str(error):
                warnings.append(str(error))
            skipped.extend(f"Cancelled: {entry.source.name}" for entry in rows[number:])
            break
        except (OSError, UnsafePath, ProcessFailure) as error:
            errors.append(f"{item.source.name}: {error}")
    moved = 0
    processing_warned = bool(warnings)
    if plan.options.move_sources or permanent:
        warnings.extend(f"Source kept: {item.source} — {item.recovery_issue}"
                        for item in rows if item.recovery_issue)
    if expected_approval.originals:
        action = "Source deletion" if permanent else "Source recovery"
        if cancelled or errors or processing_warned:
            warnings.append(f"{action} did not start because processing did not finish without unresolved issues.")
        else:
            try:
                cancellation.check()
                # Establish complete publication before any source entry is relocated.
                for original in expected_approval.originals:
                    progress(f"Verifying published files for {original.path.name}")
                    verify_published(verified.get(original.path, ()), cancellation)
            except Cancelled:
                cancelled = True
                warnings.append(f"{action} cancelled before relocation.")
            except (OSError, UnsafePath) as error:
                errors.append(f"{action} did not start: {error}")
            else:
                for item in rows:
                    if item.original is None:
                        continue
                    try:
                        cancellation.check()
                        action = "Deleting verified source" if permanent else "Recovering"
                        progress(f"{action}: {item.source.name}")
                        remove = delete_original if permanent else recover_original
                        receipt = remove(
                            plan.options.source, item.original, verified[item.source], plan.id, item.action,
                            cancellation, approval=source_approval,
                        )
                        if permanent:
                            deleted.append(str(item.source))
                            deleted_bytes += item.stamp.size
                            if receipt.warning:
                                warnings.append(receipt.warning)
                                break
                        else:
                            source_recovery.append(str(receipt))
                            moved += 1
                        if cancellation.requested:
                            raise Cancelled("Cancellation requested after deleting a source" if permanent else
                                            "Cancellation requested after a completed source relocation")
                    except Cancelled as error:
                        cancelled = True
                        if isinstance(error, DeletionCancelled):
                            source_recovery.append(str(error.path))
                        warnings.append(str(error))
                        break
                    except (OSError, UnsafePath) as error:
                        if isinstance(error, RecoveryInterrupted):
                            source_recovery.append(str(error.path))
                        errors.append(f"{action} stopped at {item.source}: {error}")
                        break
    archives = sum(item.source.suffix.casefold() in ARCHIVES for item in rows)
    source_summary = f"{archives:,} source archives preserved"
    if plan.options.move_sources:
        interrupted = len(source_recovery) - moved
        source_summary = (f"{moved:,} original archives moved to recovery · "
                          f"{archives - len(source_recovery):,} selected archives without relocation")
        if interrupted:
            source_summary += f" · {interrupted:,} interrupted relocation"
    if permanent:
        kept = archives - len(deleted) - len(source_recovery)
        source_summary = (f"{len(deleted):,} source archives permanently deleted ({deleted_bytes:,} logical bytes) · "
                          f"{kept:,} kept in place · {len(source_recovery):,} retained in staging")
    protected = sum(item.issue.startswith("Protected:") for item in plan.candidates)
    summary = (f"{extracted:,} archives extracted · {intact:,} archives copied intact · {roms:,} ROMs copied\n"
               f"{len(completed):,} outputs verified · {excluded:,} TXT members excluded · "
               f"{protected:,} protected · {len(errors):,} failed\n"
               + source_summary)
    state = State.CANCELLED if cancelled else State.FAILED if errors else State.WARNINGS if warnings or skipped else State.COMPLETED
    return ExtractResult(tuple(completed), tuple(skipped), tuple(warnings), tuple(errors), summary, state,
                         committed=bool(completed), recoveries=tuple(recovery), source_recoveries=tuple(source_recovery),
                         deleted_sources=tuple(deleted), deleted_source_bytes=deleted_bytes)


def _recheck_source(item):
    if snapshot(item.source) != item.stamp:
        raise UnsafePath("Source changed before publication")
