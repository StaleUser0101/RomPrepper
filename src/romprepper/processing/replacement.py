"""Recoverable Linux file replacement and verified, no-overwrite recovery."""

import argparse
import errno
import json
import os
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .cancellation import Cancellation, Cancelled
from .files import (
    CHUNK_SIZE, DIRECTORY_FLAGS, FileStamp, PublishedOutputError, UnsafePath, absolute, directory_identity, free_bytes,
    open_directory, publish_output, regular_reader, rename_noreplace,
    stamp_at, stream_hash,
)

RECOVERY_RESERVE = 16 * 1024
_rename_noreplace = rename_noreplace
_UNAVAILABLE = ("Protected replacement is unavailable on this destination filesystem. "
                "Existing files have been preserved. Choose an unused filename or another destination.")


@dataclass(frozen=True)
class Replacement:
    path: Path
    stamp: FileStamp
    digest: str


def is_recovery_directory(name):
    return re.fullmatch(r"\.romprepper-(?:source-)?recovery-[0-9a-f]{32}", name) is not None


def capture_replacement(path, stamp, cancellation):
    path = absolute(path)
    with regular_reader(path, stamp) as (stream, before):
        return Replacement(path, before, stream_hash(stream, cancellation))


def _digest_at(directory, name, expected, cancellation):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if FileStamp.from_stat(os.fstat(stream.fileno())) != expected:
            raise UnsafePath("File changed before verification")
        digest = stream_hash(stream, cancellation)
        if (FileStamp.from_stat(os.fstat(stream.fileno())) != expected
                or stamp_at(directory, name) != expected):
            raise UnsafePath("File changed during verification")
        return digest


def _record(directory, name, data):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(directory)


def check_replacement_capabilities(parent, cancellation):
    """Test the destination using only private, operation-owned empty entries."""
    cancellation.check()
    name = f".romprepper-{secrets.token_hex(16)}.tmp"
    os.mkdir(name, mode=0o700, dir_fd=parent)
    with _probe_directory(parent, name) as directory:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise UnsafePath(_UNAVAILABLE)
        fixture = os.open("probe", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                          0o600, dir_fd=directory)
        try:
            identity = FileStamp.from_stat(os.fstat(fixture)).identity
            try:
                os.link("probe", "linked", src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                rename_noreplace(directory, "linked", directory, "renamed")
                os.fsync(directory)
                os.fsync(parent)
            except OSError as error:
                if error.errno in (errno.EOPNOTSUPP, errno.ENOSYS, errno.EINVAL, errno.EPERM):
                    raise UnsafePath(_UNAVAILABLE) from error
                raise
            finally:
                for entry in ("probe", "linked", "renamed"):
                    stamp = stamp_at(directory, entry)
                    if stamp is not None and stamp.identity == identity:
                        os.unlink(entry, dir_fd=directory)
        finally:
            os.close(fixture)
    cancellation.check()


@contextmanager
def _probe_directory(parent, name):
    directory = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
    try:
        yield directory
    finally:
        try:
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if (current.st_dev, current.st_ino) == directory_identity(directory):
                os.rmdir(name, dir_fd=parent)
        finally:
            os.close(directory)


def protected_replace(path, parent, temporary, staged, approved, cancellation):
    """Displace into a private journal, verify the actual file, then link the new output."""
    if approved.stamp.links != 1:
        raise UnsafePath("Replacement requires a destination without other hard links. Choose another filename.")
    if free_bytes(parent) < RECOVERY_RESERVE:
        raise UnsafePath("Insufficient storage for replacement recovery. Choose another filename.")
    if _digest_at(parent, path.name, approved.stamp, cancellation) != approved.digest:
        raise UnsafePath("Destination changed since replacement was confirmed")
    new_digest = _digest_at(parent, temporary, staged, cancellation)
    cancellation.check()
    name = f".romprepper-recovery-{secrets.token_hex(16)}"
    journal = path.parent / name
    os.mkdir(name, mode=0o700, dir_fd=parent)
    published = False
    displaced = False
    try:
        recovery = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
        try:
            info = os.fstat(recovery)
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise UnsafePath("The filesystem does not provide a private recovery directory")
            os.link(temporary, "staged", src_dir_fd=parent, dst_dir_fd=recovery, follow_symlinks=False)
            new_stamp = stamp_at(recovery, "staged")
            if new_stamp is None or new_stamp.identity != staged.identity:
                raise UnsafePath("Temporary output changed before preservation")
            if _digest_at(recovery, "staged", new_stamp, cancellation) != new_digest:
                raise UnsafePath("Temporary output content changed before preservation")
            _record(recovery, "recovery.json", {
                "schema": 1, "destination": str(path), "previous_sha256": approved.digest,
                "staged_sha256": new_digest,
            })
            os.fsync(parent)
            with open_directory(path.parent) as current:
                if directory_identity(current) != directory_identity(parent):
                    raise UnsafePath("Destination directory changed during replacement")
            if stamp_at(parent, path.name) != approved.stamp:
                raise UnsafePath("Destination changed during the operation")
            cancellation.check()
            _rename_noreplace(parent, path.name, recovery, "previous")
            displaced = True
            os.fsync(recovery)
            os.fsync(parent)
            previous = stamp_at(recovery, "previous")
            old = approved.stamp
            # Rename may advance ctime. Check identity, other metadata and content.
            if (previous is None or previous.identity != old.identity or previous.size != old.size
                    or previous.modified_ns != old.modified_ns or previous.links != old.links
                    or _digest_at(recovery, "previous", previous, cancellation) != approved.digest):
                raise UnsafePath("The displaced file differs from the confirmed file")
            with open_directory(path.parent) as current:
                if directory_identity(current) != directory_identity(parent):
                    raise UnsafePath("Destination directory changed during replacement")
            if stamp_at(recovery, "previous") != previous or stamp_at(recovery, "staged") != new_stamp:
                raise UnsafePath("Recovery files changed before publication")
            cancellation.check()
            os.link("staged", path.name, src_dir_fd=recovery, dst_dir_fd=parent, follow_symlinks=False)
            published = True
            # The publication is committed. Finish recording it even on late cancellation.
            os.fsync(parent)
            _record(recovery, "completed.json", {"schema": 1, "published_sha256": new_digest})
            os.unlink("staged", dir_fd=recovery)
            os.fsync(recovery)
        finally:
            os.close(recovery)
    except Cancelled as error:
        detail = "The displaced file is retained" if displaced else "Displacement did not complete"
        raise Cancelled(f"Replacement cancelled. {detail}. Review {journal}") from error
    except (OSError, UnsafePath) as error:
        if published:
            raise PublishedOutputError(f"New output was published, but recovery finalization failed. {error}. "
                                       f"Review {journal}", journal / "previous") from error
        if displaced:
            stage = "New output was not published. The displaced entry is retained"
        else:
            stage = "Displacement did not complete. Choose a new filename if replacement is unsupported"
        raise UnsafePath(f"{stage}. {error}. Review {journal}") from error
    return journal / "previous"


def restore_previous(recovery, output, cancellation):
    """Copy the approved previous bytes to an explicitly chosen, vacant output path."""
    recovery, output = absolute(recovery), absolute(output)
    if output.is_relative_to(recovery):
        raise UnsafePath("Choose a recovery output outside the recovery directory")
    with regular_reader(recovery / "recovery.json") as (stream, _):
        try:
            metadata = json.loads(stream.read(16385))
        except (UnicodeError, ValueError) as error:
            raise UnsafePath("Invalid recovery metadata. Inspect the directory manually.") from error
    digest = metadata.get("previous_sha256") if isinstance(metadata, dict) else None
    if not (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
            and metadata.get("schema") == 1
            and isinstance(metadata.get("destination"), str)):
        raise UnsafePath("Invalid recovery metadata. Inspect the directory manually.")
    copy_verified_recovery(recovery / "previous", output, digest, cancellation)


def copy_verified_recovery(source, output, digest, cancellation):
    """Copy and verify recovery bytes before no-overwrite publication."""
    with open_directory(output.parent) as parent:
        identity = directory_identity(parent)

    def copy(stream):
        with regular_reader(source) as (original, _):
            while block := original.read(CHUNK_SIZE):
                cancellation.check()
                stream.write(block)
        stream.seek(0)
        if stream_hash(stream, cancellation) != digest:
            raise UnsafePath("Recovered bytes differ from the manifest. Inspect the directory manually.")

    publish_output(output, None, identity, cancellation, copy)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recovery", help="Absolute recovery directory")
    parser.add_argument("--output", required=True, help="Absolute path to a new file")
    args = parser.parse_args()
    try:
        restore_previous(args.recovery, args.output, Cancellation())
    except (UnsafePath, OSError) as error:
        parser.exit(1, f"Recovery refused: {error}\n")
    print(f"Verified previous version saved to {args.output}")


if __name__ == "__main__":
    main()
