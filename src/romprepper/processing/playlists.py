"""Plan one game's playlist and publish its verified UTF-8 contents."""

import os
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from .disc_images import _frames, _lines, _reference
from .disc_ownership import reserved
from .files import (
    FileStamp, PublishedOutputError, UnsafePath, _filesystem_type, _validate_destination_name,
    absolute, directory_identity, free_bytes, open_directory, publish_output, regular_reader,
    snapshot, stamp_at,
)
from .game_lists import OutputLocation, inspect_output
from .operations import Result, State
from .plans import Plan
from .replacement import RECOVERY_RESERVE, Replacement, capture_replacement

FORMATS = {".chd", ".cue", ".gdi"}
DISC_TAG = re.compile(
    r"(?<!\w)(?:disc|disk|cd)[ ._-]*([0-9]{1,3}|[a-z])(?![\w])", re.I | re.ASCII
)
CUE_MODES = {"AUDIO", "CDG", "MODE1/2048", "MODE1/2352", "MODE2/2048",
             "MODE2/2324", "MODE2/2336", "MODE2/2352", "CDI/2336", "CDI/2352"}


def _disc_tags(stem):
    return [match for match in DISC_TAG.finditer(stem) if match[1].isdigit()
            or stem[match.end():].lstrip().startswith((")", "]"))]


def disc_identity(stem):
    # Keep edition and region punctuation. Only remove an explicit disc marker.
    matches = _disc_tags(stem)
    base, number = stem, None
    if len(matches) == 1:
        match = matches[0]
        start, end = match.span()
        left, right = base[:start].rstrip(), base[end:].lstrip()
        if left and right and (left[-1], right[0]) in {("(", ")"), ("[", "]")}:
            base = left[:-1] + right[1:]
        else:
            base = left.rstrip(" ._-") + " " + right.lstrip(" ._-")
        if match[1].isdigit():
            number = int(match[1]) or None
    identity = " ".join(unicodedata.normalize("NFC", base).casefold().split())
    # An empty title is insufficient for automatic grouping.
    return identity, number


def playlist_name(root, custom):
    name = custom or root.name
    stem = name
    while stem.casefold().endswith(".m3u"):
        stem = stem[:-4]
    if (not stem.strip() or stem in {".", ".."} or name != name.strip()
            or any(char in '/\\:' or unicodedata.category(char) in {"Cc", "Cs"} for char in name)):
        raise UnsafePath("Enter a playlist filename without path separators, traversal, or control characters.")
    if len((stem + ".m3u").encode("utf-8")) > 255:
        raise UnsafePath("Choose a playlist filename of at most 255 UTF-8 bytes.")
    # Preserve a single explicitly supplied extension, including its case.
    return name if len(name) == len(stem) + 4 else stem + ".m3u"


def _validate_entry_name(name):
    if (name != name.strip() or name.startswith(("#", "\ufeff", '"'))
            or any(char in '\\:"' or unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in name)):
        raise UnsafePath("This filename cannot be represented reliably as a plain M3U entry.")


def _cue_references(lines):
    names = []
    number = 0
    file_has_track = False
    indexes = []
    last_frame = -1

    def finish_track():
        if file_has_track and 1 not in indexes:
            raise UnsafePath("Every CUE track requires INDEX 01.")

    for line in lines:
        key, *args = line.split(maxsplit=1)
        key, value = key.upper(), args[0] if args else ""
        if key == "FILE":
            finish_track()
            match = re.fullmatch(r'(?:"([^"]+)"|([^\s"]+))\s+(BINARY|MOTOROLA|AIFF|WAVE|MP3|FLAC)', value, re.I)
            if not match or (names and not file_has_track):
                raise UnsafePath("Invalid CUE FILE declaration or FILE without a track.")
            names.append(match[1] or match[2])
            file_has_track, indexes, last_frame = False, [], -1
        elif key == "TRACK":
            finish_track()
            match = re.fullmatch(r"([0-9]{2})\s+(\S+)", value)
            if not names or not match or int(match[1]) <= number or match[2].upper() not in CUE_MODES:
                raise UnsafePath("Invalid CUE track number, mode, or FILE association.")
            number, file_has_track, indexes = int(match[1]), True, []
        elif key == "INDEX":
            match = re.fullmatch(r"([0-9]{2})\s+(\S+)", value)
            if not file_has_track or not match:
                raise UnsafePath("Invalid CUE INDEX.")
            index, frame = int(match[1]), _frames(match[2])
            if (index <= (indexes[-1] if indexes else -1)
                    or (not indexes and index > 1) or frame < last_frame):
                raise UnsafePath("CUE indexes must be ordered within their FILE.")
            last_frame = frame
            indexes.append(index)
        elif key in {"PREGAP", "POSTGAP"} and file_has_track:
            _frames(value)
        elif key not in {"REM", "TITLE", "PERFORMER", "SONGWRITER", "ISRC", "CATALOG", "FLAGS"}:
            raise UnsafePath(f"Unsupported CUE directive: {key}.")
    finish_track()
    if not file_has_track:
        raise UnsafePath("CUE descriptor has no tracks or ends with an unused FILE.")
    return names


def _gdi_references(lines):
    if not lines or not re.fullmatch(r"[1-9][0-9]?", lines[0]) or int(lines[0]) != len(lines) - 1:
        raise UnsafePath("GDI declared track count does not match its entries.")
    tracks = []
    previous_lba = -1
    for number, line in enumerate(lines[1:], 1):
        match = re.fullmatch(
            r'([0-9]{1,2})\s+([0-9]{1,8})\s+([04])\s+(2048|2352)\s+'
            r'(?:"([^"]+)"|([^\s"]+))\s+([0-9]{1,12})', line
        )
        if (not match or int(match[1]) != number or int(match[2]) <= previous_lba
                or (match[3] == "0" and match[4] != "2352")):
            raise UnsafePath("Invalid GDI track order, sector type, or track reference.")
        previous_lba = int(match[2])
        tracks.append((match[5] or match[6], int(match[4]), int(match[7])))
    return tracks


def _inspect_disc(root, path, stamp, cancellation):
    _validate_entry_name(path.name)
    suffix = path.suffix.casefold()
    with regular_reader(path, stamp) as (stream, _):
        if suffix == ".chd":
            header = stream.read(16)
            version = int.from_bytes(header[12:16], "big")
            expected = {3: 120, 4: 108, 5: 124}.get(version)
            if (header[:8] != b"MComprHD" or expected is None or stamp.size <= expected
                    or int.from_bytes(header[8:12], "big") != expected):
                raise UnsafePath("Unrecognized CHD header (supported header versions are 3–5).")
            return ((path, stamp),)
        lines = _lines(stream)
    references = (_gdi_references(lines) if suffix == ".gdi"
                  else [(name, 0, 0) for name in _cue_references(lines)])
    inputs = {path: stamp}
    for name, sector, offset in references:
        cancellation.check()
        target, track = _reference(root, path, name)
        if any(reserved(part) for part in target.relative_to(root).parts):
            raise UnsafePath("Track reference enters private application storage.")
        if stamp.identity == track.identity or track.size <= offset or (sector and (track.size - offset) % sector):
            raise UnsafePath(f"Invalid or incomplete track file: {name}")
        if target not in inputs:
            with regular_reader(target, track):
                pass
            inputs[target] = track
    return tuple(inputs.items())


@dataclass(frozen=True)
class DiscEntry:
    name: str
    group: str
    number: int | None
    inputs: tuple = ()
    issue: str = ""

    @property
    def slot(self):
        if self.number is not None:
            return self.number
        tags = _disc_tags(Path(self.name).stem)
        return tags[0][1].casefold() if len(tags) == 1 and tags[0][1].isalpha() else None


def sort_key(entry):
    return entry.number is None, entry.number or 0, entry.name.casefold(), entry.name


def _select_default(entries):
    valid = tuple(entry for entry in entries if not entry.issue)
    if len({entry.group for entry in valid}) != 1 or not valid or not valid[0].group:
        return ()
    counts = Counter(entry.number for entry in valid)
    return tuple(entry for entry in valid if entry.number is not None and counts[entry.number] == 1)


@dataclass(frozen=True, kw_only=True)
class PlaylistPlan(Plan):
    output: Path
    location: OutputLocation
    replacement: Replacement | None
    discs: tuple[DiscEntry, ...]
    selected: tuple[DiscEntry, ...]
    warnings: tuple[str, ...] = ()

    def select(self, entries):
        return replace(self, selected=tuple(entries), id=uuid4().hex)

    @property
    def validation(self):
        if len(self.selected) < 2:
            return "Select at least two valid discs from one game."
        if any(entry.issue or entry not in self.discs for entry in self.selected):
            return "Remove invalid discs from the playlist."
        if len({entry.group for entry in self.selected}) != 1 or not self.selected[0].group:
            return "Selected discs have conflicting or uncertain game identities. Choose one game edition."
        slots = [entry.slot for entry in self.selected]
        if None in slots:
            return "An unlabelled entry could duplicate another disc. Select identifiable discs from one game."
        if len(set(slots)) != len(slots):
            return "Select only one representation of each disc."
        stems = {unicodedata.normalize("NFC", Path(entry.name).stem).casefold() for entry in self.selected}
        if len(stems) != len(self.selected):
            return "Select only one representation of each disc."
        return ""

    @property
    def ordering_warnings(self):
        numbers = {entry.number for entry in self.selected if entry.number is not None}
        warnings = []
        if any(entry.number is None for entry in self.selected):
            warnings.append("Some discs have no explicit number. Check their order manually.")
        if numbers:
            missing = sorted(set(range(1, max(numbers))) - numbers)
            if missing:
                display = ", ".join(str(number) for number in missing[:12])
                if len(missing) > 12:
                    display += f" and {len(missing) - 12} more"
                warnings.append(f"Disc numbers absent from the selection: {display}. Check the intended set.")
        return tuple(warnings)

    @property
    def content(self):
        return "".join(entry.name + "\n" for entry in self.selected)

    def approve_replacement(self):
        return (self.id, self.replacement) if self.replacement is not None else None

    def _check_sources(self, cancellation):
        with open_directory(self.root) as directory:
            if directory_identity(directory) != self.location.identity:
                raise UnsafePath("The game folder changed after preview. Preview files again.")
        for entry in self.selected:
            for path, expected in entry.inputs:
                cancellation.check()
                if snapshot(path) != expected:
                    raise UnsafePath(f"Source changed after preview: {path}. Preview files again.")

    def revalidate(self, cancellation, authorization=None, *, available_dependencies=frozenset()):
        cancellation.check()
        if self.validation:
            raise UnsafePath(self.validation)
        if self.replacement is not None and authorization != self.approve_replacement():
            raise UnsafePath("Playlist replacement requires confirmation for the current preview.")
        if inspect_output(self.output) != self.location:
            raise UnsafePath("The playlist destination changed. Preview files again.")
        self._check_sources(cancellation)


def prepare_playlist(root, filename, cancellation):
    root = absolute(root)
    if any(reserved(part) for part in root.parts):
        raise UnsafePath("Choose a game folder outside private RomPrepper storage.")
    output = root / playlist_name(root, filename)
    with open_directory(root) as directory, os.scandir(directory) as children:
        identity = directory_identity(directory)
        _validate_destination_name(_filesystem_type(directory), output.name)
        names = []
        for item in children:
            cancellation.check()
            if not reserved(item.name) and Path(item.name).suffix.casefold() in FORMATS:
                names.append(item.name)
        entries, identities = [], set()
        for name in sorted(names, key=lambda value: (value.casefold(), value)):
            cancellation.check()
            path = root / name
            group, number = disc_identity(path.stem)
            try:
                stamp = stamp_at(directory, name)
                if stamp is None:
                    raise UnsafePath("Disc disappeared during discovery.")
                if stamp.identity in identities:
                    raise UnsafePath("Hard-link alias of another discovered disc.")
                inputs = _inspect_disc(root, path, stamp, cancellation)
                identities.add(stamp.identity)
                entries.append(DiscEntry(name, group, number, inputs))
            except (OSError, UnsafePath) as error:
                entries.append(DiscEntry(name, group, number, issue=str(error)))

    location = inspect_output(output)
    if location.anchor != root or location.identity != identity:
        raise UnsafePath("The game folder changed during preview. Preview files again.")
    if location.existing and location.existing.links != 1:
        raise UnsafePath("The existing playlist has hard links. Choose another filename.")
    if any(path == output for entry in entries for path, _ in entry.inputs):
        raise UnsafePath("The playlist filename is used by a disc descriptor. Choose another filename.")
    replacement = (capture_replacement(output, location.existing, cancellation)
                   if location.existing else None)
    entries = tuple(sorted(entries, key=sort_key))
    valid = tuple(entry for entry in entries if not entry.issue)
    warnings = []
    if len({entry.group for entry in valid}) > 1:
        warnings.append("Multiple game identities found. Select discs from one title and edition.")
    counts = Counter((entry.group, entry.slot) for entry in valid if entry.slot is not None)
    if any(count > 1 for count in counts.values()):
        warnings.append("Competing entries share a disc label. Select one representation per disc.")
    if any(entry.number is None for entry in valid):
        warnings.append("Some files have no explicit disc number. Automatic ordering is uncertain.")
    if any(entry.issue for entry in entries):
        warnings.append("Some files could not be validated. See their validation status.")
    cancellation.check()
    return PlaylistPlan(root=root, entries=(), output=output, location=location, replacement=replacement,
                        discs=entries, selected=_select_default(entries), warnings=tuple(warnings))


@dataclass(frozen=True)
class PlaylistResult(Result):
    verification: tuple[str, ...] = ()
    recoveries: tuple[str, ...] = ()


def create_playlist(plan, cancellation, *, authorization=None):
    plan.revalidate(cancellation, authorization)
    payload = plan.content.encode("utf-8")
    with open_directory(plan.root) as directory:
        reserve = RECOVERY_RESERVE if plan.replacement is not None else 0
        if free_bytes(directory) < len(payload) + reserve:
            raise UnsafePath("Insufficient storage for the playlist and any replacement recovery.")

    def write(stream):
        stream.write(payload)
        stream.seek(0)
        if stream.read(len(payload) + 1) != payload:
            raise UnsafePath("Staged playlist text failed verification.")

    errors = ()
    try:
        recovery = publish_output(
            plan.output, plan.location.existing, plan.location.identity, cancellation, write,
            replacement=plan.replacement is not None, approval=plan.replacement, expected_size=len(payload),
            recheck=lambda: plan._check_sources(cancellation),
        )
    except PublishedOutputError as error:
        errors, recovery = (str(error),), error.recovery
    return PlaylistResult(
        completed=(str(plan.output),), committed=True, state=State.WARNINGS if errors else State.COMPLETED,
        summary=f"{plan.output}\n{len(plan.selected)} disc entries in playlist order",
        verification=tuple(f"{index}. {entry.name}" for index, entry in enumerate(plan.selected, 1)),
        warnings=plan.warnings + plan.ordering_warnings, errors=errors,
        recoveries=(str(recovery),) if recovery else (),
    )
