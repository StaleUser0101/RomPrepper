"""Replacement approval and verified restoration of historical recovery files."""

import argparse
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .cancellation import Cancellation
from .files import (
    CHUNK_SIZE, FileStamp, UnsafePath, absolute, directory_identity, open_directory, publish_output,
    regular_reader, snapshot, stamp_at, stream_hash,
)

RECOVERY_RESERVE = 16 * 1024
@dataclass(frozen=True)
class Replacement:
    path: Path
    stamp: FileStamp


def is_recovery_directory(name):
    return re.fullmatch(r"\.romprepper-(?:source-)?recovery-[0-9a-f]{32}", name) is not None


def capture_replacement(path, stamp, cancellation):
    path = absolute(path)
    cancellation.check()
    if snapshot(path) != stamp:
        raise UnsafePath("Destination changed before replacement could be confirmed")
    return Replacement(path, stamp)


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
