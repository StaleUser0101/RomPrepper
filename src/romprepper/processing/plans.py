"""Read-only previews and operation-scoped authorization."""

import hashlib
import os
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

from .files import (
    CHUNK_SIZE, FileStamp, UnsafePath, absolute, contained, directory_identity, free_bytes,
    open_directory, publish_output, regular_reader, snapshot, stamp_at, stream_hash,
)


class Action(StrEnum):
    INSPECT = "inspect"
    COPY = "copy"
    GENERATE = "generate"


@dataclass(frozen=True)
class Request:
    action: Action
    source: Path | None = None
    destination: Path | None = None
    estimated_bytes: int | None = None
    selected: bool = True
    dependency: str | None = None
    proposed_deletion: bool = False


@dataclass(frozen=True)
class Entry:
    request: Request
    source: FileStamp | None = None
    destination: FileStamp | None = None
    parent_identity: tuple[int, int] | None = None
    estimated_bytes: int | None = None
    issue: str = ""
    collision: bool = False

    @property
    def warnings(self):
        return ("Existing output requires replacement approval",) if self.destination else ()


@dataclass(frozen=True)
class Authorization:
    plan_id: str
    replacements: frozenset[Path]
    deletions: frozenset[Path]


@dataclass(frozen=True)
class Plan:
    root: Path | None
    entries: tuple[Entry, ...]
    issues: tuple[str, ...] = ()
    id: str = field(default_factory=lambda: uuid4().hex)

    @property
    def estimated_bytes(self):
        sizes = [entry.estimated_bytes for entry in self.entries if entry.request.selected]
        return None if None in sizes else sum(sizes)

    def authorize(self, *, replacements=(), deletions=()):
        """Call only with the exact paths returned by the confirmation UI."""
        replacements, deletions = frozenset(replacements), frozenset(deletions)
        allowed_replacements = {e.request.destination for e in self.entries
                                if e.request.selected and e.destination is not None}
        allowed_deletions = {e.request.source for e in self.entries
                             if e.request.selected and e.request.proposed_deletion}
        if not replacements <= allowed_replacements or not deletions <= allowed_deletions:
            raise UnsafePath("Authorization must match the previewed paths")
        return Authorization(self.id, replacements, deletions)

    def revalidate(self, cancellation, authorization=None, *, available_dependencies=frozenset()):
        current = preview((entry.request for entry in self.entries), self.root, cancellation,
                          available_dependencies=available_dependencies)
        if current.entries != self.entries:
            raise UnsafePath("Inputs or destinations changed after preview")
        if current.issues:
            raise UnsafePath(current.issues[0])
        for entry in self.entries:
            if not entry.request.selected:
                continue
            if entry.issue:
                raise UnsafePath(entry.issue)
            if entry.destination is not None and not self._approved(
                authorization, "replacements", entry.request.destination
            ):
                raise UnsafePath("Existing output requires replacement approval")

    def _approved(self, authorization, field_name, path):
        return (authorization is not None and authorization.plan_id == self.id
                and path in getattr(authorization, field_name))

    def validate_deletion(self, entry, authorization, cancellation, *, operation_verified, exclusive_source):
        """Validate a future engine's deletion decision without deleting anything."""
        request = entry.request
        cancellation.check()
        if (
            entry not in self.entries or not request.selected or entry.issue or self.issues
            or not request.proposed_deletion or request.action is Action.INSPECT or not operation_verified
            or not exclusive_source or not entry.source or entry.source.links != 1
            or not self._approved(authorization, "deletions", request.source)
            or sum(e.request.source == request.source for e in self.entries) != 1
            or snapshot(request.source) != entry.source
        ):
            raise UnsafePath("Source deletion could not be safely approved")
        cancellation.check()


def _inspect(request, root, collision):
    source = destination = parent = available = None
    estimate = request.estimated_bytes
    issue = ""
    try:
        if not isinstance(request.action, Action):
            raise UnsafePath("Unrecognized planned action")
        if collision:
            raise UnsafePath("Conflicting destination paths")
        if request.source is not None:
            source = snapshot(request.source)
            if source is None:
                raise UnsafePath("Source file is missing")
        if request.action in (Action.INSPECT, Action.COPY) and source is None:
            raise UnsafePath("Source file is required")
        if estimate is not None and (type(estimate) is not int or estimate < 0):
            raise UnsafePath("Invalid storage estimate")
        if request.proposed_deletion and (source is None or request.action is Action.INSPECT):
            raise UnsafePath("This action cannot propose source deletion")
        if request.action is Action.INSPECT:
            if request.destination is not None:
                raise UnsafePath("Read-only inspection cannot have a destination")
            estimate = 0
        else:
            if root is None or request.destination is None:
                raise UnsafePath("An approved destination root and output path are required")
            output = contained(root, request.destination)
            with open_directory(output.parent) as directory:
                parent = directory_identity(directory)
                destination = stamp_at(directory, output.name)
                if source and destination and source.identity == destination.identity:
                    raise UnsafePath("Source and destination refer to the same file")
                if not os.access(".", os.W_OK | os.X_OK, dir_fd=directory, effective_ids=True):
                    raise UnsafePath("Destination directory is not writable")
                available = free_bytes(directory)
            if request.action is Action.COPY:
                estimate = source.size
    except (OSError, UnsafePath) as error:
        issue = str(error)
    return Entry(request, source, destination, parent, estimate, issue, collision), available


def _collect_requests(requests, cancellation):
    collected = []
    for request in requests:
        cancellation.check()
        collected.append(request)
    return collected


def preview(requests, root, cancellation, *, available_dependencies=None):
    """Collect immutable snapshots without creating files or directories."""
    root = absolute(root) if root is not None else None
    requests = _collect_requests(requests, cancellation)
    destinations = Counter(Path(r.destination) for r in requests if r.selected and r.destination is not None)
    conflicting = {
        path for path in destinations
        if destinations[path] > 1 or any(parent in destinations for parent in path.parents)
    }
    # Also mark the planned file that another output would need as a directory.
    conflicting.update(parent for path in tuple(conflicting) for parent in path.parents
                       if parent in destinations)
    entries = []
    required, free = Counter(), {}
    issues = []
    sources = {Path(r.source) for r in requests if r.selected and r.source is not None}
    for request in requests:
        cancellation.check()
        path = Path(request.destination) if request.destination is not None else None
        overlaps = path in conflicting or (
            path in sources and (request.source is None or path != Path(request.source))
        )
        entry, available = _inspect(request, root, request.selected and overlaps)
        entries.append(entry)
        if request.selected and request.dependency and available_dependencies is not None:
            if request.dependency not in available_dependencies:
                issues.append(f"Required dependency unavailable: {request.dependency}")
        if request.selected and not entry.issue and entry.parent_identity is not None:
            device = entry.parent_identity[0]
            required[device] += entry.estimated_bytes or 0
            free[device] = min(available, free.get(device, available))
    if any(required[device] > free[device] for device in required):
        issues.append("Insufficient destination storage")
    return Plan(root, tuple(entries), tuple(dict.fromkeys(issues)))


def execute_copy(plan, index, cancellation, *, authorization=None, progress=None,
                 verify=True, replacement_snapshot=None):
    """Copy a previewed file with streaming equivalence verification."""
    entry = plan.entries[index]
    request = entry.request
    if not request.selected or entry.issue or plan.issues or request.action is not Action.COPY:
        raise UnsafePath("Entry is not a valid selected copy")
    output = contained(plan.root, request.destination)
    with open_directory(output.parent) as parent:
        if entry.source.size > free_bytes(parent):
            raise UnsafePath("Insufficient destination storage")

    replacing = plan._approved(authorization, "replacements", request.destination)
    verify = verify or replacing

    def write(stream):
        digest = hashlib.sha256() if verify else None
        count = 0
        with regular_reader(request.source, entry.source) as (original, _):
            while True:
                cancellation.check()
                block = original.read(CHUNK_SIZE)
                if not block:
                    break
                stream.write(block)
                if digest is not None:
                    digest.update(block)
                count += len(block)
                if progress:
                    progress(count, entry.source.size)
            stream.flush()
            stream.seek(0)
            if count != entry.source.size or os.fstat(stream.fileno()).st_size != count or (digest is not None
                                              and stream_hash(stream, cancellation) != digest.hexdigest()):
                raise UnsafePath("Temporary copy failed equivalence verification")

    def recheck():
        if snapshot(request.source) != entry.source:
            raise UnsafePath("Source changed before publication")

    return publish_output(output, entry.destination, entry.parent_identity, cancellation, write,
                   replacement=replacing, approval=replacement_snapshot, recheck=recheck,
                          expected_size=entry.source.size)
