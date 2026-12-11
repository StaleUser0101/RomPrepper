# RomPrepper

![RomPrepper cartridge logo and tagline](assets/hero-banner.png)

**Prepare. Convert. Organize.**

The release provides an Arch package and a generic Linux archive for x86-64, with a quick installer and SHA-256 checksums. See the [build and installation guide](BUILD.md).

RomPrepper 2.2.0 is a Linux desktop utility for preparing local ROM collections and multidisc games. It includes Extract Files, Game Transfer, Game List Creator, Convert to CHD, Convert to ISO, and M3U Creator.

## Platform compatibility

The [2.1.0 final packages](https://github.com/StaleUser0101/RomPrepper/releases/tag/v2.1.0) passed user acceptance on Omarchy Edge and CachyOS. Omarchy Stable is pending dependency availability. Debian-family installation remains deferred. The 2.2.0 candidate was tested locally on an Omarchy 4.6 x86-64 build with Qt/PySide6 6.12.1. This is local feasibility evidence. Final-package acceptance and Omarchy Stable compatibility are pending.

## Install

Prefer downloading and inspecting `install.sh` from the latest stable release. Once the revised installer is published, this command selects the latest stable version for a fresh installation or upgrade.

```bash
curl -q --proto '=https' --proto-redir '=https' -fsSL https://github.com/StaleUser0101/RomPrepper/releases/latest/download/install.sh | bash
```

For local candidates, download-and-inspect, and manual installation, see the [installation guide](BUILD.md#install-or-inspect).

## Run from the project directory

Requires Python 3.11 or newer and PySide6 6.8 or newer within Qt 6. The foundation launches without 7-Zip, chdman, or bchunk.

```bash
PYTHONPATH=src python -m romprepper
PYTHONPATH=src python -m romprepper --version
PYTHONPATH=src python -m unittest discover -s tests -v
```

The Settings navigation regression checks row geometry across selection, hover, keyboard focus, window widths, themes, and font sizes.

See the [build and installation guide](BUILD.md) for local candidate artifacts and target requirements.

## Convert to CHD

1. In **Settings → Dependencies**, recheck chdman or select an existing trusted executable and save. On Arch and Omarchy, [Arch’s mame-tools package](https://archlinux.org/packages/extra/x86_64/mame-tools/) supplies chdman. A missing tool leaves discovery and the other workspaces available.
2. Open **Convert to CHD** and select a source folder or an individual image. The individual image takes precedence. The selected source system folder bounds image and track references and is the default output root. Choose **Custom folder** to use a different root. Single-disc CHDs go directly into the output root. Multi-disc CHDs go into named game folders with numbered filenames.
3. Use **Automatic** for validated CUE and GDI CD layouts. A structurally valid ISO9660 image still requires explicit **CD** or **DVD** because its volume descriptors do not identify the physical medium. Preview, review the paths and storage reserve, then select ready rows and choose **Convert Files**.
4. Review the result popup. Destination replacement is off by default and requires exact confirmation. Originals stay in place by default. Enable **Permanently delete source files after successful processing** before previewing if you want to request permanent deletion.

Preview shows classification, planned paths and conflicts. Explicit numeric Disc, Disk or CD identifiers in filenames or folders define the set. The game title retains its region, revision and edition. Referenced tracks do not count as discs. Duplicate numbers, gaps, contradictory markers and otherwise unresolved sets are flagged.

The implementation accepts UTF-8 CUE with BINARY inputs and MODE1/2048, MODE1/2352, MODE2/2352 or AUDIO tracks, including supported indexes and gaps. It accepts ordered GDI layouts with zero file offsets and supported audio and data sectors. Unsafe, aliased, missing, or unsupported references are refused. Track relationships are based on descriptor references and file identities within the scanned scope. References outside that scope may exist.

A private directory on the destination filesystem holds copied source snapshots, canonical descriptors, the staged CHD, and applicable DVD readback. Free-space checks reserve room for staged inputs, temporary outputs, and publication. Preview creates none of these. Basic CHD header, media and available track metadata checks are mandatory. Default verification and protected replacement also require both chdman SHA-1 confirmations. If supported, DVD readback compares logical content by SHA-256. Internal integrity and CD track metadata do not establish CD content equivalence. Results distinguish converted size from reclaimed storage. The conversion bar shows the current file’s reported compression progress. Preparation, verification, readback and publication use a moving indicator without a percentage.

Real chdman 0.289 converted the generated single-track data, two-track audio, mixed data/audio, separate track-file, and three-track GDI fixtures. It also converted a generated ISO9660 image when explicitly selected as CD and as DVD. Independent readback matched the tested track data and layout, or the logical DVD image. When permanent deletion is requested for an eligible disc, production CD and GDI verification uses split readback and verifies normalized track boundaries, mode, sector size, indexes, gaps and sector SHA-256. GDI also checks each track’s LBA. DVD verifies the readback length and logical SHA-256. During ordinary CD and GDI processing the application reports internal integrity and available layout checks. The established M4 filesystem results apply to shared publication and recovery primitives. CHD also requires a private staging directory and adequate space for complete source snapshots. In particular, mount options on FAT32 or exFAT must provide private directory permissions. Conservative bounds may refuse a FAT32 conversion whose compressed output could fit. Keep the volatile and recovery storage limits in mind when choosing a destination.

Dreamcast CUE/BIN sets with both density markers retain their GD-ROM layout in the output CHD. For acceptance, convert a fresh copy with source deletion disabled and boot the resulting CHD in Flycast.

### Permanently delete verified CHD sources

With **Verify converted images** enabled, check the deletion option and preview. Ownership is checked recursively under the selected source folder. When using a single image without a source folder, its parent is the boundary. This scan is independent of **Scan subfolders**. The preview lists proposed files and refusals. A known shared track or ISO, a hard link, an unresolved descriptor or directory, or an unsupported filesystem preserves the disc’s complete source set.

The checked option authorizes eligible originals for the current preview and selection when you click **Convert Files**. Preview details show the boundary and proposed files. References outside the scanned directory cannot be reliably detected. Keep other applications from editing the source collection during deletion. Known shared files are protected. The checkbox clears after processing, cancellation, failure, or a relevant input change. For multi-disc deletion, select the complete eligible set. After verified deletion completes, RomPrepper removes only associated source folders that are now empty. It keeps the source system folder and any folder containing other files.

Deletion starts only after successful conversion, readback equivalence, and verified publication. On Btrfs, RomPrepper relocates all files of an eligible disc to private, same-filesystem staging, checks them again, then unlinks its descriptor before its tracks. Each unlink is irreversible. If an operation stops mid-disc, the remaining staged bytes and their relationships are retained. The results report each deleted original and every retained location. [Manual recovery](#recover-an-interrupted-or-historical-source-journal) applies to retained files. Successfully deleted originals have no recovery copy.

Temporary free space covers input copies, CHD staging and publication, applicable readback, and deletion metadata. Source files are not removed to free space before publishing the verified output. Actual free space reclaimed may differ from logical bytes deleted. Native deletion on ext4, FAT32 and exFAT remains unavailable.

Run the opt-in native checks with `PYTHONPATH=src python -m unittest discover -s tests/integration -p test_native_chd.py -v`. Set `TMPDIR` to a disposable Btrfs directory with at least 450 MiB available to reproduce the tested filesystem setup. The test skips if chdman is missing. For GUI acceptance, a disposable copy of an authorized CUE/BIN game is sufficient. Review the boundary and exact files. Run once with deletion unchecked to verify preservation, then preview a fresh disposable copy with deletion checked and start processing. Verify the CHD before confirming the test originals are gone. The optional Btrfs deletion suite is `PYTHONPATH=src python -m unittest discover -s tests/integration -p test_native_chd_deletion.py -v`. Run `chdman info -i output.chd` and `chdman verify -i output.chd` independently after processing. For DVD with readback support, run `chdman extractdvd -i output.chd -o readback.iso` to a vacant path, then compare `sha256sum` for the original ISO and the readback. Repeat with an occupied destination, first leaving replacement off and then authorizing it. Confirm the previous bytes are recoverable and the original source set is unchanged. Compare cancellation and the preview in tiled and fullscreen layouts. See [destination recovery instructions](#recover-a-replaced-file).

## Convert to ISO

1. Install the distribution's bchunk package if needed. On Arch or Omarchy use `sudo pacman -S bchunk`. Recheck **Settings → Dependencies**. The ISO workspace checks the version and BIN/CUE and WAV usage even when selecting a custom executable. [Arch package](https://archlinux.org/packages/extra/x86_64/bchunk/)
2. Choose a source folder or individual CUE, and an alongside-source or custom destination. An individual image takes precedence. If a source folder is specified, it bounds the image and its track paths. Use **Preview Files** to review track count, planned files, audio mode, working space and protection before converting.
3. Leave **Verify converted images** enabled. Choose **Convert Files** and review the results. An existing output protects the disc by default. Protected replacement requires confirmation for every affected path and keeps displaced bytes in recovery. Multi-track publication commits each file separately. A race, cancellation or failure can leave earlier verified tracks published and all originals in place.

Convert to ISO accepts compatible CUE descriptors with one or several BINARY files. One data BIN and separate audio BINs, multiple data BINs, and a combination of single-track and multi-track BINs are supported. The CUE controls file and track order. RomPrepper invokes bchunk once per referenced BIN in a separate private directory and preserves original track numbers. It always verifies the complete split-disc output set before publishing the first output.

Supported tracks use raw 2352-byte sectors with MODE1/2352, MODE2/2352 XA Form 1, or AUDIO on a disc with at least one data track. INDEX positions remain relative to their own BIN. Valid stored INDEX 00 sectors are included at the beginning of that track's output. A stored audio pregap that contains raw data sectors is refused. Explicit PREGAP and POSTGAP directives add virtual layout only. RomPrepper omits them without dropping stored sectors or synthesizing silence. Cooked sectors, MODE2 Form 2, audio-only discs, and unsupported or malformed indexes remain refused. Native Arch bchunk 1.2.2-8 verified single- and split-BIN fixtures on Btrfs. [bchunk documentation](https://github.com/hessu/bchunk)

A single data track is named `Game.iso`. Multi-track outputs use the original track number, such as `Game-01.iso` and `Game-02.wav`. With **Preserve audio as WAV** unchecked, that audio track is published as `Game-02.cdr`. WAV uses PCM stereo, 16-bit samples and 44.1 kHz. The supported CUE BINARY convention is little-endian, so RomPrepper does not request sample swapping. CDR preserves the raw sample bytes. [CUE FILE byte-order reference](https://www.gnu.org/software/ccd2cue/manual/ccd2cue.pdf#page=51)

The subprocess sees a copied BIN and a canonical CUE in a private directory on the destination filesystem. Required storage conservatively covers all referenced BINs, two allocations of the output tracks, and per-input directory overhead. Preview creates no staging files or folders. Execution checks the exact file set, sizes, sector representation and WAV headers. For split BINs, with verification enabled, or when replacing outputs, each logical data sector and PCM byte is compared with the staged inputs before publishing any track. Output size reduction is shown separately from source storage reclaimed.

The user accepted split-BIN conversion after successfully processing *a user-supplied split-BIN Dreamcast game*. The app reported two verified ISOs and one WAV and deletion of the CUE and three BIN files. These extracted outputs were untested in a Dreamcast emulator and do not establish a playable replacement for the original disc.

### Permanently delete verified ISO sources

The ISO conversion outputs omit raw sector headers, error-correction information, and CUE layout. The original disc may be impossible to reconstruct from the outputs. The ISO-specific policy permits deletion after complete logical track verification. CHD and archive verification requirements continue to apply to their respective tools.

With **Verify converted images** enabled, check **Permanently delete source files after successful processing** and preview. The checkbox authorizes the current validated selection and resets after completion, failure, cancellation, or a relevant input change. The inline warning and preview identify the accepted information loss, provisional source paths, and refusal reasons. Sources stay intact by default. Known shared files, hard-link aliases, unreadable reference scopes and unsupported source filesystems keep the CUE/BIN set intact. Recursive ownership scanning uses the selected source folder or the individual CUE's parent and cannot reliably detect references outside that boundary.

Deletion on Btrfs begins only after every selected disc has converted successfully and all expected ISO and WAV or CDR outputs are verified and published. RomPrepper revalidates the outputs and source files, then isolates and verifies the original CUE/BIN set using private, same-filesystem staging. Unlink of the isolated descriptor precedes unlink of the track. Each unlink is irreversible. Cancellation or interruption may leave some originals already deleted and others in staging. Only retained bytes can be [manually recovered](#recover-an-interrupted-or-historical-source-journal). Successful deletion leaves no retained source copy. Results report logical bytes deleted. Actual free space reclaimed depends on filesystem allocation and open references. Keep other applications from editing the source or destination during processing.

bchunk 1.2.2 reports current-track percentages. Preparation, verification, publication, and source deletion use named indeterminate stages. Source deletion remains gated on ext4, FAT32, and exFAT. Shared destination publication and protected replacement restrictions continue to apply.

Set `TMPDIR` to a disposable Btrfs directory and run `PYTHONPATH=src python -m unittest discover -s tests/integration -p test_native_iso.py -v` for the native checks. For the GUI retest, preview a disposable supported CUE with all its referenced BINs, convert with deletion unchecked, and verify the original hashes remain unchanged. Use a fresh copy and destination to repeat with deletion checked. Compare the published ISO and any WAV or CDR tracks, confirm the proposed CUE and every authorized BIN were deleted, and confirm the checkbox reset. Repeat with a second descriptor sharing the BIN to verify refusal.

## Interface and preferences

The sidebar opens Extract Files, Game Transfer, Game List Creator, Convert to CHD, Convert to ISO, M3U Creator, and Settings. Select an item with the mouse or use Tab to focus the sidebar and arrow keys to move between pages. Folder and file selectors can be used without processing their inputs.

| Settings category | Controls, defaults and scope |
| --- | --- |
| General | **Remember last-used folders** and **Remember window size** start on. **Remember last-used tool** starts off. Startup defaults to **Extract Files** and can be any of the six processing tools. A remembered tool takes precedence when enabled. Window dimensions are saved for normal windows. The compositor controls tile and fullscreen state. |
| Appearance | **System** is the default. It follows Qt's desktop color scheme and falls back to Light. **Light** and **Dark** override it. Appearance changes apply immediately and persist on save or normal exit. |
| Paths | Default source and destination are blank. A blank game-list output uses the XDG data directory's `lists` folder. Explicit tool choices take precedence during the session. When remembering is enabled, a saved per-tool folder takes precedence over its global default at startup. Absolute paths can point to directories that will be created by a supported operation. Each tool validates its paths and destination before processing. |
| Game Systems | The default collection has **27 ordered definitions**. Use the editor to search, add, edit, remove, reorder, import, export, or restore definitions. **Save settings** applies the draft to Extract Files. |
| Dependencies | Executable fields are blank for automatic detection. Optional overrides apply to 7-Zip, chdman, and bchunk. **Recheck dependencies** inspects the entered paths asynchronously. **Save settings** applies overrides to processing. ZIP is built in, and libarchive supplies 7z decoding. |
| About | RomPrepper name, original cartridge icon, tagline, version, release status, credits, MIT license, and GitHub repository link. |

**Restore defaults** resets General, Appearance, Paths, executable overrides and remembered choices after confirmation. Game Systems has its own restore action. These actions preserve user files. Legacy History startup or remembered selections fall back to Extract Files. Obsolete data stays in place. Results remain available in the completion dialog, with manual export and bounded diagnostic logging.

Use **Tab** and **Shift+Tab** to move between controls, arrow keys to move through the sidebar and Settings categories, and **Space** on checkboxes and focused buttons. In preview tables, move to the checkbox cell before pressing Space to change inclusion. **Tab** leaves read-only result or replacement text. **Escape** dismisses a result or cancels a replacement dialog. File processing starts through each tool's explicit gold action after a valid preview.

M7.3 checked native Wayland at 125% and used Qt offscreen overrides for 100%, 125%, 150% and 200%. Screen-reader compatibility and broader compositor coverage remain unverified.

M7.4 verified the 150 MiB RSS target at startup idle and after opening all workspaces. The user accepted the documented post-workload RSS exception for occasional use.

Preferences use `$XDG_CONFIG_HOME/romprepper/settings.json` (default `~/.config/romprepper/settings.json`). User data and list defaults use `$XDG_DATA_HOME/romprepper/` (default `~/.local/share/romprepper/`), and the diagnostic state path uses `$XDG_STATE_HOME/romprepper/` (default `~/.local/state/romprepper/`).

## Game systems

Open **Settings → Game Systems** to view, search, add, edit, remove or reorder definitions. Search matches names, folders, extensions and archive methods. Clear the search to reorder. At narrow widths the table shows only system names. Select a row to see its full name, folder, formats and method below the table. Hover over a shortened name for the full text.

Use **Save settings** to apply changes to the Extract Files selector. Restore Defaults in Game Systems replaces the draft with the 27 bundled definitions after confirmation. Global Restore Defaults retains game systems. Edits and removal affect definitions only.

The system collection is stored within XDG `settings.json` as an optional `game_systems` object. This object is also the native JSON import/export document. It contains `schema_version: 1` and an ordered `systems` array. Each entry contains a stable UUID `id`, a display `name`, a single relative `destination` folder, an `extensions` array, and a `method` of `extract` or `keep_intact`. An empty extensions array means any format. Extension case is preserved for display and ignored for matching. Keep archives intact means copying by default when archive handling is implemented.

A saved collection, including an empty collection, takes precedence. In a development checkout, the first launch without saved systems imports the sibling `emu_rom_processor.ini` when all definitions validate. Otherwise RomPrepper shows defaults and reports the migration issue while retaining the INI. Installed applications use the 27 bundled defaults and can explicitly import an INI from its existing location. The defaults come from the preserved 27-entry INI. Blank instructions map to Extract archives, and the `no_extract` token maps to Keep archives intact. Unknown instructions block migration or import and remain in the source file for review. Legacy game-list copying is described below.

Import previews validation and conflicts, with separate choices to add or replace. Invalid imports leave the draft unchanged. Replacements require confirmation and take effect after Save settings. Exports contain the complete draft collection even if the table is filtered. Export replacement requires confirmation. Malformed saved systems recover through the settings backup mechanism, while incompatible schema versions block writes.

## Game List Creator

Select a source, optionally choose an output folder, set options, then use **Preview Files** and **Create Game List**. **Open Lists** opens the selected output folder through the desktop. When the output field is blank, the operation resolves it to `$XDG_DATA_HOME/romprepper/lists/` (fallback `~/.local/share/romprepper/lists/`). The blank output field displays the resolved default path. The default filename uses the source folder name plus `.csv`. New output directories are created only during execution.

The CSV is UTF-8 with BOM, headerless, and contains one correctly quoted basename per row. Sorting uses Unicode case-fold order with original spelling as the tie-breaker. Filters match the final extension case-insensitively. Extension removal drops only the final suffix and preserves extensionless and leading-dot names. Duplicate counting compares exact resulting strings, so case variants stay separate and identical basenames in different folders can be duplicates. Game Transfer can load these lists directly.

A folder named `Game.m3u` with a same-named playlist and valid relative CHD, CUE or GDI entries appears once as `Game.m3u`, even with **Scan subfolders** or **Include file extensions** turned off. Scan subfolders still controls discovery through ordinary parent folders. Extension filters treat each game folder as `.m3u`. Invalid game folders are flagged and skipped, and their individual files stay out of the CSV.

Preview is read-only and does not follow symlinks. It excludes the exact planned output and reserved recovery directories. Unrelated CSV files are eligible unless filtered. The tool rechecks the source and verifies every staged row before atomic no-overwrite publication. When the destination exists, create the list and confirm protected replacement, or cancel and choose a new filename. Game List Creator report export and Settings definition export use the same confirmation and recovery policy.

### Destination filesystem support

RomPrepper synchronizes the complete staged file, checks directory synchronization, and publishes a new file with an atomic hard link or Linux `renameat2(RENAME_NOREPLACE)` if hard links are unavailable. The kernel refuses an occupied filename, including a case alias on a case-insensitive mount. Both mechanisms preserve an existing file. Cancellation before publication removes the staged output. After publication the complete output remains, and any directory synchronization failure is reported with its path. The destination must provide no-follow descriptor-relative operations and a staging file owned by the current user without group or other write access.

| Filesystem | New files | Protected destination replacement | Eligible permanent source deletion | Evidence |
| --- | --- | --- | --- | --- |
| Btrfs | Hard links | Supported | Supported | Local native mount verified directly |
| ext4 | Hard links | Supported | Gated pending source verification | User-run native loop image |
| FAT32 | Exclusive rename | Safely refused | Gated | User-run native loop image |
| exFAT | Exclusive rename | Safely refused | Gated | User-run native loop image |

FAT32 rejects individual files larger than 4 GiB minus one byte. Incompatible FAT/exFAT names are refused without changing them. Actual capabilities, mount options, available space, and permissions determine whether an operation can proceed.

The corrected loop launcher reported automatic teardown for all three user-run images. This table describes the shared filesystem primitives. Native CHD and ISO conversion and eligible source deletion were verified on Btrfs. Additional native disc conversion and deletion, physical removal, network storage, and power-loss durability remain unverified. [Native integration tests](tests/integration/README.md)

### Recover a replaced file

The completion summary or error message gives the path to a hidden `.romprepper-recovery-<32 hex digits>` directory beside the output. Enable hidden files in your file manager to see it. The directory retains the actual displaced entry as `previous`, with the destination and SHA-256 hashes in `recovery.json`. A valid `completed.json` records publication. If the marker is missing or damaged, check the destination and recovery directory before taking action. An interrupted operation may also retain `staged` and an original hidden temporary name. A retained staged link can share the output's inode if interruption occurred after publication.

From the project root, recover verified previous bytes into an **unused** absolute filename in an existing directory.

```bash
PYTHONPATH=src python -m romprepper.processing.replacement \
  /absolute/path/to/.romprepper-recovery-0123456789abcdef0123456789abcdef \
  --output /absolute/path/to/recovered.csv
```

The recovery command refuses existing filenames, unsafe paths, unusable metadata and content that differs from the approved SHA-256. If recovery is refused, leave the journal intact and inspect its entries and current destination. Save any needed regular file to a separate unused location after checking its type and contents. RomPrepper keeps previous versions until you remove them yourself.

Protected replacement requires Linux filesystem support for no-follow descriptor-relative operations, exclusive rename, hard links and directory sync, with space for the new output and journal. The displaced file remains allocated. Execution probes the destination using private empty fixtures before staging replacement output. The preflight covers hard links, exclusive rename, directory sync and private ownership. Refusal preserves the existing file without opening a recovery journal when the preflight establishes that protection is unavailable. Choose a new filename or another destination. The real publication still rechecks safeguards because the mount or permissions can change after probing. The destination name can be absent briefly. Another process can fill it during that gap, or modify a displaced file through an already-open descriptor. RomPrepper refuses a conflicting publication without rolling back over the new occupant. The recovery data supports process interruption. Power-loss durability and network/removable filesystem compatibility remain unverified.

To migrate existing lists, copy them into the XDG list folder. Preserve both versions when filenames conflict.

## Game Transfer

Select a CSV, source folder and separate destination folder. **Preview Transfer** indexes regular files and shows matching candidates, missing requests, duplicate counts and storage estimates. Recursive scanning and content verification start enabled. Copies use actual source filenames. Enable **Preserve folder structure** to reproduce their relative directories. Preview creates no output directories.

The native input is a headerless UTF-8 CSV with or without BOM. One-field rows such as `filename` are game names. A multi-column legacy CSV is accepted only when the header identifies exactly one recognized filename column and following records have the same width. Blank entries are skipped. Malformed CSV, unrecognized column structures and slash-separated paths require correction. Spaces, punctuation, Unicode and quoted names are preserved. Backslashes are ordinary Linux filename characters.

Matching uses Unicode case folding and the source filename with its final suffix removed. For a CSV entry, the whole entry and the entry with its final suffix removed are both checked, so a name such as `Game.v2` can resolve a list generated without extensions. When both interpretations yield different candidates, or multiple files share a stem, all candidates are shown without automatically choosing among them. Check individual files to resolve the match. Equivalent requests share candidate rows and cannot copy a source to the same destination twice. Case variants remain distinct source files; planned destination names that differ only in case are treated as conflicts.

In a narrow viewport labels share a row with each path when space allows and stack at smaller widths. Hover over an input for its full path. The compact preview keeps the filename, checkbox, and status visible and shows a short summary of matches, exceptions, selection, and required storage. Expand **Selected match details** for the file paths, warnings, and complete preview statistics. With no row highlighted, use **Preview statistics**. The wide preview shows four columns and displays selected match details automatically. Use arrows to reach a row and Space to toggle it. **Transfer Games** becomes available after there is a current preview and a valid selection. Matching source changes or different destination snapshots require a new preview. Source symlinks, recovery paths and RomPrepper temporary names are skipped. Copying preserves originals, includes a storage recheck by destination filesystem, and retains completed files after cancellation or a later failure.

A CSV entry with the complete `.m3u` folder name matches the game folder. Each selected folder counts as one game. Transfer always verifies its complete file contents and preserves the internal paths, extra files and empty directories. Existing destination game folders are protected. Choose another destination to copy a game that already exists. A failed or cancelled game copy leaves the source intact and does not publish a partial game. Whole-folder publication requires private staging and an exclusive directory rename on the destination filesystem.

Existing files are protected by default. Enable **Replace existing files**, preview again and confirm the exact destination paths to allow protected replacement. Estimation covers staged bytes rounded to allocation units plus a recovery reserve per replacement. The old file remains allocated. Progress and the final report distinguish verified, unverified, failed and skipped files. A copy made with optional verification disabled still undergoes snapshot and size checks. Replacements always verify content and report the recovery path. See [Recover a replaced file](#recover-a-replaced-file) for filesystem requirements and recovery steps.

Progress and cancellation are inline while work runs. A result dialog shows completion, warnings, cancellation, or failure. Use its details and activity tabs to review skipped entries, **Export report** to save the complete report, and **Open destination folder** after a copy. The Recovery tab lists retained previous files and opens the selected recovery folder. Close the dialog to return to the preview without an embedded results panel.

**Export Missing Games** writes the original unmatched entries as a UTF-8 BOM CSV. Ambiguous matches, conflicts, deselection and copy failures are separate outcomes. An empty export contains only the BOM and loads as zero requests. Any existing export file requires protected replacement confirmation.

## Extract Files

During processing, the progress panel appears between Inputs and output and Options, as in CHD and ISO conversion. It shows the current archive or output file, elapsed time, and verified output files published out of the selected total. Use **Cancel operation** to stop remaining work.

Choose a game system, source folder, and destination root. Select one ZIP or 7z directly, or select individual files from **Preview Files**. The saved system definition determines the destination subfolder and whether to extract or copy archives intact. Paths and preferred formats are shown beneath the inputs. **Preview details** exposes full paths, planning warnings, member names, and storage. **Process Files** runs the eligible checked rows. An individual archive can extract to a system destination nested under the source folder. Directory scans require separate source and system destination trees.

Extraction preserves folder structure by default and excludes only TXT members of newly extracted archives. A missing preferred format is a warning. Other validated archive files remain eligible. Loose copies match the system's preferred extensions, or match all regular files when the settings are blank and loose copying is enabled. Intact arcade copies are byte-verified and keep the original archives. Nested archives are carried as ordinary files without recursive extraction. Explicit empty directory entries are validated but publication creates only directories required by files.

ZIP extraction uses Python's standard-library `zipfile` and the decompression methods available in that Python build. The 7z worker loads `libarchive.so.13` with `ctypes.CDLL` during 7z inspection and extraction. Its load, symbol resolution, format registration, and archive open establish availability for that operation. Failure affects the 7z preview or extraction. Startup, ZIP extraction and copy-only plans do not load libarchive for archive work. Settings checks the same runtime library in a bounded archive worker and reports missing or incompatible readers separately from unknown versions. The checker uses `archive_version_string()` where available.

7z extraction uses an external libarchive providing `libarchive.so.13`. Python's standard library follows the Python license terms. Libarchive primarily uses the two-clause BSD license with file-specific terms. 7-Zip primarily uses LGPL terms with BSD and unRAR terms for some components. The project bundles neither binary. [Python licensing](https://docs.python.org/3/license.html) · [Libarchive licensing](https://github.com/libarchive/libarchive/blob/master/COPYING) · [7-Zip licensing](https://www.7-zip.org/license.txt)

The decoder checks ZIP and 7z payloads during extraction, including excluded TXT files whose bytes are discarded. When an archive qualifies for requested source removal, a configured, compatible 7-Zip adds a supplemental integrity check. 7z extraction requires libarchive. The Arch package for the optional checker is `7zip`.

The archive worker reads metadata first and accepts only regular files and directories. It refuses traversal, ambiguous path syntax, links, special files, encryption, duplicate and case-conflicting names, and unsafe sizes. It uses a separate process with 512 MiB address-space, 90-second CPU, and 125-second wall-time bounds. Limits are 4,096 members, 8 GiB per file, and 16 GiB declared expansion per archive. Selected content is streamed into private staged files identified by numeric member index. Archive names are never passed to an extraction command or used as staging filesystem names. Member size and decoder integrity are checked, and the publisher independently checks SHA-256. These controls constrain archive-controlled paths and resource use. The native codec runs with the user's privileges.

Protected replacement requires confirmation of exact eligible paths and uses the [recovery workflow](#recover-a-replaced-file). If any planned member of an archive is protected, processing for that archive is blocked in the preview. Processing stages all selected members before publication. On a single destination filesystem, new files reuse their verified staged data through a hard link or exclusive rename. Protected replacement and publication across mount boundaries use a verified copy. A later failure or cancellation can leave already verified outputs published with an incomplete result. Source archives stay in place by default.

### Permanently delete verified source archives

Enable **Permanently delete source archives after successful processing**, refresh the preview, review the proposed originals, and click **Process Files**. The checkbox authorizes that operation and clears afterward. It is off by default. On verified Btrfs sources the operation can delete eligible ZIP and 7z originals after complete publication and content verification. An intact archive copy must match its original by SHA-256. Extraction requires published, verified members at the intended paths. Archives with omitted content, including actual TXT exclusions, stay in place. Loose files stay in place.

RomPrepper moves the actual original into a private same-filesystem staging directory, verifies its identity and content, and checks the published outputs again before unlinking the isolated entry. Unlink is irreversible. Cancellation stops additional deletions and preserves staged files that have yet to be unlinked. Interrupted or unexpected entries are retained. A successful deletion leaves no recovery copy. The results show logical sizes of deleted files. Snapshots, reflinks, and open holders may affect filesystem space reclaimed.

### Recover an interrupted or historical source journal

The results dialog shows **Source recovery** separately from destination **Recovery**. It opens the private sibling `.romprepper-source-recovery-<id>` directory containing `original`, the prepared `source.json` record, and, after verification, `completed.json`. The records contain the original path, expected and verified SHA-256, verified output paths, operation ID, method, size and time. Keep the journal together at the recorded location. Copy verified bytes to a new, unused path with this command:

```sh
PYTHONPATH=src python -m romprepper.processing.source_recovery \
  /absolute/path/to/.romprepper-source-recovery-0123456789abcdef0123456789abcdef \
  --output /absolute/path/to/unused-name.zip
```

Replace the placeholder journal path with the real path shown in the results. The command verifies the recorded SHA-256, refuses occupied paths, and leaves the recovery file intact. An interrupted journal can have a prepared record with no completion marker. If the recorded original is missing or the bytes differ, leave the journal intact for inspection.

Final revalidation and filesystem calls are separate. Staging protects against a swap at the original name and preserves an unexpected displaced entry. It cannot exclude an external writer holding an open descriptor or another process with the same user privileges that can access private staging. Power-loss durability is unverified. Do not manually purge historical or interrupted records unless you have inspected them. Game Transfer remains copy-only.

### Processing results contract

Game List Creator, Game Transfer, Extract Files, Convert to CHD, Convert to ISO, and M3U Creator use the shared results dialog. A tool keeps its read-only preview embedded and shows the compact operation panel while busy. It tracks its own active request, opens one shared modal on a terminal result, and passes the outcome, activity text, and applicable destination and recovery paths. The operation manager owns cancellation and the worker lifecycle. Successful previews stay in the workspace and completed results leave no embedded panel.

## M3U Creator

1. Choose one game folder or the system folder containing your game folders. Click **Preview Files** to see each game's status, destination and exact playlist text.
2. Review the ready games and click **Create M3U**. The tool writes `GameName.m3u` as UTF-8 with one relative path per line in numeric disc order. It then renames the game folder to `GameName.m3u`, which contains the playlist, the disc files and their existing subfolders. The playlist and folder have the same name.
3. Correct any skipped sets and preview again. Correctly organized games are skipped. Incomplete sets, duplicate labels, conflicting editions, unsupported images or references, and occupied folder destinations are reported in the preview. An existing playlist with different contents requires explicit replacement confirmation.

Supported disc entries are CHD v3–5, CUE, and GDI. Explicit Disc, Disk or CD identifiers can come from filenames or disc subfolders. CUE and GDI checks validate structure and readable, contained track references. CHD playlist checks read headers. The tool leaves disc bytes intact and uses verified playlist publication and a no-overwrite folder rename. A failed or cancelled rename can leave a verified playlist in the original folder. Preview again to retry, and review external playlist or descriptor references before renaming games. The matching folder and playlist names follow the ES-DE convention. Source deletion remains limited to eligible Btrfs sources, and protected replacement remains unavailable on FAT32 and exFAT. Native folder renames on ext4, FAT32 and exFAT were not verified for 2.1.0.

Open the playlist in a frontend or emulator that supports the listed disc formats. [ES-DE user guide](https://gitlab.com/es-de/emulationstation-de/-/blob/master/USERGUIDE.md#multiple-game-files-installation) · [Libretro disc swapping](https://docs.libretro.com/guides/disc-swapping/)

## Optional processing dependencies

Open **Settings → Dependencies** to check 7-Zip, chdman, and bchunk. Use an absolute executable path or Browse to override PATH discovery. Recheck tests the displayed paths. Use **Save settings** to keep the overrides, or **Restore automatic detection** to clear them. Choose only executables you trust because a version/capability probe launches the selected program.

The package names are `7zip`, `mame-tools`, and `bchunk`. Use your distribution’s package manager. RomPrepper never installs or elevates to install them.

- Arch packages, also relevant on Omarchy and CachyOS with the Arch repositories enabled. [7zip](https://archlinux.org/packages/extra/x86_64/7zip/), [mame-tools](https://archlinux.org/packages/extra/x86_64/mame-tools/), [bchunk](https://archlinux.org/packages/extra/x86_64/bchunk/).

Local diagnostics go to `romprepper.log` under the diagnostic state path, with two rotated backups. Debug logging is disabled by default.

## Source layout

`src/romprepper/` contains the Qt entry point, window and navigation, tool forms, shared widgets, appearance, settings and Linux resources. `src/romprepper/processing/` contains read-only plans, file and subprocess primitives, cancellation and the single-worker manager. `tests/` contains the isolated standard-library test suite. `pyproject.toml` declares the Python dependency and executable entry point.

## Attribution and license

StaleUser0101 developed the original Rom Processor with Claude AI assistance. The RomPrepper cartridge icon was generated specifically for this application using ChatGPT. The public source includes the approved hero banner and social preview.

RomPrepper is distributed under the [MIT License](LICENSE). System dependencies have separate licensing terms. The source export includes no third-party binaries. See [dependency and redistribution notes](DEPENDENCIES.md).
