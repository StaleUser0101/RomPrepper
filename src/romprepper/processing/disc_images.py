"""Conservative optical image parsing and canonical staging descriptors."""

import re
from dataclasses import dataclass
from pathlib import Path

from .files import FileStamp, UnsafePath, contained, regular_reader, snapshot

EXTENSIONS = {".cue", ".gdi", ".iso"}
GD_HIGH_DENSITY_LBA = 45000
GD_DENSITY_MARKERS = ("SINGLE-DENSITY AREA", "HIGH-DENSITY AREA")
CUE_METADATA = frozenset({"TITLE", "PERFORMER", "SONGWRITER", "ISRC", "CATALOG", "FLAGS"})
CUE_FLAGS = frozenset({"DCP", "4CH", "PRE", "SCMS"})
PLAYBACK_FLAG_NAMES = {"PRE": "audio pre-emphasis", "4CH": "four-channel audio"}
CUE_PLAYBACK_WARNING = (
    "Output may omit audio pre-emphasis or four-channel audio flags. "
    "Clear source deletion to keep the original disc files."
)
SECTOR_BYTES = {"MODE1/2048": 2048, "MODE1/2352": 2352, "MODE2/2352": 2352, "AUDIO": 2352}


@dataclass(frozen=True)
class Track:
    number: int
    mode: str
    file: int
    indexes: tuple[tuple[int, int], ...] = ()
    pregap: int | None = None
    postgap: int | None = None
    lba: int | None = None
    density: str | None = None
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Disc:
    kind: str
    rationale: str
    files: tuple[tuple[Path, FileStamp], ...]
    tracks: tuple[Track, ...] = ()
    metadata_files: tuple[tuple[Path, FileStamp], ...] = ()

    @property
    def references(self):
        return self.files + self.metadata_files

    @property
    def playback_warning(self):
        flags = {flag for track in self.tracks if track.mode == "AUDIO" for flag in track.flags}
        affected = [name for flag, name in PLAYBACK_FLAG_NAMES.items() if flag in flags]
        if not affected:
            return ""
        return f"Output may omit playback flags for {' and '.join(affected)}."

    @property
    def gd_cue(self):
        return bool(self.tracks and self.tracks[0].density)

    @property
    def logical_bytes(self):
        if self.kind == "DVD":
            return self.files[0][1].size
        frames = sum(self.files[index][1].size // SECTOR_BYTES[next(
            track.mode for track in self.tracks if track.file == index)]
            for index in range(len(self.files)))
        if self.tracks[0].lba is not None:
            final = self.tracks[-1]
            frames = final.lba - self.tracks[0].lba + self.files[final.file][1].size // SECTOR_BYTES[final.mode]
        if self.gd_cue:
            # chdman pads the low-density area up to the GD-ROM boundary.
            frames += GD_HIGH_DENSITY_LBA
        # Allow CHD CD sector padding, including per-track alignment.
        return (frames + sum((t.pregap or 0) + (t.postgap or 0) + 8 for t in self.tracks)) * 2448

    def descriptor(self, suffix, names):
        if self.kind == "DVD":
            raise ValueError("DVD inputs are raw images")
        if suffix == ".gdi":
            return str(len(self.tracks)) + "\n" + "".join(
                f'{track.number} {track.lba} {0 if track.mode == "AUDIO" else 4} '
                f'{SECTOR_BYTES[track.mode]} "{names[track.file]}" 0\n' for track in self.tracks
            )

        def msf(frames):
            minutes, remainder = divmod(frames, 4500)
            seconds, frame = divmod(remainder, 75)
            return f"{minutes:02}:{seconds:02}:{frame:02}"

        lines = []
        previous = -1
        density = None
        for track in self.tracks:
            if track.density != density:
                density = track.density
                lines.append(f"REM {density}")
            if track.file != previous:
                lines.append(f'FILE "{names[track.file]}" BINARY')
                previous = track.file
            lines.append(f"  TRACK {track.number:02} {track.mode}")
            if track.flags:
                lines.append(f"    FLAGS {' '.join(track.flags)}")
            if track.pregap is not None:
                lines.append(f"    PREGAP {msf(track.pregap)}")
            lines.extend(f"    INDEX {index:02} {msf(frames)}" for index, frames in track.indexes)
            if track.postgap is not None:
                lines.append(f"    POSTGAP {msf(track.postgap)}")
        return "\n".join(lines) + "\n"


def _reference(root, descriptor, name):
    path = Path(name)
    parts = name.split("/")
    if (not name or path.is_absolute() or any(part in ("", ".", "..") for part in parts)
            or any(ord(char) < 32 or char in '\\:"' for char in name)):
        raise UnsafePath("Unsafe track reference; use a relative local filename inside the source folder")
    target = contained(root, descriptor.parent / path)
    stamp = snapshot(target)
    if stamp is None:
        raise UnsafePath(f"Missing track: {name}")
    return target, stamp


def _lines(stream):
    raw = stream.read(256 * 1024 + 1)
    if len(raw) > 256 * 1024:
        raise UnsafePath("Disc descriptor exceeds 256 KiB")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError as error:
        raise UnsafePath("Use a UTF-8 or ASCII disc descriptor") from error
    if any(ord(char) < 32 and char not in "\n\r\t" for char in text):
        raise UnsafePath("Descriptor contains unsupported control characters")
    return [line.strip() for line in text.split("\n") if line.strip()]


def _frames(value):
    match = re.fullmatch(r"([0-9]{2,3}):([0-5][0-9]):([0-7][0-9])", value)
    if not match or int(match[3]) > 74:
        raise UnsafePath(f"Invalid CUE time: {value}")
    mins, seconds, frames = map(int, match.groups())
    return (mins * 60 + seconds) * 75 + frames


def _cdtext_name(value):
    match = re.fullmatch(r'(?:"([^"]+)"|([^\s"]+))', value)
    if not match:
        raise UnsafePath("Invalid CUE CDTEXTFILE reference")
    return match[1] or match[2]


def _cue(lines, reference):
    files, tracks, metadata_files = [], [], []
    density = None
    for line in lines:
        key, _, arg = line.partition(" ")
        if "\t" in key:
            key, *rest = line.split(maxsplit=1)
            arg = rest[0] if rest else ""
        key, arg = key.upper(), arg.strip()
        if key == "REM":
            marker = " ".join(arg.upper().split())
            if marker in GD_DENSITY_MARKERS:
                if marker == GD_DENSITY_MARKERS[0] and density is None and not tracks:
                    density = marker
                elif marker == GD_DENSITY_MARKERS[1] and density == GD_DENSITY_MARKERS[0] and tracks:
                    density = marker
                else:
                    raise UnsafePath("Invalid order of GD-ROM density markers")
            continue
        if key == "FILE":
            match = re.fullmatch(r'(?:"([^"]+)"|([^\s"]+))\s+BINARY', arg, re.I)
            if not match or (files and (not tracks or tracks[-1]["file"] != len(files) - 1)):
                raise UnsafePath("Each CUE FILE must be BINARY and contain at least one track")
            files.append(reference(match[1] or match[2]))
        elif key == "TRACK":
            match = re.fullmatch(r"(\d{2})\s+(\S+)", arg, re.ASCII)
            if (not files or not match or int(match[1]) != len(tracks) + 1
                    or match[2].upper() not in SECTOR_BYTES):
                raise UnsafePath("Unsupported CUE track number or mode")
            tracks.append(dict(number=int(match[1]), mode=match[2].upper(), file=len(files) - 1, indexes=[],
                               density=density))
        elif key == "CDTEXTFILE":
            if tracks or metadata_files:
                raise UnsafePath("CUE CDTEXTFILE must appear once before the first track")
            metadata_files.append(reference(_cdtext_name(arg)))
        elif key in CUE_METADATA:
            if not arg:
                raise UnsafePath(f"Missing CUE {key} value")
            if key in {"FLAGS", "ISRC"} and (not tracks or tracks[-1]["file"] != len(files) - 1):
                raise UnsafePath(f"CUE {key} requires a current track")
            if key == "FLAGS":
                flags = tuple(arg.upper().split())
                if not CUE_FLAGS.issuperset(flags) or len(set(flags)) != len(flags) or "flags" in tracks[-1]:
                    raise UnsafePath("Invalid or repeated CUE FLAGS")
                tracks[-1]["flags"] = flags
        elif key in {"INDEX", "PREGAP", "POSTGAP"} and tracks and tracks[-1]["file"] == len(files) - 1:
            current = tracks[-1]
            if key == "INDEX":
                match = re.fullmatch(r"(0[01])\s+(\S+)", arg)
                if not match or "postgap" in current or [i for i, _ in current["indexes"]] not in ([], [0]):
                    raise UnsafePath("Only ordered CUE INDEX 00 and 01 are supported")
                current["indexes"].append((int(match[1]), _frames(match[2])))
            else:
                gap = key.lower()
                if (gap in current or (key == "PREGAP" and current["indexes"])
                        or (key == "POSTGAP" and not current["indexes"])):
                    raise UnsafePath("Invalid or repeated CUE gap")
                current[gap] = _frames(arg)
        else:
            raise UnsafePath(f"Unsupported CUE directive: {key}")
    if not tracks or tracks[-1]["file"] != len(files) - 1:
        raise UnsafePath("CUE has no tracks or ends with an unused FILE")
    if density is not None and tracks[-1]["density"] != GD_DENSITY_MARKERS[1]:
        raise UnsafePath("GD-ROM CUE requires tracks in both density areas")
    if len({stamp.identity for _, stamp in files}) != len(files):
        raise UnsafePath("Repeated CUE FILE or hard-link alias; declare shared tracks under one FILE")
    for index, (_, stamp) in enumerate(files):
        related = [track for track in tracks if track["file"] == index]
        sectors = {SECTOR_BYTES[track["mode"]] for track in related}
        if len(sectors) != 1 or stamp.size % min(sectors):
            raise UnsafePath("Inconsistent sector sizes within a CUE file")
        last = -1
        for track in related:
            indexes = track["indexes"]
            if ([i for i, _ in indexes] not in ([1], [0, 1])
                    or ("pregap" in track and indexes[0][0] == 0)
                    or (last == -1 and indexes[0][1] != 0)):
                raise UnsafePath("Unsupported CUE track indexes or unreferenced data at the start of a file")
            for _, frame in indexes:
                if not last < frame < stamp.size // min(sectors):
                    raise UnsafePath("CUE indexes overlap or exceed the track file")
                last = frame
    parsed_tracks = tuple(Track(**dict(track, indexes=tuple(track["indexes"]))) for track in tracks)
    return tuple(files), parsed_tracks, tuple(metadata_files)


def _gdi(lines, reference):
    if not lines or not re.fullmatch(r"[1-9][0-9]?", lines[0]) or int(lines[0]) != len(lines) - 1:
        raise UnsafePath("GDI declared track count does not match its entries")
    files, tracks = [], []
    previous_end = 0
    identities = set()
    for number, line in enumerate(lines[1:], 1):
        match = re.fullmatch(r'(\d{1,2})\s+(\d{1,8})\s+([04])\s+(2048|2352)\s+(?:"([^"]+)"|([^\s"]+))\s+(\d{1,12})', line, re.ASCII)
        if not match or int(match[1]) != number or int(match[7]) != 0:
            raise UnsafePath("GDI needs ordered tracks and zero file offsets")
        lba, flags, size = map(int, match.group(2, 3, 4))
        if lba < previous_end or (number == 1 and lba != 0) or (flags == 0 and size != 2352):
            raise UnsafePath("GDI has overlapping LBAs or an unsupported audio sector size")
        path, stamp = reference(match[5] or match[6])
        if not stamp.size or stamp.size % size or stamp.identity in identities:
            raise UnsafePath("GDI tracks must be unique, nonempty complete sectors")
        identities.add(stamp.identity)
        previous_end = lba + stamp.size // size
        mode = "AUDIO" if flags == 0 else f"MODE1/{size}"
        tracks.append(Track(number, mode, len(files), lba=lba))
        files.append((path, stamp))
    return tuple(files), tuple(tracks)


def _iso(stream, size):
    sector = 2048
    if size % sector or size < 18 * sector:
        raise UnsafePath("ISO must contain complete 2048-byte logical sectors")
    primary = False
    for index in range(16, min(size // sector, 80)):
        stream.seek(index * sector)
        block = stream.read(sector)
        if block[1:7] != b"CD001\x01":
            break
        if block[0] == 255 and primary:
            return
        if block[0] != 1:
            continue
        blocks = int.from_bytes(block[80:84], "little")
        root = block[156:190]
        extent = int.from_bytes(root[2:6], "little")
        length = int.from_bytes(root[10:14], "little")
        primary = (18 <= blocks <= size // sector and blocks == int.from_bytes(block[84:88], "big")
                   and block[128:132] == b"\x00\x08\x08\x00"
                   and root[0] >= 34 and bool(root[25] & 2)
                   and extent == int.from_bytes(root[6:10], "big")
                   and length == int.from_bytes(root[14:18], "big")
                   and extent >= 16 and length > 0 and extent * sector + length <= blocks * sector)
    raise UnsafePath("ISO9660 primary volume, root directory, or descriptor terminator is invalid")


def read_disc(root, path, expected, selection):
    suffix = path.suffix.casefold()
    with regular_reader(path, expected) as (stream, _):
        if suffix == ".iso":
            _iso(stream, expected.size)
            # ISO9660 describes logical sectors, not the original physical medium.
            if selection == "Automatic":
                kind = "DVD" if expected.size >= 1024**3 else "CD"
                reason = f"automatic {kind} selection by size (1 GiB threshold)"
            else:
                kind = selection
                reason = f"manual {kind} selection"
            tracks = (Track(1, "MODE1/2048", 0, ((1, 0),)),) if kind == "CD" else ()
            return Disc(kind, f"Validated ISO9660 logical sectors; {reason}",
                        ((path, expected),), tracks)
        if suffix not in {".cue", ".gdi"}:
            raise UnsafePath("Choose a CUE, GDI or ISO image")
        if selection == "DVD":
            raise UnsafePath("CUE and GDI layouts require CD conversion")
        lines = _lines(stream)

        def reference(name):
            return _reference(root, path, name)

        if suffix == ".cue":
            files, tracks, metadata_files = _cue(lines, reference)
        else:
            files, tracks = _gdi(lines, reference)
            metadata_files = ()
    if any(stamp.identity == expected.identity for _, stamp in files + metadata_files):
        raise UnsafePath("Descriptor and referenced file are the same physical file")
    return Disc("CD", "Validated CUE tracks" if suffix == ".cue" else "Validated GDI tracks; uses the CD converter",
                files, tracks, metadata_files)
