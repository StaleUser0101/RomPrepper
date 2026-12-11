"""Inspect ES-DE game folders and snapshot their complete contents."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from .disc_images import _lines, _reference
from .disc_ownership import reserved
from .files import FileStamp, UnsafePath, directory_identity, open_directory, regular_reader


def is_game_folder(name):
    return name.casefold().endswith(".m3u")


def inspect_playlist(folder, cancellation):
    from .playlists import FORMATS, _inspect_disc

    playlist = folder / folder.name
    with regular_reader(playlist) as (stream, stamp):
        records = [(Path(), stamp)]
        entries = set()
        for line in _lines(stream):
            cancellation.check()
            if line.startswith("#"):
                continue
            disc, disc_stamp = _reference(folder, playlist, line)
            if disc.suffix.casefold() not in FORMATS or disc_stamp.identity in entries:
                raise UnsafePath(f"Unsupported or duplicate disc entry: {line}")
            if any(reserved(part) for part in disc.relative_to(folder).parts):
                raise UnsafePath(f"Disc entry uses private application storage: {line}")
            entries.add(disc_stamp.identity)
            records.extend(_inspect_disc(folder, disc, disc_stamp, cancellation))
        if not entries:
            raise UnsafePath("Playlist contains no disc entries")
    return tuple(records)


@dataclass(frozen=True)
class GameTree:
    directories: tuple
    files: tuple

    @property
    def size(self):
        return sum(stamp.size for _, stamp in self.files)


def inspect_tree(folder, cancellation):
    directories, files, identities = {}, {}, set()
    pending = [(Path(), None)]
    while pending:
        cancellation.check()
        relative, expected = pending.pop()
        with open_directory(folder / relative) as fd, os.scandir(fd) as entries:
            identity = directory_identity(fd)
            if identity in identities or (expected is not None and expected != identity):
                raise UnsafePath("Repeated or changed directory in game folder")
            identities.add(identity)
            directories[relative] = identity
            for entry in entries:
                cancellation.check()
                name = relative / entry.name
                if reserved(entry.name):
                    raise UnsafePath(f"Game folder contains private application storage: {name}")
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    pending.append((name, (info.st_dev, info.st_ino)))
                else:
                    files[name] = FileStamp.from_stat(info)
    return GameTree(tuple(sorted(directories.items())), tuple(sorted(files.items())))
