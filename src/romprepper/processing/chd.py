"""CHD planning, contained conversion, verification and safe publication."""

import errno
import os
import re
import stat
import struct
import tempfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from ..dependencies import Availability, UTILITIES, chdman_commands, detect, supports_chd_conversion
from .cancellation import Cancelled
from .disc_equivalence import compare_cd
from .disc_sets import disc_label, set_issue
from .disc_images import EXTENSIONS, GD_HIGH_DENSITY_LBA, Disc, read_disc
from .disc_ownership import Ownership, reserved as _reserved, scan_ownership, source_boundary
from .files import (
    CHUNK_SIZE, FileStamp, PublishedOutputError, UnsafePath, _filesystem_type, _validate_destination_name,
    _validate_destination_size, absolute, create_destination_directory, directory_identity,
    free_bytes, open_directory, publish_output, regular_reader,
    snapshot, stamp_at, stream_hash,
)
from .game_lists import OutputLocation, inspect_output
from .game_transfer import _case_check, conflicting_paths
from .operations import Progress, Result, State
from .plans import Action, Entry, Plan, Request
from .processes import ProcessFailure, run_process
from .replacement import Replacement, capture_replacement, check_replacement_capabilities
from .source_deletion import DeletionApproval, delete_source_group
from .source_recovery import Original, VerifiedOutput, verify_published

COPY_MARGIN = 4 * 1024**2
COMMANDS = {"CD": "createcd", "DVD": "createdvd"}
TRACK_TYPES = {"MODE1/2048": "MODE1", "MODE1/2352": "MODE1_RAW", "MODE2/2352": "MODE2_RAW", "AUDIO": "AUDIO"}



@dataclass(frozen=True)
class ChdOptions:
    source: Path | None
    individual: Path | None = None
    destination: Path | None = None
    media: str = "Automatic"
    recursive: bool = True
    verify: bool = True
    replace_existing: bool = False
    executable: str = ""
    delete_sources: bool = False


@dataclass(frozen=True)
class ChdTool:
    path: Path | None = None
    stamp: FileStamp | None = None
    version: str = ""
    commands: frozenset[str] = frozenset()
    issue: str = ""


@dataclass(frozen=True)
class ChdCandidate:
    path: Path
    stamp: FileStamp | None = None
    disc: Disc | None = None
    output: Path | None = None
    location: OutputLocation | None = None
    replacement: Replacement | None = None
    storage: int = 0
    issue: str = ""
    shared: tuple[Path, ...] = ()
    originals: tuple[Original, ...] = ()
    deletion_issue: str = ""
    classification: str = ""
    group: tuple[Path, ...] = ()

    @property
    def inputs(self):
        if self.disc is None:
            return ()
        return tuple(dict(((self.path, self.stamp), *self.disc.files)).items())


@dataclass(frozen=True, kw_only=True)
class ChdPlan(Plan):
    options: ChdOptions
    tool: ChdTool
    candidates: tuple[ChdCandidate, ...]
    source_identity: tuple[int, int]
    warnings: tuple[str, ...] = ()
    ownership: Ownership | None = None
    discovered: tuple[Path, ...] = ()

    @property
    def initial_selection(self):
        return {index for index, item in enumerate(self.candidates) if not item.issue}

    def deletion_approval(self, indices):
        selection = tuple(sorted(set(indices)))
        if not set(selection) <= self.initial_selection:
            raise UnsafePath("Select ready images before confirming source deletion")
        chosen = {self.candidates[index].path for index in selection if self.candidates[index].originals}
        originals = tuple(original for index in selection if chosen.issuperset(self.candidates[index].group)
                          for original in self.candidates[index].originals)
        return DeletionApproval(self.id, selection, originals)

    def revalidate(self, cancellation, authorization=None, *, available_dependencies=frozenset()):
        cancellation.check()
        with open_directory(self.options.source) as directory:
            if directory_identity(directory) != self.source_identity:
                raise UnsafePath("Source directory changed after preview")


@dataclass(frozen=True)
class ChdResult(Result):
    recoveries: tuple[str, ...] = ()
    verification: tuple[str, ...] = ()
    source_bytes: int = 0
    output_bytes: int = 0
    deleted_sources: tuple[str, ...] = ()
    kept_sources: tuple[str, ...] = ()
    deleted_source_bytes: int = 0
    source_recoveries: tuple[str, ...] = ()


def probe_chdman(custom, cancellation):
    utility = next(item for item in UTILITIES if item.key == "chdman")
    result, = detect({"chdman": custom}, cancellation, utilities=(utility,))
    if result.status is not Availability.AVAILABLE:
        return ChdTool(issue=f"chdman: {result.status.value}. {result.detail + '. ' if result.detail else ''}"
                             "Configure a compatible executable in Settings → Dependencies.")
    try:
        path = Path(result.path).resolve(strict=True)
        stamp = snapshot(path)
        output = run_process([str(path)], cancellation, timeout=2, output_limit=32768, check=False)
        commands = chdman_commands(path, output.stdout + "\n" + output.stderr)
        if output.truncated or not supports_chd_conversion(commands):
            return ChdTool(issue="chdman did not identify compatible conversion and information commands.")
        if stamp is None or snapshot(path) != stamp:
            raise UnsafePath("chdman changed while checking its capabilities")
    except (OSError, UnsafePath, ProcessFailure) as error:
        return ChdTool(issue=f"chdman could not be checked: {error}")
    return ChdTool(path, stamp, result.version, commands)


def _discover(root, recursive, cancellation, *, extensions=EXTENSIONS):
    paths, pending, seen, warnings = [], [root], set(), []
    while pending:
        cancellation.check()
        folder = pending.pop()
        try:
            with open_directory(folder) as directory, os.scandir(directory) as listing:
                identity = directory_identity(directory)
                if identity in seen:
                    continue
                seen.add(identity)
                for entry in listing:
                    cancellation.check()
                    if _reserved(entry.name):
                        continue
                    path = folder / entry.name
                    if recursive and entry.is_dir(follow_symlinks=False):
                        pending.append(path)
                    elif path.suffix.casefold() in extensions:
                        paths.append(path)
        except OSError as error:
            if folder == root:
                raise
            warnings.append(f"Reference scan incomplete at {folder}: {error}")
    return sorted(paths, key=lambda p: (str(p).casefold(), str(p))), warnings


def _staging_bytes(disc, verify, delete=False):
    # Conservative reserve for a staged snapshot, CHD plus publication copy,
    # and, on verified DVD, a raw readback. This is not a compressed size prediction.
    bound = disc.logical_bytes * 2 + COPY_MARGIN
    source = sum(stamp.size for _, stamp in disc.files)
    return source + 256 * 1024 + 2 * bound + (disc.logical_bytes if verify and (disc.kind == "DVD" or delete) else 0), bound


def _game_output_folder(root, title):
    organized = root / f"{title}.m3u"
    try:
        with open_directory(root) as parent:
            candidate = os.stat(organized.name, dir_fd=parent, follow_symlinks=False)
            if stat.S_ISDIR(candidate.st_mode):
                with open_directory(organized) as directory:
                    if stamp_at(directory, organized.name) is not None:
                        return organized
    except FileNotFoundError:
        pass
    return root / title


def _locate_output(options, item, path, names, cancellation):
    location = inspect_output(path)
    _case_check(path, location.anchor, cancellation, names)
    storage, bound = _staging_bytes(item.disc, options.verify or location.existing is not None, options.delete_sources)
    with open_directory(location.anchor) as folder:
        filesystem = _filesystem_type(folder)
        for part in path.relative_to(location.anchor).parts:
            _validate_destination_name(filesystem, part)
        _validate_destination_size(filesystem, max(bound, *(stamp.size for _, stamp in item.disc.files)))
        if storage > free_bytes(folder):
            raise UnsafePath("Insufficient space for staged source, conversion, verification and publication")
    return path, location, storage


def prepare_chd(options, cancellation, report=lambda _: None):
    individual = absolute(options.individual) if options.individual else None
    options = replace(options, source=source_boundary(options.source, individual),
                      destination=absolute(options.destination) if options.destination else None,
                      individual=individual)
    if options.media not in {"Automatic", "CD", "DVD"}:
        raise UnsafePath("Select Automatic, CD or DVD")
    if any(_reserved(part) for part in options.source.parts):
        raise UnsafePath("Choose a source outside processing and recovery directories")
    with open_directory(options.source) as directory:
        identity = directory_identity(directory)
    if options.individual and (not options.individual.is_relative_to(options.source)
                               or options.individual == options.source
                               or options.individual.suffix.casefold() not in EXTENSIONS
                               or any(_reserved(part) for part in options.individual.parts)):
        raise UnsafePath("Choose an individual CUE, GDI or ISO inside the source folder")
    tool = probe_chdman(options.executable, cancellation)
    discovered, warnings = _discover(options.source, options.recursive or bool(options.individual)
                                     or options.delete_sources, cancellation)
    ownership = scan_ownership(options.source, cancellation) if (
        options.delete_sources or any(path.suffix.casefold() == ".iso" for path in discovered)
        and any(path.suffix.casefold() in {".cue", ".gdi"} for path in discovered)) else None
    tracks = {track: stamp for _, _, inputs in ownership.descriptors for track, stamp in inputs} if ownership else {}
    track_paths = set(tracks)
    if tracks:
        identities = {stamp.identity for stamp in tracks.values()}
        for path in discovered:
            cancellation.check()
            if path.suffix.casefold() == ".iso" and path not in track_paths:
                try:
                    stamp = snapshot(path)
                except (OSError, UnsafePath):
                    continue
                if stamp is not None and stamp.identity in identities:
                    track_paths.add(path)
    labels = {path: disc_label(options.source, path) for path in discovered if path not in track_paths}
    groups = defaultdict(list)
    for path, label in labels.items():
        groups[label.key].append(path)
    group_issues = {key: set_issue([labels[path] for path in group]) for key, group in groups.items()}
    candidates, names, references = [], {}, {}
    if options.individual and options.individual not in discovered:
        discovered.append(options.individual)
    for path in discovered:
        cancellation.check()
        selected = (path == options.individual if options.individual else
                    options.recursive or path.parent == options.source)
        if path in track_paths:
            if path == options.individual:
                candidates.append(ChdCandidate(path, shared=(path,),
                                               issue="This file is a shared track referenced by a disc descriptor"))
            continue
        item = ChdCandidate(path)
        try:
            report(Progress(f"Inspecting {path.name}", estimate_remaining=False, immediate=True))
            stamp = snapshot(path)
            if stamp is None:
                raise UnsafePath("Image disappeared during discovery")
            item = replace(item, stamp=stamp)
            # Other descriptors still participate in relationship checks.
            media = options.media if selected else "Automatic"
            try:
                disc = read_disc(options.source, path, stamp, media, inspection_only=not selected)
            except UnsafePath:
                if path.suffix.casefold() in {".cue", ".gdi"} and media == "DVD":
                    disc = read_disc(options.source, path, stamp, "CD")
                    for _, track_stamp in disc.files:
                        references.setdefault(track_stamp.identity, set()).add(path)
                raise
            for _, track_stamp in disc.files:
                references.setdefault(track_stamp.identity, set()).add(path)
            if not selected:
                continue
            item = replace(item, disc=disc)
            label = labels[path]
            group = tuple(groups.get(label.key, (path,)))
            issue = group_issues[label.key]
            root = options.destination or options.source
            if label.number and label.total != 1:
                title = labels[group[0]].title if group[0] in labels else label.title
                if _reserved(title) or title in {".", ".."}:
                    raise UnsafePath("Unsafe game folder name")
                filename = f"{title} (Disc {label.number}).chd"
                folder = _game_output_folder(root, title)
                if folder != root / title and inspect_output(root / title / filename).existing is not None:
                    raise UnsafePath("Conflicting CHDs in both game folder layouts")
                path_out = folder / filename
                classification = f"Multi-disc · {title} · Disc {label.number}"
            else:
                path_out = root / path.with_suffix(".chd").name
                classification = "Single disc"
            item = replace(item, classification=classification, group=group)
            path_out, location, storage = _locate_output(options, item, path_out, names, cancellation)
            item = replace(item, output=path_out, location=location, storage=storage)
            if issue:
                raise UnsafePath(issue)
            existing = location.existing
            if existing:
                if existing.identity in {s.identity for _, s in item.inputs}:
                    raise UnsafePath("Destination aliases an original disc file")
                if not options.replace_existing:
                    raise UnsafePath("Protected: output already exists")
                item = replace(item, replacement=capture_replacement(path_out, existing, cancellation))
            issue = tool.issue
            if not issue and COMMANDS[disc.kind] not in tool.commands:
                issue = f"chdman lacks {COMMANDS[disc.kind]} for this image"
            if not issue and (options.verify or existing) and "verify" not in tool.commands:
                issue = "chdman lacks the required integrity verification command"
            item = replace(item, issue=issue)
        except (OSError, UnsafePath) as error:
            item = replace(item, issue=str(error))
            if path.suffix.casefold() in {".cue", ".gdi"} and item.disc is None:
                warnings.append(f"Reference scan incomplete for {path}: {error}")
        if selected:
            candidates.append(item)
    conflicts = conflicting_paths(item.output for item in candidates if item.output is not None)
    aliases = Counter(item.stamp.identity for item in candidates if item.stamp is not None)
    candidates = tuple(replace(
        item, shared=tuple(path for path, stamp in item.disc.files if len(references[stamp.identity]) > 1)
        if item.disc else item.shared,
        issue="Conflicting CHD destinations" if item.output and tuple(p.casefold() for p in item.output.parts) in conflicts
        else "Repeated disc image inode in discovery" if item.stamp and aliases[item.stamp.identity] > 1
        else item.issue,
    ) for item in candidates)
    if options.delete_sources:
        candidates = tuple(_deletion_candidate(options, tool, ownership, item, cancellation)
                           for item in candidates)
    entries = tuple(Entry(Request(Action.COPY, item.path, item.output), item.stamp,
                          item.location.existing, item.location.identity)
                    for item in candidates if item.output is not None)
    return ChdPlan(root=options.destination or options.source, entries=entries, options=options,
                   candidates=candidates, tool=tool, source_identity=identity, warnings=tuple(warnings),
                   ownership=ownership if options.delete_sources else None, discovered=tuple(discovered))


def _deletion_candidate(options, tool, ownership, item, cancellation):
    if item.issue:
        return replace(item, deletion_issue=item.issue)
    if options.individual and len(item.group) > 1:
        return replace(item, deletion_issue="Select the complete game set from the source system folder")
    if not options.verify:
        return replace(item, deletion_issue="Enable Verify converted images before requesting deletion")
    command = "extractdvd" if item.disc.kind == "DVD" else "extractcd"
    if command not in tool.commands:
        return replace(item, deletion_issue=f"chdman does not expose required {command} readback")
    try:
        originals = ownership.originals(options.source, item.path, item.inputs, cancellation)
    except (OSError, UnsafePath) as error:
        return replace(item, deletion_issue=str(error))
    return replace(item, originals=originals)


def _copy_snapshot(source, expected, stream, cancellation):
    with regular_reader(source, expected) as (original, _):
        while block := original.read(CHUNK_SIZE):
            cancellation.check()
            stream.write(block)


@contextmanager
def _staged_reader(directory, name, expected):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if FileStamp.from_stat(os.fstat(fd)) != expected:
            raise UnsafePath("Staged file changed before reading")
        yield stream
        if FileStamp.from_stat(os.fstat(fd)) != expected or stamp_at(directory, name) != expected:
            raise UnsafePath("Staged file changed during reading")


def _stage_digest(directory, name, cancellation, expected=None):
    expected = expected or stamp_at(directory, name)
    if expected is None:
        raise UnsafePath(f"Missing staged verification file: {name}")
    with _staged_reader(directory, name, expected) as stream:
        return stream_hash(stream, cancellation)


def _inspect_chd(directory, name, disc, cancellation):
    """Validate v5 header and bounded metadata independently of chdman output text."""
    stamp = stamp_at(directory, name)
    if stamp is None:
        raise UnsafePath("chdman produced no CHD")
    with _staged_reader(directory, name, stamp) as stream:
        header = stream.read(124)
        if (len(header) != 124 or header[:8] != b"MComprHD"
                or struct.unpack_from(">II", header, 8) != (124, 5)
                or any(header[104:124])):
            raise UnsafePath("Expected a standalone CHD v5 file")
        logical, map_offset, offset, hunk, unit = struct.unpack_from(">QQQII", header, 32)
        if not 124 <= map_offset < stamp.size or not 0 < logical <= disc.logical_bytes or not hunk or hunk % (unit or 1):
            raise UnsafePath("Invalid CHD size, map or geometry")
        tags, tracks, gd_frames, visited = [], [], [], set()
        while offset:
            cancellation.check()
            if offset in visited or len(visited) >= 128 or not 124 <= offset <= stamp.size - 16:
                raise UnsafePath("Invalid or excessive CHD metadata")
            visited.add(offset)
            stream.seek(offset)
            tag, flags_size, following = struct.unpack(">4sIQ", stream.read(16))
            size = flags_size & 0xffffff
            if size > 4096 or offset + 16 + size > stamp.size:
                raise UnsafePath("Invalid CHD metadata length")
            tags.append(tag)
            if tag in {b"CHTR", b"CHT2", b"CHGT", b"CHGD"}:
                text = stream.read(size).rstrip(b"\0").decode("ascii", "replace")
                match = re.match(r"TRACK:(\d+) TYPE:(\S+) SUBTYPE:NONE FRAMES:(\d+)", text)
                if not match or int(match[3]) <= 0:
                    raise UnsafePath("Invalid CHD track metadata")
                tracks.append((int(match[1]), match[2]))
                if tag in {b"CHGT", b"CHGD"}:
                    gd_frames.append(int(match[3]))
            offset = following
    if disc.kind == "DVD":
        if unit != 2048 or tags != [b"DVD "] or logical != disc.logical_bytes:
            raise UnsafePath("CHD does not match the planned DVD media and logical size")
    elif (unit != 2448 or logical % unit or b"DVD " in tags
          or tracks != [(track.number, TRACK_TYPES[track.mode]) for track in disc.tracks]):
        raise UnsafePath("CHD does not match the planned CD track order and modes")
    if disc.gd_cue:
        low_tracks = sum(track.density == disc.tracks[0].density for track in disc.tracks)
        if len(gd_frames) != len(disc.tracks) or sum(gd_frames[:low_tracks]) != GD_HIGH_DENSITY_LBA:
            raise UnsafePath("CHD does not preserve the GD-ROM density boundary")
    return stamp


def _conversion_progress(report, filename):
    """Consume complete MAME compression updates on either pipe."""
    last = -1

    def update(line):
        nonlocal last
        match = re.fullmatch(rb"Compressing, ([0-9]{1,3}(?:\.[0-9])?)% complete\.\.\. \(ratio=[0-9.]+%\)[ \t]*", line)
        if match:
            amount = round(float(match[1]) * 10)
            if last < amount < 1000:
                last = amount
                report(Progress(f"Converting to CHD: {filename} (current file)",
                                items=amount, total_items=1000, estimate_remaining=False, immediate=True))

    return update


def _convert(plan, item, cancellation, report, created):
    options, tool, disc = plan.options, plan.tool, item.disc
    verify = options.verify or item.replacement is not None

    def recheck():
        if snapshot(tool.path) != tool.stamp:
            raise UnsafePath("chdman changed after preview")
        for path, stamp in item.inputs:
            if snapshot(path) != stamp:
                raise UnsafePath(f"Disc source changed: {path}")

    recheck()
    current = inspect_output(item.output)
    expected = item.location
    if current != expected and (
        current.identity != created.get(current.anchor)
        or current.existing != expected.existing
    ):
        raise UnsafePath("Destination changed after preview")
    _case_check(item.output, current.anchor, cancellation, {})
    if item.output.parent != current.anchor:
        identity = create_destination_directory(current.anchor, item.output.parent, cancellation,
                                                root_identity=current.identity, created=created)
    else:
        identity = current.identity
    with open_directory(item.output.parent) as directory:
        if directory_identity(directory) != identity or free_bytes(directory) < item.storage:
            raise UnsafePath("Destination changed or no longer has enough free space")
        if item.replacement:
            if expected.existing.links != 1:
                raise UnsafePath("Protected replacement requires an output with exactly one link")
            check_replacement_capabilities(directory, cancellation)
        anchored = Path(f"/proc/{os.getpid()}/fd/{directory}")
        with tempfile.TemporaryDirectory(prefix=".romprepper-chd-", dir=anchored) as folder:
            stage_fd = os.open(Path(folder).name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            try:
                stage = Path(f"/proc/{os.getpid()}/fd/{stage_fd}")
                if os.fstat(stage_fd).st_mode & 0o077:
                    raise UnsafePath("Mount options must allow private disc staging directories")
                names, copied = [], []
                for index, (source, stamp) in enumerate(disc.files, 1):
                    name = f"track-{index:02}.bin"
                    names.append(name)
                    report(Progress(f"Preparing source files: {source.name}", estimate_remaining=False, immediate=True))
                    with (stage / name).open("xb") as stream:
                        _copy_snapshot(source, stamp, stream, cancellation)
                    copy_stamp = stamp_at(stage_fd, name)
                    if item.originals:
                        approved = next(original for original in item.originals if original.path == source)
                        if (copy_stamp is None or copy_stamp.size != stamp.size
                                or _stage_digest(stage_fd, name, cancellation, copy_stamp) != approved.digest):
                            raise UnsafePath("Staged source differs from the approved original")
                    copied.append((name, copy_stamp))
                suffix = item.path.suffix.casefold()
                if disc.kind == "DVD":
                    source_name = names[0]
                else:
                    descriptor_suffix = ".gdi" if suffix == ".gdi" else ".cue"
                    source_name = "disc" + descriptor_suffix
                    (stage / source_name).write_text(disc.descriptor(descriptor_suffix, names), encoding="ascii")

                def invoke(*args, on_line=None):
                    recheck()
                    try:
                        return run_process([str(tool.path), *args], cancellation, cwd=stage, on_line=on_line)
                    except ProcessFailure as error:
                        detail = " ".join((error.result.stderr if error.result else "").split())[-350:]
                        raise UnsafePath(f"chdman {args[0]} failed: {detail or str(error)}") from error

                dvd_digest = (_stage_digest(stage_fd, names[0], cancellation)
                              if verify and disc.kind == "DVD" and "extractdvd" in tool.commands else None)
                report(Progress(f"Converting to CHD: {item.path.name} (current file)", estimate_remaining=False, immediate=True))
                invoke(COMMANDS[disc.kind], "-i", source_name, "-o", "output.chd",
                       on_line=_conversion_progress(report, item.path.name))
                stamped = _inspect_chd(stage_fd, "output.chd", disc, cancellation)
                invoke("info", "-i", "output.chd")
                if stamp_at(stage_fd, "output.chd") != stamped:
                    raise UnsafePath("Staged CHD changed during inspection")
                evidence = "CHD type and layout checked"
                if verify:
                    report(Progress(f"Verifying CHD integrity: {item.path.name}", estimate_remaining=False, immediate=True))
                    checked = invoke("verify", "-i", "output.chd")
                    verification_text = checked.stdout + "\n" + checked.stderr
                    if (checked.truncated or re.search(r"(?im)^\s*error:", verification_text)
                            or any(f"{part} SHA1 verification successful!" not in verification_text
                                   for part in ("Raw", "Overall"))):
                        raise UnsafePath("chdman did not confirm both raw and overall CHD integrity")
                    evidence += "; chdman integrity passed"
                    if dvd_digest is not None:
                        report(Progress(f"Comparing disc contents: {item.path.name}", estimate_remaining=False, immediate=True))
                        invoke("extractdvd", "-i", "output.chd", "-o", "readback.iso")
                        readback = stamp_at(stage_fd, "readback.iso")
                        if (readback is None or readback.size != disc.logical_bytes
                                or dvd_digest != _stage_digest(stage_fd, "readback.iso", cancellation, readback)):
                            raise UnsafePath("DVD logical readback differs from the staged source")
                        evidence += "; DVD logical SHA-256 matched"
                    elif item.originals:
                        report(Progress(f"Comparing disc contents: {item.path.name}", estimate_remaining=False, immediate=True))
                        descriptor = "readback" + descriptor_suffix
                        invoke("extractcd", "-i", "output.chd", "-o", descriptor,
                               "-ob", "readback-%t.bin", "-sb")
                        compare_cd(stage_fd, descriptor, copied, disc.tracks,
                                   lambda name, expected: _staged_reader(stage_fd, name, expected), cancellation)
                        evidence += "; CD track layout and sector SHA-256 matched"
                    else:
                        evidence += "; source equivalence not established"
                else:
                    evidence += "; integrity verification disabled"
                if stamp_at(stage_fd, "output.chd") != stamped:
                    raise UnsafePath("Staged CHD changed during verification")
                recheck()
                digest = _stage_digest(stage_fd, "output.chd", cancellation, stamped)

                def write(stream):
                    with _staged_reader(stage_fd, "output.chd", stamped) as staged:
                        while block := staged.read(CHUNK_SIZE):
                            cancellation.check()
                            stream.write(block)
                    stream.flush()
                    stream.seek(0)
                    if stream_hash(stream, cancellation) != digest:
                        raise UnsafePath("Publication copy differs from the verified CHD")

                report(Progress(f"Publishing output: {item.output.name}", estimate_remaining=False, immediate=True))
                try:
                    receipt = publish_output(item.output, item.location.existing, identity, cancellation, write,
                                             replacement=bool(item.replacement), approval=item.replacement,
                                             recheck=recheck, expected_size=stamped.size)
                except PublishedOutputError as error:
                    return stamped.size, evidence, error.recovery, str(error), None
                proof = None
                if item.originals:
                    # The exclusive publisher installed the bytes just hashed above.
                    try:
                        published = snapshot(item.output)
                    except (OSError, UnsafePath):
                        published = None
                    if published is not None and published.size == stamped.size:
                        proof = VerifiedOutput(item.output, published, digest)
                return stamped.size, evidence, receipt, None, proof

            finally:
                os.close(stage_fd)


def _remove_empty_source_folders(plan, removed, cancellation, warnings):
    root = plan.options.source
    identities = dict(plan.ownership.directories)
    folders = {folder for path in removed for folder in path.parents
               if folder != root and folder.is_relative_to(root) and folder in identities}
    for folder in sorted(folders, key=lambda path: (-len(path.parts), path)):
        cancellation.check()
        try:
            with open_directory(folder.parent) as parent:
                if directory_identity(parent) != identities.get(folder.parent):
                    raise UnsafePath("Source parent changed after preview")
                info = os.stat(folder.name, dir_fd=parent, follow_symlinks=False)
                if (info.st_dev, info.st_ino) != identities[folder]:
                    raise UnsafePath("Source folder changed after preview")
                os.rmdir(folder.name, dir_fd=parent)
                os.fsync(parent)
        except OSError as error:
            if error.errno not in {errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST}:
                warnings.append(f"Could not remove empty folder {folder}: {error}")
        except UnsafePath as error:
            warnings.append(f"Kept folder {folder}: {error}")


def execute_chd(plan, indices, cancellation, report, *, authorization=None, deletion=None):
    plan.revalidate(cancellation)
    selection = tuple(sorted(set(indices)))
    if not selection or not set(selection) <= plan.initial_selection:
        raise UnsafePath("Select ready disc images in the current preview")
    current, _ = _discover(plan.options.source, plan.options.recursive or bool(plan.options.individual)
                           or plan.options.delete_sources, cancellation)
    if tuple(current) != plan.discovered:
        raise UnsafePath("Disc set membership changed after preview")
    rows = tuple(plan.candidates[index] for index in selection)
    replacements = {item.output for item in rows if item.replacement}
    if replacements and (authorization is None or authorization.plan_id != plan.id
                         or authorization.replacements != replacements):
        raise UnsafePath("Confirm the exact destination replacements for this preview")
    expected_deletion = plan.deletion_approval(selection)
    if (expected_deletion.originals or deletion is not None) and deletion != expected_deletion:
        raise UnsafePath("Source deletion authorization must match the current preview and selection")
    if probe_chdman(plan.options.executable, cancellation) != plan.tool:
        raise UnsafePath("chdman capability or configuration changed. Refresh the preview.")
    completed, skipped, errors, verification, notes, recoveries = [], [], [], [], [], []
    warnings = list(plan.warnings)
    source_sizes, output_bytes = {}, 0
    fully_verified = 0
    cancelled = False
    created, proofs = {}, {}
    removed, deleted, retained = set(), [], []
    for row in rows:
        for _, stamp in row.inputs:
            source_sizes[stamp.identity] = stamp.size
    for index, item in enumerate(rows):
        try:
            cancellation.check()
            size, evidence, recovery, warning, proof = _convert(plan, item, cancellation, report, created)
            if proof:
                proofs[item.path] = proof
            if warning:
                warnings.append(f"{item.path.name}: {warning}")
            completed.append(str(item.output))
            output_bytes += size
            fully_verified += int(plan.options.verify or item.replacement is not None)
            verification.append(f"{item.path.name}: {evidence}")
            comparison = sum({stamp.identity: stamp.size for _, stamp in item.inputs}.values()) - size
            notes.append(f"{item.path.name}: {size:,} CHD bytes, size change {-comparison:+,} bytes")
            if recovery:
                recoveries.append(str(recovery))
        except Cancelled as error:
            cancelled = True
            warnings.append(f"{item.path.name}: {error}")
            skipped.extend(f"Cancelled: {row.path.name}" for row in rows[index:])
            break
        except (OSError, UnsafePath) as error:
            errors.append(f"{item.path.name}: {error}")
    if plan.ownership:
        warnings.extend(f"Source kept for {item.path.name}: {item.deletion_issue}"
                        for item in rows if item.deletion_issue)
    eligible = tuple(item for item in rows if item.originals
                     and set(item.originals) <= set(expected_deletion.originals))
    if plan.ownership:
        warnings.extend(f"Source kept for {item.path.name}: select every eligible disc in the game set"
                        for item in rows if item.originals and item not in eligible)
    if expected_deletion.originals:
        if cancelled or errors or len(completed) != len(rows) or any(item.path not in proofs for item in eligible):
            warnings.append("Source deletion did not begin because conversion or verification was incomplete")
        else:
            def validate(isolated):
                cancellation.check()
                plan.ownership.revalidate(plan.options.source, cancellation, removed=removed | isolated, created=created)
                for path in isolated:
                    if snapshot(path) is not None:
                        raise UnsafePath(f"An original pathname was recreated during deletion: {path}")

            try:
                report(Progress("Revalidating disc ownership and published outputs", estimate_remaining=False, immediate=True))
                validate(frozenset())
                current, discovery_issues = _discover(plan.options.source, True, cancellation)
                if discovery_issues or tuple(current) != plan.discovered:
                    raise UnsafePath("Disc set membership changed after preview")
                verify_published(tuple(proofs[item.path] for item in eligible), cancellation)
                for item in eligible:
                    report(Progress(f"Deleting verified source files: {item.path.name}", estimate_remaining=False, immediate=True))
                    result = delete_source_group(
                        plan.options.source, item.originals, (proofs[item.path],), plan.id,
                        f"CHD {item.disc.kind}", cancellation, approval=deletion, revalidate=validate,
                    )
                    deleted.extend(result.deleted)
                    retained.extend(result.retained)
                    removed.update(original.path for original in result.deleted)
                    if result.issue:
                        if result.cancelled:
                            warnings.append(result.issue)
                        else:
                            errors.append(result.issue)
                        cancelled = result.cancelled
                        break
                else:
                    _remove_empty_source_folders(plan, removed, cancellation, warnings)
            except Cancelled as error:
                cancelled = True
                warnings.append(str(error))
            except (OSError, UnsafePath) as error:
                errors.append(f"Source deletion refused: {error}")
    deleted_bytes = sum(original.stamp.size for original in deleted)
    # Interrupted bytes are reported with their staging path rather than as deleted.
    retained_originals = {source for source, _ in retained}
    kept = {str(path) for item in rows for path, _ in item.inputs
            if path not in removed and str(path) not in retained_originals} if plan.ownership else set()
    warnings.extend(f"Retained source {source} at {location}" for source, location in retained)
    skipped.extend(f"{item.path.name}: {item.issue}" for item in plan.candidates if item.issue)
    source_bytes = sum(source_sizes.values())
    state = State.CANCELLED if cancelled else State.FAILED if errors else State.WARNINGS if skipped or warnings else State.COMPLETED
    return ChdResult(
        completed=tuple(completed), skipped=tuple(skipped), warnings=tuple(warnings), errors=tuple(errors),
        summary=f"Selected {len(rows):,} · Converted {len(completed):,} · Integrity verified {fully_verified:,} · Skipped {len(skipped):,} · Failed {len(errors):,}\n"
                f"{source_bytes:,} selected source bytes (unique files) · {output_bytes:,} published CHD bytes\n"
                + (f"{len(deleted):,} source files permanently deleted ({deleted_bytes:,} logical bytes) · "
                   f"{len(set(kept)):,} kept in place · {len(retained):,} retained in staging"
                   if plan.ownership else "All originals retained. No source space reclaimed."),
        state=state, committed=bool(completed), recoveries=tuple(recoveries),
        verification=tuple((*verification, *notes)), source_bytes=source_bytes, output_bytes=output_bytes,
        deleted_sources=tuple(str(original.path) for original in deleted), deleted_source_bytes=deleted_bytes,
        kept_sources=tuple(sorted(set(kept))), source_recoveries=tuple(location for _, location in retained),
    )
