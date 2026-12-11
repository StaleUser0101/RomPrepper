"""Exercise verified deletion, replacement and organized game workflows on a scratch volume."""

import zipfile
from pathlib import Path

from chd_fixtures import make_fixtures
from native_filesystems import require
from test_native_iso import _raw_data
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.chd import ChdOptions, execute_chd, prepare_chd
from romprepper.processing.extract_files import ExtractOptions, execute_extract, prepare_extract
from romprepper.processing.game_lists import ListOptions, create_list, prepare_list
from romprepper.processing.game_transfer import TransferOptions, execute_transfer, prepare_transfer
from romprepper.processing.iso import IsoOptions, execute_iso, prepare_iso
from romprepper.processing.library_playlists import execute_library_playlists, prepare_library_playlists
from romprepper.processing.operations import State
from romprepper.systems import ArchiveMethod, GameSystem


def check_verified_operations(root):
    token = Cancellation()

    def report(_):
        pass

    archives = root / "archives"
    archives.mkdir()
    content = b"verified archive contents"
    archive = archives / "game.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as stream:
        stream.writestr("game.rom", content)
    extraction = root / "extracted"
    target = extraction / "games" / "game.rom"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous")
    system = GameSystem("12345678-1234-4234-8234-123456789abc", "Games", "games",
                        (".rom",), ArchiveMethod.EXTRACT)
    plan = prepare_extract(ExtractOptions(archives, extraction, system, replace_existing=True,
                                          delete_sources=True), token)
    chosen = plan.initial_selection
    receipt = execute_extract(plan, chosen, token, report, authorization=plan.authorize(replacements={target}),
                              source_approval=plan.source_approval(chosen))
    require(not receipt.errors and not receipt.recoveries and not archive.exists(), f"Archive operation: {receipt}")
    require(target.read_bytes() == content, "Extracted content differs")

    fixtures = make_fixtures(root / "disc fixtures")
    cue = fixtures["single"]
    image = cue.parent
    binary = next(image.glob("*.bin"))
    payload = binary.read_bytes()
    binary.write_bytes(_raw_data(payload, 0, 1))
    cue.write_text(cue.read_text().replace("MODE1/2048", "MODE1/2352"))
    iso_target = root / "iso"
    iso_target.mkdir()
    plan = prepare_iso(IsoOptions(image, individual=cue, destination=iso_target,
                                  delete_sources=True), token)
    chosen = plan.initial_selection
    require(len(chosen) == 1, f"ISO preview: {plan.candidates}")
    result = execute_iso(plan, chosen, token, report, deletion=plan.deletion_approval(chosen))
    require(not result.errors and len(result.deleted_sources) == 2, f"ISO conversion: {result}")
    require(next(iso_target.glob("*.iso")).read_bytes() == payload, "ISO readback differs")

    chd_root = root / "chd source"
    chd_root.mkdir()
    nested = chd_root / "nested"
    nested.mkdir()
    image = nested / "Native.cue"
    image.write_text('FILE "track.bin" BINARY\nTRACK 01 MODE1/2048\nINDEX 01 00:00:00\n')
    (nested / "track.bin").write_bytes(payload)
    output = root / "chd output"
    output.mkdir()
    plan = prepare_chd(ChdOptions(chd_root, destination=output, delete_sources=True), token)
    chosen = plan.initial_selection
    require(len(chosen) == 1, f"CHD preview: {plan.candidates}")
    result = execute_chd(plan, chosen, token, report, deletion=plan.deletion_approval(chosen))
    require(not result.errors and len(result.deleted_sources) == 2, f"CHD conversion: {result}")
    require(not nested.exists() and chd_root.is_dir(), "Empty-directory cleanup crossed its boundary")
    generated = Path(result.completed[0])

    library = root / "library"
    game = library / "Native Game"
    game.mkdir(parents=True)
    chd = generated.read_bytes()
    for number in (1, 2):
        (game / f"Native Game (Disc {number}).chd").write_bytes(chd)
    (game / "empty").mkdir()
    plan = prepare_library_playlists(game, token)
    require(len(plan.ready) == 1, f"M3U preview: {plan.games}")
    result = execute_library_playlists(plan, token, report)
    require(result.state is State.COMPLETED and not game.exists(), f"M3U folder rename: {result}")
    lists = root / "lists"
    plan = prepare_list(ListOptions(library, lists, include_extensions=False), token)
    require(plan.rows == ("Native Game.m3u",), f"Game list: {plan.rows}")
    csv_path = create_list(plan, token)
    transfer = root / "transferred"
    plan = prepare_transfer(TransferOptions(csv_path, library, transfer, recursive=False, verify=False), token)
    result = execute_transfer(plan, plan.initial_selection, token, report)
    copied = transfer / "Native Game.m3u"
    require(result.completed == (str(copied),) and "1 verified" in result.summary, f"Game transfer: {result}")
    original = library / copied.name
    require((copied / "empty").is_dir(), "Transfer omitted an empty directory")
    for member in original.iterdir():
        if member.is_file():
            require((copied / member.name).read_bytes() == member.read_bytes(), f"Transfer differs at {member.name}")
    print("passed: replacement, verified archive/ISO/CHD deletion, empty-folder cleanup, M3U rename and transfer")
