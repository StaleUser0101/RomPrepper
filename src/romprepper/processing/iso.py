"""Plan bchunk track extraction and verify its outputs before publication."""

import os
import re
import struct
import tempfile
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass, replace
from itertools import groupby
from pathlib import Path

from ..dependencies import Availability, Detection, UTILITIES, detect
from .cancellation import Cancelled
from .chd import _copy_snapshot, _discover, _stage_digest, _staged_reader
from .disc_images import Disc, Track, read_disc
from .disc_ownership import Ownership, reserved, scan_ownership, source_boundary
from .files import (
    CHUNK_SIZE, FileStamp, PublishedOutputError, UnsafePath, _filesystem_type,
    _validate_destination_name, _validate_destination_size, absolute,
    create_destination_directory, directory_identity, free_bytes, open_directory,
    publish_output, regular_reader, snapshot, stamp_at, stream_hash,
)
from .game_lists import OutputLocation, inspect_output
from .game_transfer import _case_check, conflicting_paths
from .operations import Progress, Result, State
from .plans import Action, Entry, Plan, Request
from .processes import ProcessFailure, run_process
from .replacement import Replacement, capture_replacement, check_replacement_capabilities
from .source_deletion import DeletionApproval, delete_source_group
from .source_recovery import Original, VerifiedOutput, capture_original, verify_published

SECTOR_SIZE = 2352
SYNC = b"\0" + b"\xff" * 10 + b"\0"
PRESERVATION = ("ISO conversion does not preserve all original disc information. "
                "Deleted source files cannot be fully reconstructed.")
INSTALL = "Install bchunk (Arch: pacman -S bchunk; Debian: apt install bchunk), then recheck Settings › Dependencies."


@dataclass(frozen=True)
class IsoOptions:
    source: Path | None
    individual: Path | None = None
    destination: Path | None = None
    recursive: bool = True
    preserve: bool = True
    verify: bool = True
    replace_existing: bool = False
    executable: str = ""
    delete_sources: bool = False
    wav: bool = True


@dataclass(frozen=True)
class IsoTool:
    detection: Detection
    path: Path | None = None
    stamp: FileStamp | None = None
    issue: str = ""

    @property
    def version(self):
        return self.detection.version


@dataclass(frozen=True)
class IsoTrack:
    track: Track
    first_sector: int
    sectors: int
    extension: str

    @property
    def audio(self):
        return self.track.mode == "AUDIO"

    @property
    def size(self):
        return self.sectors * (2352 if self.audio else 2048) + (44 if self.extension == ".wav" else 0)

    @property
    def staged_name(self):
        return f"track{self.track.number:02}{self.extension}"


@dataclass(frozen=True)
class IsoOutput:
    path: Path
    track: IsoTrack
    location: OutputLocation
    replacement: Replacement | None = None


@dataclass(frozen=True)
class IsoCandidate:
    path: Path
    stamp: FileStamp | None = None
    disc: Disc | None = None
    outputs: tuple[IsoOutput, ...] = ()
    storage: int = 0
    issue: str = ""
    shared: tuple[Path, ...] = ()
    originals: tuple[Original, ...] = ()
    deletion_issue: str = ""

    @property
    def inputs(self):
        return ((self.path, self.stamp), *self.disc.files) if self.disc else ()


@dataclass(frozen=True, kw_only=True)
class IsoPlan(Plan):
    options: IsoOptions
    tool: IsoTool
    candidates: tuple[IsoCandidate, ...]
    source_identity: tuple[int, int]
    warnings: tuple[str, ...]
    ownership: Ownership | None = None

    @property
    def initial_selection(self):
        return {index for index, item in enumerate(self.candidates) if not item.issue}

    def deletion_approval(self, indices):
        selection = tuple(sorted(set(indices)))
        if not set(selection) <= self.initial_selection:
            raise UnsafePath("Select ready discs before authorizing source deletion")
        originals = tuple(original for index in selection for original in self.candidates[index].originals)
        return DeletionApproval(self.id, selection, originals)

    def revalidate(self, cancellation, authorization=None, *, available_dependencies=frozenset()):
        cancellation.check()
        with open_directory(self.options.source) as directory:
            if directory_identity(directory) != self.source_identity:
                raise UnsafePath("Source directory changed after preview")
        # Each selected disc rechecks its input and destination snapshots before staging.


@dataclass(frozen=True)
class IsoResult(Result):
    recoveries: tuple[str, ...] = ()
    verification: tuple[str, ...] = ()
    kept_sources: tuple[str, ...] = ()
    deleted_sources: tuple[str, ...] = ()
    deleted_source_bytes: int = 0
    source_recoveries: tuple[str, ...] = ()


def probe_bchunk(custom, cancellation):
    utility = tuple(item for item in UTILITIES if item.key == "bchunk")
    detection, = detect({"bchunk": custom}, cancellation, utilities=utility)
    if detection.status is not Availability.AVAILABLE:
        detail = f". {detection.detail}" if detection.detail else ""
        return IsoTool(detection, issue=f"bchunk: {detection.status}{detail}. {INSTALL}")
    try:
        path = Path(detection.path).resolve(strict=True)
        stamp = snapshot(path)
        if stamp is None or not os.access(path, os.X_OK):
            raise UnsafePath("Executable is no longer available")
    except (OSError, UnsafePath) as error:
        return IsoTool(detection, issue=f"bchunk executable changed: {error}")
    return IsoTool(detection, path, stamp)


def _tracks(disc, wav):
    if not any(track.mode != "AUDIO" for track in disc.tracks):
        raise UnsafePath("Convert to ISO requires at least one data track")
    tracks = []
    for file_index, group in groupby(disc.tracks, key=lambda track: track.file):
        related = tuple(group)
        frames = disc.files[file_index][1].size // SECTOR_SIZE
        # Retain stored INDEX 00 sectors at the front of their track.
        starts = [track.indexes[0][1] for track in related]
        for track, start, end in zip(related, starts, (*starts[1:], frames), strict=True):
            if track.mode not in {"MODE1/2352", "MODE2/2352", "AUDIO"}:
                raise UnsafePath("bchunk requires raw 2352-byte sectors")
            extension = ".iso" if track.mode != "AUDIO" else ".wav" if wav else ".cdr"
            output = IsoTrack(track, start, end - start, extension)
            if extension == ".wav" and output.size - 8 > 0xffffffff:
                raise UnsafePath("Audio exceeds the RIFF/WAV size limit")
            tracks.append(output)
    return tuple(tracks)


def _outputs(options, item, tracks, names, cancellation):
    relative = item.path.relative_to(options.source)
    folder = item.path.parent if options.destination is None else (
        options.destination / relative.parent if options.preserve else options.destination)
    outputs = []
    for track in tracks:
        suffix = "" if len(tracks) == 1 else f"-{track.track.number:02}"
        path = folder / f"{item.path.stem}{suffix}{track.extension}"
        location = inspect_output(path)
        _case_check(path, location.anchor, cancellation, names)
        outputs.append(IsoOutput(path, track, location))
    return tuple(outputs)


def _space(directory, outputs, inputs):
    info = os.fstatvfs(directory)
    block = info.f_frsize
    allocated = lambda size: (size + block - 1) // block * block
    filesystem = _filesystem_type(directory)
    for output in outputs:
        _validate_destination_size(filesystem, output.track.size)
    for _, stamp in inputs:
        _validate_destination_size(filesystem, stamp.size)
    # Reserve all staged BINs, tool outputs, publication copies and per-file metadata.
    return (sum(allocated(stamp.size) for _, stamp in inputs)
            + 2 * sum(allocated(output.track.size) for output in outputs)
            + len(inputs) * 1024**2)


def _references(ownership):
    return {stamp.identity for _, descriptor, tracks in ownership.descriptors
            for stamp in (descriptor, *(track for _, track in tracks))}


def prepare_iso(options, cancellation, report=lambda _: None):
    individual = absolute(options.individual) if options.individual else None
    root = source_boundary(options.source, individual)
    options = replace(options, source=root, individual=individual,
                      destination=absolute(options.destination) if options.destination else None)
    if any(reserved(part) for path in (root, individual or root) for part in path.parts):
        raise UnsafePath("Choose a source outside processing and recovery directories")
    if individual and individual.suffix.casefold() != ".cue":
        raise UnsafePath("Choose a CUE descriptor inside the source folder")
    with open_directory(root) as directory:
        identity = directory_identity(directory)
    tool = probe_bchunk(options.executable, cancellation)
    paths, warnings = ([individual], []) if individual else _discover(
        root, options.recursive, cancellation, extensions={".cue"})
    ownership = None
    if options.delete_sources or options.replace_existing:
        report(Progress("Scanning disc ownership boundary", estimate_remaining=False, immediate=True))
        ownership = scan_ownership(root, cancellation)
    references = _references(ownership) if ownership else set()
    candidates, names = [], {}
    for path in paths:
        cancellation.check()
        item = IsoCandidate(path)
        try:
            report(Progress(f"Inspecting {path.name}", estimate_remaining=False, immediate=True))
            stamp = snapshot(path)
            if stamp is None:
                raise UnsafePath("Descriptor disappeared during discovery")
            item = replace(item, stamp=stamp, disc=read_disc(root, path, stamp, "CD"))
            if any(reserved(part) for track, _ in item.disc.files for part in track.relative_to(root).parts):
                raise UnsafePath("Track reference enters private application storage")
            if ownership:
                identities = {source.identity for _, source in item.inputs}
                item = replace(item, shared=tuple(descriptor for descriptor, other, tracks in ownership.descriptors
                    if descriptor != path and ({other.identity, *(track.identity for _, track in tracks)} & identities)))
            tracks = _tracks(item.disc, options.wav)
            inspected = (track for track in tracks
                         if track.track.mode == "MODE2/2352" or len(track.track.indexes) == 2)
            for file_index, group in groupby(inspected, key=lambda track: track.track.file):
                source, expected = item.disc.files[file_index]
                with regular_reader(source, expected) as (stream, _):
                    for track in group:
                        _validate_sectors(stream, track, cancellation)
            item = replace(item, outputs=_outputs(options, item, tracks, names, cancellation))
            location = item.outputs[0].location
            with open_directory(location.anchor) as directory:
                filesystem = _filesystem_type(directory)
                for output in item.outputs:
                    for part in output.path.relative_to(location.anchor).parts:
                        _validate_destination_name(filesystem, part)
                storage = _space(directory, item.outputs, item.disc.files)
                if storage > free_bytes(directory):
                    raise UnsafePath("Insufficient space for staged source, track outputs and publication")
            item = replace(item, storage=storage)
            replacements = []
            for output in item.outputs:
                existing = output.location.existing
                if existing:
                    if not options.replace_existing:
                        raise UnsafePath(f"Protected: {output.path.name} already exists")
                    if existing.identity in references:
                        raise UnsafePath(f"Destination aliases a referenced disc source: {output.path}")
                    if ownership.issues:
                        raise UnsafePath(f"Replacement cannot validate disc references: {ownership.issues[0]}")
                    output = replace(output, replacement=capture_replacement(output.path, existing, cancellation))
                replacements.append(output)
            item = replace(item, outputs=tuple(replacements), issue=tool.issue)
        except (OSError, UnsafePath) as error:
            item = replace(item, issue=str(error))
        candidates.append(item)

    conflicts = conflicting_paths(output.path for item in candidates for output in item.outputs)
    aliases = Counter(item.stamp.identity for item in candidates if item.stamp)
    candidates = tuple(replace(item, issue="Conflicting track destinations")
                       if any(tuple(part.casefold() for part in output.path.parts) in conflicts
                              for output in item.outputs)
                       else replace(item, issue="Repeated CUE descriptor inode")
                       if item.stamp and aliases[item.stamp.identity] > 1 else item for item in candidates)
    if options.delete_sources:
        candidates = tuple(_deletion_candidate(options, ownership, item, cancellation) for item in candidates)
    entries = tuple(Entry(Request(Action.GENERATE, item.path, output.path), item.stamp,
                          output.location.existing, output.location.identity, output.track.size)
                    for item in candidates for output in item.outputs)
    return IsoPlan(root=options.destination or root, entries=entries, options=options, tool=tool,
                   candidates=candidates, source_identity=identity, warnings=tuple(warnings), ownership=ownership)


def _deletion_candidate(options, ownership, item, cancellation):
    if item.issue:
        return replace(item, deletion_issue=item.issue)
    if not options.verify:
        return replace(item, deletion_issue="Enable Verify converted images before requesting deletion")
    try:
        originals = ownership.originals(options.source, item.path, item.inputs, cancellation)
    except (OSError, UnsafePath) as error:
        return replace(item, deletion_issue=str(error))
    return replace(item, originals=originals)


def _wav_header(size):
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", size - 8, b"WAVE", b"fmt ", 16, 1,
                       2, 44100, 176400, 4, 16, b"data", size - 44)


def _sectors(source, track, cancellation):
    source.seek(track.first_sector * SECTOR_SIZE)
    remaining = track.sectors
    while remaining:
        cancellation.check()
        count = min(remaining, 128)
        data = source.read(count * SECTOR_SIZE)
        if len(data) != count * SECTOR_SIZE:
            raise UnsafePath("Staged BIN is truncated")
        remaining -= count
        yield data


def _payload(block, track, *, extract=True):
    if track.audio:
        return block
    mode = 1 if track.track.mode == "MODE1/2352" else 2
    offset = 16 if mode == 1 else 24
    result = bytearray()
    for start in range(0, len(block), SECTOR_SIZE):
        sector = block[start:start + SECTOR_SIZE]
        if sector[:12] != SYNC or sector[15] != mode:
            raise UnsafePath(f"Track {track.track.number:02} has an invalid raw sector header")
        if mode == 2 and (sector[16:20] != sector[20:24] or sector[18] & 0x20):
            raise UnsafePath("MODE2 requires duplicated XA subheaders and Form 1 in every sector")
        if extract:
            result.extend(sector[offset:offset + 2048])
    return result


def _validate_sectors(stream, track, cancellation):
    if track.audio:
        gap = track.track.indexes[-1][1] - track.first_sector
        if not gap:
            return
        # A stored pregap with a raw data header may have a different mode
        # from the nominal audio track. Refuse to interpret it as PCM.
        for block in _sectors(stream, replace(track, sectors=gap), cancellation):
            if any(block[start:start + 12] == SYNC and block[start + 15] in (1, 2)
                   for start in range(0, len(block), SECTOR_SIZE)):
                raise UnsafePath(f"Track {track.track.number:02} has a stored audio pregap with raw data sectors")
        return
    for block in _sectors(stream, track, cancellation):
        _payload(block, track, extract=False)


def _verify_track(directory, source, track, cancellation, verify):
    name = track.staged_name
    stamp = stamp_at(directory, name)
    if stamp is None or stamp.size != track.size or stamp.links != 1:
        raise UnsafePath(f"Invalid staged length or file identity: {name}")
    with _staged_reader(directory, name, stamp) as output:
        if track.extension == ".wav" and output.read(44) != _wav_header(track.size):
            raise UnsafePath(f"Invalid stereo 44.1 kHz PCM WAV header: {name}")
        if verify:
            for block in _sectors(source, track, cancellation):
                expected = _payload(block, track)
                if output.read(len(expected)) != expected:
                    raise UnsafePath(f"Track content differs from the staged BIN: {name}")
    return stamp, _stage_digest(directory, name, cancellation, stamp)


def _recheck_sources(plan, item):
    if snapshot(plan.tool.path) != plan.tool.stamp:
        raise UnsafePath("bchunk changed after preview")
    for path, stamp in item.inputs:
        if snapshot(path) != stamp:
            raise UnsafePath(f"Disc source changed after preview: {path}")


def _recheck_destination(output, created, cancellation):
    current = inspect_output(output.path)
    expected = output.location
    if current != expected and (current.identity != created.get(current.anchor)
                                or current.existing != expected.existing):
        raise UnsafePath(f"Destination changed after preview: {output.path}")
    _case_check(output.path, current.anchor, cancellation, {})
    return current


def _track_progress(outputs, filename, report):
    tracks = {output.track.staged_name.encode("ascii"): output.track for output in outputs}
    current = None
    last = -1

    def update(line):
        nonlocal current, last
        header = re.fullmatch(rb" *([0-9]{1,2}): (track[0-9]{2}\.(?:iso|wav|cdr)) *", line)
        if header:
            track = tracks.get(header[2])
            current = track if track and track.track.number == int(header[1]) else None
            last = -1
        if current is None:
            return
        message = ("Extracting audio" if current.audio else "Converting data")
        stage = f"{message}: {filename} · track {current.track.number:02} (current track)"
        if header:
            report(Progress(stage, estimate_remaining=False, immediate=True))
            return
        match = re.fullmatch(rb" *[0-9]+/[0-9]+ +MB +\[[ *]{20}\] +([0-9]{1,3}) %", line)
        if match and last < (value := int(match[1])) < 100:
            last = value
            report(Progress(stage, items=value, total_items=100, estimate_remaining=False, immediate=True))

    return update


def _convert_file(plan, item, file_index, outputs, stage_fd, cancellation, report, progress, verified):
    source, expected = item.disc.files[file_index]
    stage = Path(f"/proc/{os.getpid()}/fd/{stage_fd}")
    progress(f"Preparing tracks from {source.name}")
    with (stage / "disc.bin").open("xb") as stream:
        _copy_snapshot(source, expected, stream, cancellation)
    staged = stamp_at(stage_fd, "disc.bin")
    if staged is None or staged.size != expected.size:
        raise UnsafePath("Staged BIN size differs from the source")
    if item.originals:
        original = next(original for original in item.originals if original.path == source)
        if _stage_digest(stage_fd, "disc.bin", cancellation, staged) != original.digest:
            raise UnsafePath("Staged BIN differs from the authorized original")
    # Use a single INDEX per track because bchunk does not distinguish INDEX 00 and 01.
    # Starting at the earliest stored sector retains pregap content. Explicit gap
    # commands describe virtual layout and add no sectors to the input BIN.
    tracks = tuple(replace(out.track.track, file=0, indexes=((1, out.track.first_sector),),
                           pregap=None, postgap=None) for out in outputs)
    canonical = replace(item.disc, files=((source, expected),), tracks=tracks)
    (stage / "disc.cue").write_text(canonical.descriptor(".cue", ["disc.bin"]), encoding="ascii")
    with _staged_reader(stage_fd, "disc.bin", staged) as stream:
        for output in outputs:
            _validate_sectors(stream, output.track, cancellation)
        _recheck_sources(plan, item)
        audio = any(output.track.audio for output in outputs)
        if audio and all(output.track.audio for output in outputs):
            progress("Extracting audio tracks")
        else:
            progress("Converting data and extracting audio tracks" if audio else "Converting data tracks")
        arguments = [str(plan.tool.path)]
        if audio and plan.options.wav:
            arguments.append("-w")
        try:
            run_process([*arguments, "disc.bin", "disc.cue", "track"], cancellation, cwd=stage,
                        on_line=_track_progress(outputs, item.path.name, report), backspace_updates=True)
        except ProcessFailure as error:
            detail = error.result.stderr.strip()[:300] if error.result else ""
            raise UnsafePath(f"bchunk: {error}" + (f" ({detail})" if detail else "")) from error
        expected_names = {"disc.bin", "disc.cue", *(out.track.staged_name for out in outputs)}
        # Btrfs may cap directory iteration at the entries present when opened.
        # Reopen the same anchored directory after the subprocess has created files.
        listing_fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=stage_fd)
        try:
            if directory_identity(listing_fd) != directory_identity(stage_fd):
                raise UnsafePath("Staging directory identity changed")
            actual_names = set(os.listdir(listing_fd))
        finally:
            os.close(listing_fd)
        if actual_names != expected_names:
            missing = ", ".join(sorted(expected_names - actual_names)) or "none"
            unexpected = ", ".join(repr(name) for name in sorted(actual_names - expected_names)[:5]) or "none"
            raise UnsafePath(f"bchunk output set differs from preview. Missing: {missing}. "
                             f"Unexpected: {unexpected}.")
        progress("Verifying outputs")
        return [(output, stage_fd, *_verify_track(stage_fd, stream, output.track, cancellation, verified))
                for output in outputs]


def _convert(plan, item, cancellation, report, created, record, published_proofs):
    _recheck_sources(plan, item)
    outputs = item.outputs
    if any(output.replacement for output in outputs):
        plan.ownership.revalidate(plan.options.source, cancellation, removed=set(), created=created)

    def progress(message):
        report(Progress(f"{message}: {item.path.name}", estimate_remaining=False, immediate=True))

    locations = [_recheck_destination(output, created, cancellation) for output in outputs]
    anchor = locations[0]
    parent = outputs[0].path.parent
    identity = anchor.identity if parent == anchor.anchor else create_destination_directory(
        anchor.anchor, parent, cancellation, root_identity=anchor.identity, created=created)
    # A split disc must pass all content checks before any group can publish.
    verified = plan.options.verify or len(item.disc.files) > 1 or any(output.replacement for output in outputs)
    with open_directory(parent) as directory:
        if directory_identity(directory) != identity:
            raise UnsafePath("Destination directory changed")
        if _space(directory, outputs, item.disc.files) > free_bytes(directory):
            raise UnsafePath("Insufficient destination storage")
        if any(output.replacement for output in outputs):
            check_replacement_capabilities(directory, cancellation)
        anchored = Path(f"/proc/{os.getpid()}/fd/{directory}")
        with tempfile.TemporaryDirectory(prefix=".romprepper-iso-", dir=anchored) as folder, ExitStack() as stack:
            proofs = []
            stage_root = os.open(Path(folder).name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            stack.callback(os.close, stage_root)
            if os.fstat(stage_root).st_mode & 0o077:
                raise UnsafePath("Mount options must allow private disc staging directories")
            for file_index, group in groupby(outputs, key=lambda output: output.track.track.file):
                cancellation.check()
                name = f"input-{file_index + 1:02}"
                os.mkdir(name, mode=0o700, dir_fd=stage_root)
                stage_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=stage_root)
                stack.callback(os.close, stage_fd)
                proofs.extend(_convert_file(plan, item, file_index, tuple(group), stage_fd,
                                            cancellation, report, progress, verified))
            _recheck_sources(plan, item)
            for output in outputs:
                _recheck_destination(output, created, cancellation)
            progress("Publishing outputs")
            for output, stage_fd, stamp, digest in proofs:
                cancellation.check()
                written_identity = None

                def recheck():
                    _recheck_sources(plan, item)
                    _case_check(output.path, parent, cancellation, {})
                    if output.replacement:
                        plan.ownership.revalidate(plan.options.source, cancellation, removed=set(), created=created)

                def write(stream):
                    nonlocal written_identity
                    written_identity = FileStamp.from_stat(os.fstat(stream.fileno())).identity
                    with _staged_reader(stage_fd, output.track.staged_name, stamp) as content:
                        while block := content.read(CHUNK_SIZE):
                            cancellation.check()
                            stream.write(block)
                    stream.flush()
                    stream.seek(0)
                    if stream_hash(stream, cancellation) != digest:
                        raise UnsafePath("Publication copy differs from the verified staging file")

                try:
                    recovery = publish_output(output.path, output.location.existing, identity,
                                              cancellation, write, replacement=bool(output.replacement),
                                              approval=output.replacement, expected_size=stamp.size,
                                              recheck=recheck)
                except PublishedOutputError as error:
                    record(output, verified, error.recovery)
                    raise
                record(output, verified, recovery)
                if plan.options.delete_sources and plan.options.verify:
                    published = snapshot(output.path)
                    if published is None or published.identity != written_identity or published.size != stamp.size:
                        raise UnsafePath(f"Published output changed before source validation: {output.path}")
                    published_proofs.append(VerifiedOutput(output.path, published, digest))


def _delete_iso_sources(plan, rows, proofs, approval, created, cancellation, report,
                        deleted, retained, warnings, failures):
    removed = set()

    def validate(isolated):
        cancellation.check()
        plan.ownership.revalidate(plan.options.source, cancellation, removed=removed | isolated, created=created)
        for path in isolated:
            if snapshot(path) is not None:
                raise UnsafePath(f"An original pathname was recreated during deletion: {path}")

    report(Progress("Revalidating source files and published outputs", estimate_remaining=False, immediate=True))
    try:
        validate(frozenset())
        verify_published(proofs, cancellation)
        for original in approval.originals:
            current = capture_original(plan.options.source, original.path, original.stamp, cancellation)
            if current != original:
                raise UnsafePath(f"Source changed after authorization: {original.path}")
        for item in rows:
            if not item.originals:
                continue
            report(Progress(f"Deleting verified source files: {item.path.name}",
                            estimate_remaining=False, immediate=True))
            result = delete_source_group(plan.options.source, item.originals, proofs, plan.id, "ISO track extraction",
                                         cancellation, approval=approval, revalidate=validate)
            deleted.extend(result.deleted)
            retained.extend(result.retained)
            removed.update(original.path for original in result.deleted)
            if result.issue:
                (warnings if result.cancelled else failures).append(result.issue)
                return result.cancelled
    except Cancelled as error:
        warnings.append(str(error))
        return True
    except (OSError, UnsafePath) as error:
        failures.append(f"Source deletion refused: {error}")
    return False


def execute_iso(plan, indices, cancellation, report, *, authorization=None, deletion=None):
    plan.revalidate(cancellation)
    selected = set(indices)
    if not selected or not selected <= plan.initial_selection:
        raise UnsafePath("Select ready disc images in the current preview")
    rows = tuple(plan.candidates[index] for index in sorted(selected))
    replacements = {output.path for item in rows for output in item.outputs if output.replacement}
    if replacements and (authorization is None or authorization.plan_id != plan.id
                         or authorization.replacements != replacements):
        raise UnsafePath("Confirm all destination replacements for this preview")
    approval = plan.deletion_approval(selected)
    if (approval.originals or deletion is not None) and deletion != approval:
        raise UnsafePath("Source deletion authorization must match the current preview and selection")
    if probe_bchunk(plan.options.executable, cancellation) != plan.tool:
        raise UnsafePath("bchunk capability or configuration changed. Refresh the preview.")
    committed, verified, failures, recoveries = [], [], [], []
    warnings = list(plan.warnings)
    skipped = [f"{item.path.name}: {item.issue}" for item in plan.candidates if item.issue]
    source_sizes = {stamp.identity: stamp.size for item in rows for _, stamp in item.inputs}
    sources = {str(path) for item in rows for path, _ in item.inputs}
    created = {}

    def record(output, proof, recovery):
        committed.append(output)
        if proof:
            verified.append(str(output.path))
        if recovery:
            recoveries.append(str(recovery))

    complete = 0
    cancelled = False
    published_proofs, deleted, retained = [], [], []
    for index, item in enumerate(rows):
        try:
            _convert(plan, item, cancellation, report, created, record, published_proofs)
            complete += 1
        except Cancelled:
            cancelled = True
            skipped.extend(f"Cancelled: {row.path.name}" for row in rows[index:])
            break
        except (OSError, UnsafePath, ProcessFailure) as error:
            failures.append(f"{item.path.name}: {error}")
            if isinstance(error, PublishedOutputError) and error.recovery:
                recoveries.append(str(error.recovery))
            elif getattr(error, "recovery", None):
                recoveries.append(str(error.recovery))
    if plan.options.delete_sources:
        warnings.extend(f"Source kept for {item.path.name}: {item.deletion_issue}"
                        for item in rows if item.deletion_issue)
    if approval.originals:
        if cancelled or failures or complete != len(rows) or len(published_proofs) != sum(len(row.outputs) for row in rows):
            warnings.append("Source deletion did not begin because conversion or verification was incomplete")
        else:
            cancelled = _delete_iso_sources(plan, rows, tuple(published_proofs), approval, created,
                                            cancellation, report, deleted, retained, warnings, failures)
    sources.difference_update(str(original.path) for original in deleted)
    sources.difference_update(path for path, _ in retained)
    warnings.extend(f"Retained source {path} at {location}" for path, location in retained)
    deleted_bytes = sum(original.stamp.size for original in deleted)
    state = (State.CANCELLED if cancelled else State.FAILED if failures else State.WARNINGS
             if warnings or skipped else State.COMPLETED)
    audio = sum(out.track.audio for out in committed)
    output_bytes = sum(out.track.size for out in committed)
    source_bytes = sum(source_sizes.values())
    return IsoResult(tuple(str(out.path) for out in committed), tuple(skipped), tuple(warnings), tuple(failures),
                     f"Selected {len(rows)} · Processed {complete} · ISO {len(committed)-audio} · Audio {audio} · "
                     f"Content verified {len(verified)} · Failed {len(failures)}\n"
                     f"{source_bytes:,} selected source bytes · {output_bytes:,} published bytes\n"
                     f"{len(sources)} source files preserved · {len(deleted)} permanently deleted "
                     f"({deleted_bytes:,} logical bytes) · {len(retained)} retained in staging",
                     state, committed=bool(committed), recoveries=tuple(dict.fromkeys(recoveries)),
                     verification=(PRESERVATION, *(f"Track content matched: {path}" for path in verified)),
                     kept_sources=tuple(sorted(sources)), deleted_sources=tuple(str(o.path) for o in deleted),
                     deleted_source_bytes=deleted_bytes, source_recoveries=tuple(path for _, path in retained))
