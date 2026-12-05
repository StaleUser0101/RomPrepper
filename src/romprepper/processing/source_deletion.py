"""Permanent deletion of verified, explicitly authorized, isolated source files."""

import os
from contextlib import ExitStack
from dataclasses import dataclass

from .cancellation import Cancelled
from .files import UnsafePath, directory_identity, snapshot, stamp_at
from .replacement import _digest_at
from .source_recovery import Original, RecoveryInterrupted, isolate_original, verify_published


@dataclass(frozen=True)
class DeletionApproval:
    plan_id: str
    selection: tuple[int, ...]
    originals: tuple[Original, ...]


@dataclass(frozen=True)
class DeletionReceipt:
    warning: str = ""


class DeletionCancelled(Cancelled):
    def __init__(self, path):
        self.path = path
        super().__init__(f"Deletion cancelled. Original retained at {path}")


def delete_original(root, original, outputs, operation_id, method, cancellation, *, approval):
    """Delete only an authorized entry in a newly created private directory."""
    if (not isinstance(approval, DeletionApproval) or approval.plan_id != operation_id
            or original not in approval.originals):
        raise UnsafePath("Permanent deletion requires authorization for this exact original")
    with isolate_original(root, original, outputs, operation_id, method, cancellation) as isolated:
        _verify_isolated(isolated, original, outputs, cancellation)
        return _unlink_isolated(isolated)


def _verify_isolated(isolated, original, outputs, cancellation):
    location, parent, directory, staged = isolated
    try:
        verify_published(outputs, cancellation)
        if _digest_at(directory, "original", staged, cancellation) != original.digest:
            raise UnsafePath("Isolated original changed before deletion")
        visible = os.stat(location.parent.name, dir_fd=parent, follow_symlinks=False)
        if ((visible.st_dev, visible.st_ino) != directory_identity(directory)
                or stamp_at(directory, "original") != staged
                or any(snapshot(output.path) != output.stamp for output in outputs)):
            raise UnsafePath("Source or published output changed before deletion")
        cancellation.check()
    except Cancelled as error:
        raise DeletionCancelled(location) from error


def _unlink_isolated(isolated):
    location, parent, directory, _ = isolated
    # This unlink is the irreversible commit point for this original.
    os.unlink("original", dir_fd=directory)
    try:
        os.fsync(directory)
        for name in ("completed.json", "source.json"):
            os.unlink(name, dir_fd=directory)
        os.fsync(directory)
        current = os.stat(location.parent.name, dir_fd=parent, follow_symlinks=False)
        if (current.st_dev, current.st_ino) != directory_identity(directory):
            raise UnsafePath("Staging directory changed after deletion")
        os.rmdir(location.parent.name, dir_fd=parent)
        os.fsync(parent)
    except (OSError, UnsafePath) as error:
        return DeletionReceipt(f"Source deleted. Staging cleanup or synchronization failed at {location.parent}: {error}")
    return DeletionReceipt()


@dataclass(frozen=True)
class GroupDeletion:
    deleted: tuple[Original, ...]
    retained: tuple[tuple[str, str], ...]
    issue: str = ""
    cancelled: bool = False


def delete_source_group(root, originals, outputs, operation_id, method, cancellation, *,
                        approval, revalidate):
    """Isolate a complete disc set before unlinking in descriptor-first order."""
    if (not isinstance(approval, DeletionApproval) or approval.plan_id != operation_id
            or not originals or not set(originals) <= set(approval.originals)):
        raise UnsafePath("Permanent deletion requires authorization for every original")
    staged, deleted, failed_stage = {}, [], []
    issue = ""
    cancelled = False
    with ExitStack() as stack:
        try:
            for original in originals:
                revalidate(frozenset(staged))
                staged[original.path] = stack.enter_context(isolate_original(
                    root, original, outputs, operation_id, method, cancellation, related=originals))
            for original in originals:
                _verify_isolated(staged[original.path], original, outputs, cancellation)
            for original in originals:
                revalidate(frozenset(staged))
                _verify_isolated(staged[original.path], original, outputs, cancellation)
                result = _unlink_isolated(staged[original.path])
                deleted.append(original)
                if result.warning:
                    issue = result.warning
                    break
        except Cancelled as error:
            issue, cancelled = str(error), True
        except (OSError, UnsafePath) as error:
            issue = str(error)
            if isinstance(error, RecoveryInterrupted):
                failed_stage.append((str(original.path), str(error.path)))
    retained = [(str(path), str(stage[0])) for path, stage in staged.items()
                if not any(original.path == path for original in deleted)]
    return GroupDeletion(tuple(deleted), tuple(retained + failed_stage), issue, cancelled)
