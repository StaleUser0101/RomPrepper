"""Permanently remove explicitly approved sources after output verification."""

import os
from dataclasses import dataclass

from .cancellation import Cancelled
from .files import UnsafePath, contained, directory_identity, open_directory, snapshot, stamp_at
from . import source_recovery
from .source_recovery import Original


@dataclass(frozen=True)
class DeletionApproval:
    plan_id: str
    selection: tuple[int, ...]
    originals: tuple[Original, ...]


@dataclass(frozen=True)
class DeletionReceipt:
    warning: str = ""


def _check_outputs(outputs, cancellation):
    if not outputs:
        raise UnsafePath("Source deletion requires verified published outputs")
    for output in outputs:
        cancellation.check()
        if snapshot(output.path) != output.stamp:
            raise UnsafePath(f"Published output changed: {output.path}")


def _check_original(parent, path, original):
    source_recovery._check_filesystem(parent)
    if (directory_identity(parent) != original.parent_identity
            or original.stamp.device != original.parent_identity[0]
            or original.stamp.links != 1
            or stamp_at(parent, path.name) != original.stamp):
        raise UnsafePath(f"Source changed after authorization: {path}")


def _unlink_original(root, original, outputs, cancellation):
    path = contained(root, original.path)
    _check_outputs(outputs, cancellation)
    with open_directory(path.parent) as parent:
        cancellation.check()
        _check_original(parent, path, original)
        cancellation.check()
        os.unlink(path.name, dir_fd=parent)
        try:
            os.fsync(parent)
        except OSError as error:
            return DeletionReceipt(f"Source deleted. Its directory could not be synchronized at {path.parent}: {error}")
    return DeletionReceipt()


def delete_original(root, original, outputs, operation_id, cancellation, *, approval):
    """Delete one source from a validated extraction operation."""
    if (not isinstance(approval, DeletionApproval) or approval.plan_id != operation_id
            or original not in approval.originals):
        raise UnsafePath("Permanent deletion requires authorization for this exact original")
    return _unlink_original(root, original, outputs, cancellation)


@dataclass(frozen=True)
class GroupDeletion:
    deleted: tuple[Original, ...]
    issue: str = ""
    cancelled: bool = False


def delete_source_group(root, originals, outputs, operation_id, cancellation, *,
                        approval, revalidate):
    """Validate the complete set before deleting approved paths in descriptor-first order."""
    if (not isinstance(approval, DeletionApproval) or approval.plan_id != operation_id
            or not originals or not set(originals) <= set(approval.originals)):
        raise UnsafePath("Permanent deletion requires authorization for every original")
    removed, deleted = set(), []
    try:
        for original in originals:
            cancellation.check()
            path = contained(root, original.path)
            with open_directory(path.parent) as parent:
                _check_original(parent, path, original)
        for original in originals:
            revalidate(frozenset(removed))
            result = _unlink_original(root, original, outputs, cancellation)
            deleted.append(original)
            removed.add(original.path)
            if result.warning:
                return GroupDeletion(tuple(deleted), issue=result.warning)
        return GroupDeletion(tuple(deleted))
    except Cancelled as error:
        return GroupDeletion(tuple(deleted), issue=str(error), cancelled=True)
    except (OSError, UnsafePath) as error:
        return GroupDeletion(tuple(deleted), issue=str(error))
