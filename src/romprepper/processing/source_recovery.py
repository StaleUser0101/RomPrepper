"""Verified same-filesystem recovery of explicitly approved originals."""

import argparse
import json
import os
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .cancellation import Cancellation
from .files import (
    BTRFS_SUPER_MAGIC, DIRECTORY_FLAGS, EXFAT_SUPER_MAGIC, EXT4_SUPER_MAGIC, MSDOS_SUPER_MAGIC,
    FileStamp, UnsafePath, _filesystem_type, absolute, contained,
    directory_identity, free_bytes, open_directory, regular_reader, rename_noreplace, snapshot,
    stamp_at, stream_hash,
)
from .replacement import RECOVERY_RESERVE, _digest_at, _record, copy_verified_recovery

SOURCE_DELETION_FILESYSTEMS = frozenset({BTRFS_SUPER_MAGIC, EXT4_SUPER_MAGIC,
                                         EXFAT_SUPER_MAGIC, MSDOS_SUPER_MAGIC})
MAX_RECOVERY_RECORD = 4 * 1024**2


@dataclass(frozen=True)
class Original:
    path: Path
    stamp: FileStamp
    digest: str
    parent_identity: tuple[int, int]


@dataclass(frozen=True)
class SourceApproval:
    plan_id: str
    selection: tuple[int, ...]
    originals: tuple[Original, ...]


@dataclass(frozen=True)
class VerifiedOutput:
    path: Path
    stamp: FileStamp
    digest: str


class RecoveryInterrupted(UnsafePath):
    def __init__(self, path, error):
        self.path = path
        super().__init__(f"An entry was moved but source recovery did not complete. "
                         f"It is retained at {path}. {error}")


def _check_filesystem(parent, *, legacy=False):
    supported = {BTRFS_SUPER_MAGIC} if legacy else SOURCE_DELETION_FILESYSTEMS
    if _filesystem_type(parent) not in supported:
        raise UnsafePath("Source deletion is unavailable on this filesystem. The original will be kept.")


def capture_original(root, path, expected, cancellation):
    """Read-only preparation. Capture both source content and namespace identity."""
    path = contained(root, path)
    with open_directory(path.parent) as parent:
        _check_filesystem(parent)
        identity = directory_identity(parent)
        if expected.links != 1 or expected.device != identity[0] or stamp_at(parent, path.name) != expected:
            raise UnsafePath("Source must be an unchanged regular file with one link on the supported filesystem")
        with regular_reader(path, expected) as (stream, _):
            digest = stream_hash(stream, cancellation)
        if stamp_at(parent, path.name) != expected:
            raise UnsafePath("Source changed during recovery preview")
    return Original(path, expected, digest, identity)


def verify_published(outputs, cancellation):
    if not outputs:
        raise UnsafePath("Source recovery requires verified published outputs")
    for output in outputs:
        with regular_reader(output.path, output.stamp) as (stream, _):
            if stream_hash(stream, cancellation) != output.digest:
                raise UnsafePath(f"Published output changed: {output.path}")


def recover_original(root, original, outputs, operation_id, method, cancellation, *, approval):
    """Relocate one authorized original after operation-specific eligibility checks."""
    if approval is None or approval.plan_id != operation_id or original not in approval.originals:
        raise UnsafePath("Source recovery requires confirmation of this exact original")
    with isolate_original(root, original, outputs, operation_id, method, cancellation) as (destination, *_):
        return destination


@contextmanager
def isolate_original(root, original, outputs, operation_id, method, cancellation, *, related=()):
    """Isolate and verify an original, retaining a recovery journal on interruption."""
    path = contained(root, original.path)
    with open_directory(path.parent) as parent:
        _check_filesystem(parent, legacy=True)
        if (directory_identity(parent) != original.parent_identity
                or original.stamp.device != original.parent_identity[0] or original.stamp.links != 1):
            raise UnsafePath("Source directory or source recovery filesystem changed")
        if _digest_at(parent, path.name, original.stamp, cancellation) != original.digest:
            raise UnsafePath("Source content changed since confirmation")
        verify_published(outputs, cancellation)
        cancellation.check()
        if free_bytes(parent) < RECOVERY_RESERVE:
            raise UnsafePath("Insufficient source filesystem space for recovery metadata")
        name = f".romprepper-source-recovery-{secrets.token_hex(16)}"
        destination = path.parent / name / "original"
        record = {
            "schema": 1, "state": "prepared", "operation_id": operation_id,
            "source": str(path), "filename": path.name, "recovery": str(destination),
            "size": original.stamp.size, "expected_sha256": original.digest, "method": method,
            "outputs": [str(output.path) for output in outputs],
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        if related:
            record["boundary"] = str(root)
            record["related_sources"] = [str(source.path.relative_to(root)) for source in related]
        if len(json.dumps(record, indent=2)) + 1 > MAX_RECOVERY_RECORD:
            raise UnsafePath("Source recovery metadata would exceed its supported size")
        os.mkdir(name, mode=0o700, dir_fd=parent)
        recovery = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
        moved = False
        try:
            info = os.fstat(recovery)
            if info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_dev != original.stamp.device:
                raise UnsafePath("Source recovery requires a private directory on the same filesystem")
            _record(recovery, "source.json", record)
            os.fsync(parent)
            with open_directory(path.parent) as current:
                if directory_identity(current) != original.parent_identity:
                    raise UnsafePath("Source directory changed before relocation")
            if (stamp_at(parent, path.name) != original.stamp
                    or any(snapshot(output.path) != output.stamp for output in outputs)):
                raise UnsafePath("Source or published output changed before relocation")
            observed = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if (observed.st_dev, observed.st_ino) != directory_identity(recovery):
                raise UnsafePath("Source recovery directory changed before relocation")
            cancellation.check()
            rename_noreplace(parent, path.name, recovery, "original")
            moved = True
            # Commit point. Finish verifying and recording this move despite late cancellation.
            os.fsync(recovery)
            os.fsync(parent)
            actual = stamp_at(recovery, "original")
            old = original.stamp
            if (actual is None or actual.identity != old.identity or actual.size != old.size
                    or actual.modified_ns != old.modified_ns or actual.links != old.links
                    or _digest_at(recovery, "original", actual, Cancellation()) != original.digest):
                raise UnsafePath("The displaced entry differs from the confirmed original")
            _record(recovery, "completed.json", {"schema": 1, "state": "complete",
                                                 "verified_sha256": original.digest})
            yield destination, parent, recovery, actual
        except (OSError, UnsafePath) as error:
            if moved:
                raise RecoveryInterrupted(destination, error) from error
            raise
        finally:
            os.close(recovery)


def restore_original(journal, output, cancellation):
    """Recover bytes to an unused output without removing or overwriting anything."""
    journal, output = absolute(journal), absolute(output)
    if output.is_relative_to(journal):
        raise UnsafePath("Choose an output outside the source recovery directory")
    with regular_reader(journal / "source.json") as (stream, _):
        try:
            data = json.loads(stream.read(MAX_RECOVERY_RECORD + 1))
        except (ValueError, UnicodeError) as error:
            raise UnsafePath("Invalid source recovery metadata") from error
    digest = data.get("expected_sha256") if isinstance(data, dict) else None
    if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or data.get("schema") != 1 or data.get("state") != "prepared"
            or data.get("recovery") != str(journal / "original")):
        raise UnsafePath("Invalid source recovery metadata")
    copy_verified_recovery(journal / "original", output, digest, cancellation)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        restore_original(args.journal, args.output, Cancellation())
    except (UnsafePath, OSError) as error:
        parser.exit(1, f"Source recovery refused: {error}\n")
    print(f"Verified original copied to {args.output}")


if __name__ == "__main__":
    main()
