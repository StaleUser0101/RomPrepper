"""Preview and organize complete multi-disc game folders."""

import os
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

from .cancellation import Cancelled
from .disc_ownership import reserved, scan_ownership
from .disc_sets import disc_label, disc_tags, normalized, set_issue
from .files import (
    UnsafePath, _filesystem_type, _validate_destination_name, absolute, directory_identity,
    open_directory, regular_reader, rename_noreplace, snapshot,
)
from .game_lists import inspect_output
from .game_transfer import _case_check
from .operations import Progress, State
from .plans import Action, Entry, Plan, Request
from .playlists import (
    FORMATS, DiscEntry, PlaylistPlan, PlaylistResult, _inspect_disc, _validate_entry_name,
    create_playlist, playlist_name, sort_key,
)
from .replacement import capture_replacement


def _children(root, cancellation):
    folders, files = [], []
    with open_directory(root) as fd, os.scandir(fd) as children:
        for entry in children:
            cancellation.check()
            if reserved(entry.name):
                continue
            path = root / entry.name
            if entry.is_dir(follow_symlinks=False):
                folders.append(path)
            elif path.suffix.casefold() in FORMATS:
                files.append(path)
    return sorted(folders), sorted(files)


def _game_discs(folder, cancellation):
    folders, files = _children(folder, cancellation)
    pending = [folder for folder in folders if disc_tags(folder.name)]
    seen = set()
    while pending:
        current = pending.pop()
        with open_directory(current) as directory:
            identity = directory_identity(directory)
        if identity in seen:
            raise UnsafePath(f"Repeated disc directory: {current}")
        seen.add(identity)
        subfolders, nested = _children(current, cancellation)
        pending.extend(subfolders)
        files.extend(nested)
    return tuple(sorted(files))


def _game_labels(folder, files):
    return [disc_label(folder, path, game_folder=True) for path in files]


@dataclass(frozen=True)
class GamePlaylist:
    folder: Path
    destination: Path | None = None
    playlist: PlaylistPlan | None = None
    membership: tuple[Path, ...] = ()
    issue: str = ""
    matching: bool = False

    @property
    def replacement(self):
        return self.playlist.replacement if self.playlist and not self.matching else None


@dataclass(frozen=True, kw_only=True)
class LibraryPlaylistPlan(Plan):
    games: tuple[GamePlaylist, ...]

    def revalidate(self, cancellation, authorization=None, *, available_dependencies=frozenset()):
        cancellation.check()
        if self.replacements and (authorization is None or authorization.plan_id != self.id
                                  or authorization.replacements != self.replacements):
            raise UnsafePath("Confirm exact playlist replacements for this preview")

    @property
    def ready(self):
        return tuple(game for game in self.games if not game.issue)

    @property
    def replacements(self):
        return {game.playlist.output for game in self.ready if game.replacement}


def _destination_check(folder, destination, cancellation):
    with open_directory(folder.parent) as parent, os.scandir(parent) as entries:
        _validate_destination_name(_filesystem_type(parent), destination.name)
        for entry in entries:
            cancellation.check()
            if entry.name != folder.name and normalized(entry.name) == normalized(destination.name):
                raise UnsafePath(f"Game folder destination already exists: {destination}")


def _prepare_game(folder, files, cancellation):
    game = GamePlaylist(folder, membership=files)
    try:
        labels = _game_labels(folder, files)
        issue = set_issue(labels)
        if issue:
            raise UnsafePath(issue)
        if len(labels) < 2 or len({label.key for label in labels}) != 1 or any(label.number is None for label in labels):
            raise UnsafePath("Choose a complete, explicitly numbered set from one game edition")
        name = playlist_name(folder, labels[0].title)
        destination = folder.with_name(name)
        game = replace(game, destination=destination)
        _destination_check(folder, destination, cancellation)
        output = folder / name
        _case_check(output, folder, cancellation, {})
        with open_directory(folder) as fd:
            identity = directory_identity(fd)
            _validate_destination_name(_filesystem_type(fd), name)
        entries, identities = [], set()
        for path, label in zip(files, labels):
            cancellation.check()
            relative = path.relative_to(folder).as_posix()
            _validate_entry_name(relative)
            stamp = snapshot(path)
            if stamp is None or stamp.identity in identities:
                raise UnsafePath(f"Missing or aliased disc: {relative}")
            identities.add(stamp.identity)
            inputs = _inspect_disc(folder, path, stamp, cancellation)
            if any(track == output for track, _ in inputs):
                raise UnsafePath("Playlist name is used by a disc descriptor")
            entries.append(DiscEntry(relative, label.key, label.number, inputs))
        entries = tuple(sorted(entries, key=sort_key))
        location = inspect_output(output)
        if location.identity != identity or location.anchor != folder:
            raise UnsafePath("Game folder changed during preview")
        playlist = PlaylistPlan(root=folder, entries=(), output=output, location=location, replacement=None,
                                discs=entries, selected=entries)
        game = replace(game, playlist=playlist)
        if location.existing is not None:
            if location.existing.links != 1:
                raise UnsafePath("Existing playlist has hard links")
            payload = playlist.content.encode("utf-8")
            with regular_reader(output, location.existing) as (stream, _):
                matching = stream.read(len(payload) + 1) == payload
            if matching and destination == folder:
                return replace(game, issue="Already organized", matching=True)
            if matching:
                return replace(game, matching=True)
            playlist = replace(playlist, replacement=capture_replacement(output, location.existing, cancellation))
        return replace(game, playlist=playlist)
    except (OSError, UnsafePath) as error:
        return replace(game, issue=str(error))


def _external_references(root, cancellation):
    return tuple((descriptor, track) for descriptor, _, tracks in scan_ownership(root, cancellation).descriptors
                 for track, _ in tracks)


def _external_reference(folder, references):
    return next((descriptor for descriptor, track in references
                 if track.is_relative_to(folder) and not descriptor.is_relative_to(folder)), None)


def prepare_library_playlists(root, cancellation):
    root = absolute(root)
    if root == root.parent or any(reserved(part) for part in root.parts):
        raise UnsafePath("Choose a game folder or a system folder outside private application storage")
    folders, _ = _children(root, cancellation)
    direct_issue = ""
    try:
        direct = _game_discs(root, cancellation)
    except (OSError, UnsafePath) as error:
        direct, direct_issue = (), str(error)
    child_games = []
    unreadable = []
    for folder in folders:
        if disc_tags(folder.name):
            continue
        try:
            files = _game_discs(folder, cancellation)
        except (OSError, UnsafePath) as error:
            unreadable.append(GamePlaylist(folder, issue=str(error)))
        else:
            if files:
                child_games.append((folder, files))
    if child_games or unreadable:
        games = [_prepare_game(folder, files, cancellation) for folder, files in child_games]
        if direct_issue:
            games.insert(0, GamePlaylist(root, issue=direct_issue))
        elif any(label.number is not None for label in _game_labels(root, direct)):
            games.insert(0, GamePlaylist(root, issue="Numbered discs at the system root require their own game folder"))
    else:
        games = [GamePlaylist(root, issue=direct_issue) if direct_issue else _prepare_game(root, direct, cancellation)]
    if child_games:
        references = _external_references(root, cancellation)
        games = [replace(game, issue=f"External descriptor refers to a track in this folder: {external}")
                 if not game.issue and game.destination != game.folder
                 and (external := _external_reference(game.folder, references)) else game for game in games]
    games.extend(unreadable)
    targets = Counter(normalized(str(game.destination)) for game in games if game.destination)
    games = tuple(replace(game, issue="Conflicting planned game folder names")
                  if not game.issue and targets[normalized(str(game.destination))] > 1 else game for game in games)
    replacements = tuple(Entry(Request(Action.GENERATE, destination=game.playlist.output),
                               destination=game.playlist.location.existing)
                         for game in games if not game.issue and game.replacement)
    return LibraryPlaylistPlan(root=root, entries=replacements, games=games)


def _recheck_game(game, cancellation):
    if _game_discs(game.folder, cancellation) != game.membership:
        raise UnsafePath("Game disc membership changed after preview")
    _destination_check(game.folder, game.destination, cancellation)
    game.playlist._check_sources(cancellation)


def _organize_game(game, cancellation):
    playlist = game.playlist
    _recheck_game(game, cancellation)
    if game.matching:
        if snapshot(playlist.output) != playlist.location.existing:
            raise UnsafePath("Existing playlist changed after preview")
        result = PlaylistResult(completed=(str(playlist.output),), committed=True)
    else:
        result = create_playlist(playlist, cancellation, authorization=playlist.approve_replacement())
    if game.folder == game.destination or result.errors:
        return result

    # Publication may already have committed. A failed or cancelled rename leaves the
    # verified playlist beside its discs, so the next preview can resume safely.
    rename_error = None
    try:
        _recheck_game(game, cancellation)
        with open_directory(game.folder.parent) as parent:
            metadata = os.stat(game.folder.name, dir_fd=parent, follow_symlinks=False)
            if (metadata.st_dev, metadata.st_ino) != playlist.location.identity:
                raise UnsafePath("Game folder changed before rename")
            payload = playlist.content.encode("utf-8")
            with regular_reader(playlist.output) as (stream, _):
                if stream.read(len(payload) + 1) != payload:
                    raise UnsafePath("Published playlist changed before folder rename")
            os.fsync(parent)
            cancellation.check()
            rename_noreplace(parent, game.folder.name, parent, game.destination.name)
            try:
                moved = os.stat(game.destination.name, dir_fd=parent, follow_symlinks=False)
                if (moved.st_dev, moved.st_ino) != playlist.location.identity:
                    raise UnsafePath("Folder identity changed during rename")
                os.fsync(parent)
            except (OSError, UnsafePath) as error:
                rename_error = error
    except Cancelled as error:
        return replace(result, state=State.CANCELLED, warnings=(f"Folder kept at {game.folder}: {error}",))
    except (OSError, UnsafePath) as error:
        return replace(result, state=State.FAILED, errors=(f"Playlist kept at {playlist.output}: {error}",))
    completed = (str(game.destination / playlist.output.name),)
    recoveries = tuple(str(game.destination / absolute(path).relative_to(game.folder)) for path in result.recoveries)
    if rename_error:
        return replace(result, completed=completed, recoveries=recoveries, state=State.FAILED,
                       errors=(f"Folder rename committed at {game.destination}: {rename_error}",))
    return replace(result, completed=completed, recoveries=recoveries)


def execute_library_playlists(plan, cancellation, report, *, authorization=None):
    plan.revalidate(cancellation, authorization)
    completed, errors, warnings, recoveries = [], [], [], []
    skipped = tuple(f"{game.folder}: {game.issue}" for game in plan.games if game.issue)
    cancelled = False
    organized = 0
    batch = any(game.folder != plan.root for game in plan.ready)
    references = _external_references(plan.root, cancellation) if batch else ()
    for game in plan.ready:
        try:
            cancellation.check()
            report(Progress(f"Organizing {game.folder.name}", items=organized, total_items=len(plan.ready),
                            estimate_remaining=False, immediate=True))
            if game.destination != game.folder:
                external = _external_reference(game.folder, references)
                if external:
                    raise UnsafePath(f"External descriptor refers to a track in this folder: {external}")
            result = _organize_game(game, cancellation)
            completed.extend(result.completed)
            recoveries.extend(result.recoveries)
            errors.extend(result.errors)
            warnings.extend(result.warnings)
            if result.state is State.CANCELLED:
                cancelled = True
                break
            if not result.errors:
                organized += 1
        except Cancelled as error:
            warnings.append(str(error))
            cancelled = True
            break
        except (OSError, UnsafePath) as error:
            errors.append(f"{game.folder}: {error}")
    report(Progress("Game folders processed", items=organized, total_items=len(plan.ready),
                    estimate_remaining=False, immediate=True))
    state = State.CANCELLED if cancelled else State.FAILED if errors else State.WARNINGS if skipped else State.COMPLETED
    return PlaylistResult(completed=tuple(completed), skipped=skipped, errors=tuple(errors), warnings=tuple(warnings),
                          summary=f"{organized} game folders organized · {len(skipped)} skipped",
                          state=state, committed=bool(completed), recoveries=tuple(recoveries))
