"""Byte-complete CD/GDI readback comparison over canonical track slices."""

import hashlib
import re
from pathlib import Path

from .disc_images import SECTOR_BYTES, _cue, _gdi, _lines
from .files import CHUNK_SIZE, UnsafePath, stamp_at


def track_slices(files, tracks):
    for index, track in enumerate(tracks):
        name, stamp = files[track.file]
        if track.lba is not None:
            yield (track.number, track.mode, track.lba), name, 0, stamp.size, stamp
            continue
        width = SECTOR_BYTES[track.mode]
        origin = track.indexes[0][1]
        following = tracks[index + 1:index + 2]
        end = following[0].indexes[0][1] * width if following and following[0].file == track.file else stamp.size
        indexes = tuple((key, offset - origin) for key, offset in track.indexes)
        yield ((track.number, track.mode, indexes, track.pregap or 0, track.postgap or 0, track.density),
               name, origin * width, end - origin * width, stamp)


def _digest(reader, item, cancellation):
    _, name, start, length, stamp = item
    with reader(name, stamp) as stream:
        stream.seek(start)
        digest = hashlib.sha256()
        while length:
            cancellation.check()
            block = stream.read(min(length, CHUNK_SIZE))
            if not block:
                raise UnsafePath("Track readback ended inside a sector range")
            digest.update(block)
            length -= len(block)
        return digest.digest()


def compare_cd(directory, descriptor, files, tracks, reader, cancellation):
    def reference(name):
        if not re.fullmatch(r"readback-\d+\.(?:bin|raw)", name):
            raise UnsafePath(f"Unexpected readback track name: {name}")
        stamp = stamp_at(directory, name)
        if stamp is None:
            raise UnsafePath(f"Missing readback track: {name}")
        return name, stamp

    stamp = stamp_at(directory, descriptor)
    if stamp is None:
        raise UnsafePath("Missing CD readback descriptor")
    with reader(descriptor, stamp) as stream:
        lines = _lines(stream)
        if Path(descriptor).suffix == ".gdi":
            actual_files, actual_tracks = _gdi(lines, reference)
        else:
            # Readback compares sector bytes and track layout. CUE attributes
            # that the output format may omit are disclosed separately in preview.
            actual_files, actual_tracks, _ = _cue(lines, reference)
    expected = tuple(track_slices(files, tracks))
    actual = tuple(track_slices(actual_files, actual_tracks))
    if len(actual) != len(expected):
        raise UnsafePath("CD readback track count differs")
    for before, after in zip(expected, actual):
        if before[0] != after[0] or before[3] != after[3]:
            raise UnsafePath(f"CD readback layout differs for track {before[0][0]}")
        if _digest(reader, before, cancellation) != _digest(reader, after, cancellation):
            raise UnsafePath(f"CD readback content differs for track {before[0][0]}")
