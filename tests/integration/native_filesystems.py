"""Run opt-in processing checks on an empty disposable Linux destination."""

import argparse
import csv
import hashlib
import json
import os
import stat
import subprocess
import tempfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from romprepper.processing import files, replacement
from romprepper.processing.cancellation import Cancellation, Cancelled
from romprepper.processing.extract_files import ExtractOptions, execute_extract, prepare_extract
from romprepper.processing.game_lists import ListOptions, create_list, prepare_list
from romprepper.processing.game_transfer import TransferOptions, execute_transfer, export_missing, prepare_transfer
from romprepper.processing.operations import Result, State, export_result
from romprepper.systems import ArchiveMethod, GameSystem, export_systems, read_import


class CheckFailed(RuntimeError):
    pass


def require(condition, detail):
    if not condition:
        raise CheckFailed(detail)


@contextmanager
def rejected(exceptions):
    try:
        yield
    except exceptions as error:
        print(f"refused: {error}")
    else:
        raise CheckFailed("Expected the operation to refuse")


@contextmanager
def timed(name):
    start = time.monotonic()
    yield
    print(f"passed {name}: {(time.monotonic() - start) * 1000:.3f} ms", flush=True)


def destination_mount(path, filesystem):
    require(os.geteuid() != 0, "Run this harness as the ordinary development user")
    require(path.is_absolute() and path == path.resolve(strict=True), "Use a canonical absolute path")
    require(path != Path(path.anchor) and path.is_dir(), "Use a dedicated directory")
    info = path.stat()
    require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, "Use an owned, non-shared directory")
    require(not any(path.iterdir()), "The destination must be empty")
    output = subprocess.check_output(
        ["findmnt", "--json", "--target", str(path), "--output", "TARGET,SOURCE,FSTYPE,OPTIONS"], text=True,
    )
    mount, = json.loads(output)["filesystems"]
    require(mount["fstype"] == filesystem, f"Unexpected filesystem: {mount['fstype']}")
    options = set(mount["options"].split(","))
    require("rw" in options, "Use a writable destination")
    if filesystem == "btrfs":
        require(path != Path(mount["target"]) and not info.st_mode & 0o077,
                "Use a private empty subdirectory of the Btrfs mount")
    else:
        require(path == Path(mount["target"]), "Provide the dedicated image mountpoint itself")
        device = Path(mount["source"])
        require(device.parent == Path("/dev") and device.name.startswith("loop")
                and device.name[4:].isdigit() and stat.S_ISBLK(device.stat().st_mode),
                "The destination must be a dedicated loop mount")
        require({"nodev", "nosuid", "noexec"} <= options, "Require nodev,nosuid,noexec for image mounts")
    print(f"mount: {json.dumps(mount)}", flush=True)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def csv_rows(path):
    require(path.read_bytes().startswith(b"\xef\xbb\xbf"), "Missing CSV byte-order mark")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.reader(stream, strict=True))


def check_primitives(root, filesystem):
    link = os.link
    rename = files.rename_noreplace
    methods = []

    def observe_link(*args, **kwargs):
        try:
            result = link(*args, **kwargs)
        except OSError as error:
            print(f"hard link refused with errno {error.errno}: {error.strerror}")
            raise
        methods.append("hard link")
        return result

    def observe_rename(*args):
        rename(*args)
        methods.append("exclusive rename")

    with files.open_directory(root) as fd:
        identity = files.directory_identity(fd)
        print(f"available bytes: {files.free_bytes(fd)}")
        probe = root / "sync probe"
        with probe.open("xb") as stream:
            stream.write(b"probe")
            stream.flush()
            with timed("file synchronization"):
                os.fsync(stream.fileno())
        with timed("directory synchronization"):
            os.fsync(fd)
        with timed("exclusive rename primitive"):
            rename(fd, probe.name, fd, "renamed probe")
        require((root / "renamed probe").read_bytes() == b"probe", "Renamed content differs")

    fat = filesystem in {"vfat", "exfat"}

    def publish(name, token=None, old=None, size=None):
        return files.publish_output(root / name, old, identity, token or Cancellation(),
                                    lambda stream: stream.write(b"verified fixture"),
                                    replacement=old is not None, expected_size=size)

    with patch.object(os, "link", side_effect=observe_link), patch.object(files, "rename_noreplace",
                                                                          side_effect=observe_rename):
        with timed("small-file publication"):
            publish("Fresh [Game] (α).v2.rom")
        require(methods == ["exclusive rename" if fat else "hard link"], f"Unexpected publication: {methods}")
        print(f"publication mechanism: {methods[0]}")
    fresh = root / "Fresh [Game] (α).v2.rom"
    require(fresh.read_bytes() == b"verified fixture", "Published content differs")
    with rejected(files.UnsafePath):
        publish(fresh.name)
    alias = root / fresh.name.replace("Fresh", "FRESH")
    require(alias.exists() == fat, "Unexpected case lookup behavior")
    if fat:
        with rejected(files.UnsafePath):
            publish(alias.name)
        for name in ("bad?.rom", "CON.txt", "bad. ", "ends."):
            with rejected(files.UnsafePath):
                publish(name)
    require(fresh.read_bytes() == b"verified fixture", "Existing bytes changed")

    def race(*args):
        (root / "RACE.rom").write_bytes(b"late occupant")
        rename(*args)

    def race_link(*args, **kwargs):
        (root / "race.rom").write_bytes(b"late occupant")
        return link(*args, **kwargs)

    action = (patch.object(files, "rename_noreplace", side_effect=race) if fat else
              patch.object(os, "link", side_effect=race_link))
    with action, rejected(FileExistsError):
        publish("race.rom")
    require((root / "race.rom").read_bytes() == b"late occupant", "Late occupant changed")

    token = Cancellation()
    token.cancel()
    with rejected(Cancelled):
        publish("cancelled", token)
    require(not (root / "cancelled").exists(), "Cancelled operation published output")
    token = Cancellation()
    original = files._publish_new

    def cancel_after_commit(*args):
        original(*args)
        token.cancel()

    with patch.object(files, "_publish_new", side_effect=cancel_after_commit):
        publish("committed", token)
    require((root / "committed").read_bytes() == b"verified fixture", "Committed bytes were lost")

    if filesystem == "vfat":
        with rejected(files.UnsafePath):
            publish("oversized", size=1 << 32)
        require(not (root / "oversized").exists(), "Oversized output was published")

    old = root / "replacement"
    old.write_bytes(b"old")
    expected = files.snapshot(old)
    if fat:
        with rejected(files.UnsafePath):
            publish(old.name, old=expected)
        require(old.read_bytes() == b"old", "Replacement refusal changed original")
        require(not list(root.glob(".romprepper-recovery-*")), "Refused operation created a recovery journal")
        publish("replacement alternative")
        print("protected replacement: unsupported by policy; unused name works")
    else:
        with timed("protected replacement"):
            previous = publish(old.name, old=expected)
        require(old.read_bytes() == b"verified fixture" and previous.read_bytes() == b"old",
                "Replacement or preservation content differs")
        require(previous.stat().st_ino == expected.inode, "Previous file identity changed")
        metadata = json.loads((previous.parent / "recovery.json").read_bytes())
        require(metadata["previous_sha256"] == digest(previous), "Recovery checksum mismatch")
        require((previous.parent / "completed.json").is_file(), "Missing completion record")
        with rejected((FileExistsError, files.UnsafePath)):
            replacement.restore_previous(previous.parent, old, Cancellation())
        restored = root / "restored"
        replacement.restore_previous(previous.parent, restored, Cancellation())
        require(restored.read_bytes() == b"old", "Restored content differs")

        target = root / "replacement race"
        target.write_bytes(b"before race")

        def recreate(source, destination, **kwargs):
            if source == "staged" and destination == target.name:
                target.write_bytes(b"foreign")
            return link(source, destination, **kwargs)

        with patch.object(os, "link", side_effect=recreate), rejected(files.UnsafePath):
            publish(target.name, old=files.snapshot(target))
        require(target.read_bytes() == b"foreign", "Replacement overwrote a late occupant")
        require(any(path.read_bytes() == b"before race" for path in
                    root.glob(".romprepper-recovery-*/previous")), "Replacement race lost the original")

        target = root / "replacement cancellation"
        target.write_bytes(b"before cancellation")
        token = Cancellation()

        def cancel_after_displacement(*args):
            rename(*args)
            token.cancel()

        with patch.object(replacement, "_rename_noreplace", side_effect=cancel_after_displacement), rejected(Cancelled):
            publish(target.name, token, old=files.snapshot(target))
        require(not target.exists(), "Cancelled replacement unexpectedly committed")
        require(any(path.read_bytes() == b"before cancellation" for path in
                    root.glob(".romprepper-recovery-*/previous")), "Cancellation lost the previous file")

        root.chmod(0o500)
        try:
            with rejected(PermissionError):
                publish("permission denied")
        finally:
            root.chmod(0o700)

    require(not list(root.rglob(".romprepper-*.tmp")), "Temporary publication file remains")


def check_workflows(root, source, sevenzip, filesystem):
    token = Cancellation()
    game = source / "Game (α) [Set].v2.rom"
    game.write_bytes(b"RomPrepper streaming fixture!" * 300000)
    subdir = source / "Folder"
    subdir.mkdir()
    nested = subdir / "Nested.rom"
    nested.write_bytes(b"nested")
    expected = {game: digest(game), nested: digest(nested)}
    csv_path = root / "game list.csv"
    plan = prepare_list(ListOptions(source, root, csv_path.name, recursive=True), token)
    require(not csv_path.exists(), "List preview wrote output")
    with timed("Game List Creator"):
        create_list(plan, token)
    require(csv_rows(csv_path) == [[game.name], [nested.name]], "CSV rows differ")
    original_csv = digest(csv_path)
    occupied = prepare_list(ListOptions(source, root, csv_path.name, recursive=True), token)
    with rejected(files.UnsafePath):
        create_list(occupied, token)
    require(digest(csv_path) == original_csv, "Occupied CSV changed")

    for preserve in (False, True):
        destination = root / ("tree" if preserve else "flat")
        options = TransferOptions(csv_path, source, destination, preserve=preserve)
        transfer = prepare_transfer(options, token)
        require(not destination.exists(), "Transfer preview created the destination")
        with timed(f"verified transfer (preserve={preserve})"):
            result = execute_transfer(transfer, transfer.initial_selection, token, lambda _: None)
        require(result.state == State.COMPLETED, f"Transfer result: {result}")
        for path, sha in expected.items():
            relative = path.relative_to(source) if preserve else path.name
            require(digest(destination / relative) == sha, "Transferred file hash differs")
        protected = prepare_transfer(options, token)
        require(not protected.initial_selection, "Occupied destination was selected")

    case_source = source / "Case colliders"
    case_source.mkdir()
    (case_source / "variant.rom").write_bytes(b"lowercase")
    (case_source / "Variant.ROM").write_bytes(b"mixed case")
    case_list = root / "variants.csv"
    case_list.write_text("variant.rom\n", encoding="utf-8")
    collision = prepare_transfer(TransferOptions(case_list, case_source, root / "collisions"), token)
    require(len(collision.candidates) == 2 and all(row.conflict for row in collision.candidates),
            "Planned case collision was not identified")
    with rejected(files.UnsafePath):
        execute_transfer(collision, {0, 1}, token, lambda _: None)
    require(not (root / "collisions").exists(), "Conflicting transfer created the destination")

    if filesystem != "btrfs":
        with files.open_directory(root) as directory:
            available = files.free_bytes(directory)
        require(available < 256 * 1024 * 1024, "Storage test requires a modest disposable image")
        sparse = source / "capacity.rom"
        with sparse.open("xb") as stream:
            stream.truncate(available + 1024 * 1024)
        capacity_list = root / "capacity.csv"
        capacity_list.write_text("capacity.rom\n", encoding="utf-8")
        capacity_target = root / "capacity"
        capacity = prepare_transfer(TransferOptions(capacity_list, source, capacity_target), token)
        require(capacity.shortage({0}), "Insufficient capacity was not reported")
        with rejected(files.UnsafePath):
            execute_transfer(capacity, {0}, token, lambda _: None)
        require(not capacity_target.exists(), "Insufficient-space transfer created output")

    if filesystem in {"vfat", "exfat"}:
        case_target = root / "case target"
        options = TransferOptions(csv_path, source, case_target)
        planned = prepare_transfer(options, token)
        case_target.mkdir()
        late = case_target / game.name.replace("Game", "GAME")
        late.write_bytes(b"late")
        with rejected(files.UnsafePath):
            execute_transfer(planned, planned.initial_selection, token, lambda _: None)
        require(late.read_bytes() == b"late", "Case-variant destination changed")

    with csv_path.open("a", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerow(["Missing.rom"])
    transfer = prepare_transfer(TransferOptions(csv_path, source, root / "export preview"), token)
    missing = root / "missing.csv"
    require(export_missing(transfer, missing, token, confirm_replace=lambda _: False,
                           on_recovery=lambda _: None), "Missing-games export failed")
    require(csv_rows(missing) == [["Missing.rom"]], "Missing export differs")
    require(not export_missing(transfer, missing, token, confirm_replace=lambda _: False,
                               on_recovery=lambda _: None), "Occupied missing export was replaced")
    report = root / "report.json"
    require(export_result(result, report, token), "Operation report export failed")
    require(json.loads(report.read_bytes())["summary"] == result.summary, "Exported report differs")
    require(not export_result(Result(summary="different"), report, token), "Occupied report was replaced")

    extraction = root / "extraction"
    system = GameSystem("12345678-1234-4234-8234-123456789abc", "Games", "games",
                        (".rom",), ArchiveMethod.EXTRACT)
    definitions = root / "systems.json"
    require(export_systems((system,), definitions, confirm_replace=lambda _: False), "System export failed")
    require(read_import(definitions).require_valid() == (system,), "System export differs")
    require(not export_systems((), definitions, confirm_replace=lambda _: False), "Occupied system export replaced")
    print("passed missing list, operation report and system definition exports")

    archive_source = source / "Archives"
    archive_source.mkdir()
    zip_path = archive_source / "games.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("ZIP game.rom", b"zip content")
        archive.writestr("exclude.txt", b"excluded")
    seven = archive_source / "games.7z"
    subprocess.run(["bsdtar", "--format", "7zip", "-cf", str(seven), "-C", str(source), game.name], check=True)
    loose = archive_source / "loose.rom"
    loose.write_bytes(b"loose")
    expected.update({entry: digest(entry) for entry in (zip_path, seven, loose)})
    target = extraction / system.destination
    target.mkdir(parents=True)
    existing = target / "existing.txt"
    existing.write_bytes(b"previous")
    options = ExtractOptions(archive_source, extraction, system, sevenzip_path=sevenzip)
    extract = prepare_extract(options, token)
    require(set(target.iterdir()) == {existing}, "Extract preview wrote output")
    with timed("ZIP and 7z extraction with loose copy"):
        result = execute_extract(extract, extract.initial_selection, token, lambda _: None)
    require(result.state in (State.COMPLETED, State.WARNINGS) and not result.errors, f"Extract result: {result}")
    require((target / "ZIP game.rom").read_bytes() == b"zip content", "ZIP output differs")
    require(digest(target / game.name) == expected[game], "7z output differs")
    require(digest(target / loose.name) == expected[loose], "Loose output differs")
    require(not (target / "exclude.txt").exists() and existing.read_bytes() == b"previous", "TXT handling differs")
    require(not prepare_extract(options, token).initial_selection, "Occupied extraction output was selected")
    arcade = GameSystem(system.id, "Arcade", "arcade", (".zip", ".7z"), ArchiveMethod.KEEP)
    intact = prepare_extract(ExtractOptions(archive_source, extraction, arcade), token)
    with timed("intact archive copying"):
        result = execute_extract(intact, intact.initial_selection, token, lambda _: None)
    require(result.state == State.COMPLETED, f"Intact archive result: {result}")
    for path in (zip_path, seven):
        require(digest(extraction / "arcade" / path.name) == expected[path], "Intact archive hash differs")
    require(all(digest(path) == sha for path, sha in expected.items()), "Source content changed")
    require(not list(root.rglob(".romprepper-*.tmp")), "Temporary output remains")
    print("passed: source preservation and occupied output protection")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-destination", required=True, type=Path)
    parser.add_argument("--filesystem", required=True, choices=("btrfs", "vfat", "exfat", "ext4"))
    parser.add_argument("--sevenzip", default="", help="Optional path to an existing trusted 7-Zip executable")
    args = parser.parse_args()
    destination_mount(args.disposable_destination, args.filesystem)
    with tempfile.TemporaryDirectory(prefix="romprepper-source-") as source:
        base = Path(source)
        for name in ("CONFIG", "DATA", "STATE", "CACHE"):
            os.environ[f"XDG_{name}_HOME"] = str(base / name.lower())
        fixtures = base / "fixtures"
        fixtures.mkdir()
        with tempfile.TemporaryDirectory(prefix="romprepper-native-", dir=args.disposable_destination) as output:
            root = Path(output)
            check_primitives(root, args.filesystem)
            check_workflows(root, fixtures, args.sevenzip, args.filesystem)
    require(not any(args.disposable_destination.iterdir()), "Disposable destination is no longer empty")
    print("passed: fixture cleanup")


if __name__ == "__main__":
    main()
