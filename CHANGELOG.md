# Changelog

## Unreleased

- Preserved the local Rom Processor v1.3 baseline, including its original icon and INI. The legacy application behavior and displayed version remain preserved.

## RomPrepper 2.2.0

- Keep Settings and its Game Systems actions within narrow windows on older Qt builds.
- Atomically replace verified files after confirmation and verify the identities of opted-in source files before deleting them in place.
- Verify the revised workflows on Btrfs, ext4, exFAT and FAT32 images. Keep historical recovery files, archive and conversion checks, and the FAT32 file-size limit.
- List valid multi-disc folders by their complete `.m3u` name, flag invalid folders and show the resolved XDG output path.
- Transfer each listed multi-disc folder as one verified game, preserving its internal structure and protecting existing destinations.
- Resolve the latest stable release with the standalone quick installer. Retain local inspection and manual installation.

## RomPrepper 2.1.0

- Organize single-disc CHD outputs in the system folder and numbered multi-disc outputs in game folders, with classifications and conflicts in the preview.
- Require a complete eligible multi-disc selection for verified source deletion and remove associated source folders only when empty.
- Create numerically ordered M3U playlists for individual game folders or a system of game folders. Rename each ready game to its playlist name with no-overwrite protection and skip already organized or unresolved games.

## RomPrepper 2.0.4

- Check archive integrity during ordinary ZIP and 7z extraction and retain the optional supplemental check for eligible source removal.
- Stage archive members on the destination filesystem and publish verified new files without copying where supported. Count verified outputs as they publish.
- Allow nested destinations for individual archive extraction and retain directory-scan overlap protection.
- Restore initial keyboard focus and the default action to Cancel in the Game Transfer replacement dialog.

## RomPrepper 2.0.3

- Preserved Dreamcast GD-ROM density markers in staged CUE files and checked the high-density boundary before publishing CHDs.
- Updated Extract Files to show verified output counts, the current file and live elapsed time in the shared cancellable progress panel.
- Aligned the Extract Files progress panel and activity log with the CHD and ISO layouts.

## RomPrepper 2.0.2

- Fixed archive worker launch in packaged installations, restoring libarchive detection, 7z preview and extraction, and optional 7-Zip integrity checks.

## RomPrepper 2.0.1

- Set the bundled Sega Saturn preferred format to .chd. Saved system definitions are preserved.
- Updated About with release metadata, credits, MIT license, and a GitHub repository link.
- Documented CachyOS and Omarchy Edge compatibility, pending Omarchy Stable dependencies, and the Debian deferral.

## RomPrepper 2.0.0

- Prepared the Arch package, generic Linux archive, and checksum-verifying quick installer. Debian-family installation is deferred pending dependency security and native verification.

## RomPrepper 2.0.0-rc.1 — release candidate

- Added local Arch, Debian and generic Linux package builders and a checksum-verifying installer.

## RomPrepper 2.0.0-alpha.1 — development

- M9 leaves configurable path fields blank on fresh configuration and reset. Game List Creator uses the internal XDG list directory when its output field is blank. The audit generalized public-facing examples and limited proposed packaging inputs. Publication remains gated on privacy, rights, dependencies, and distribution verification.


- Recorded M7.4 user acceptance with the post-workload RSS exception and completed M7.5 integrated regression verification. All 252 application and 16 integration tests passed.

- M7.4 bounds the in-memory application icon using the original artwork and reuses directory-relative prefixes during Game List scans. Qt UI tests now complete deferred widget deletion during fixture teardown. The standalone geometry assertions remain in place.

- Recorded all twelve M7.2 acceptance checks. M7.3 improved focus and keyboard dismissal, limited results dialogs with long paths, and fixed the isolated geometry test's queued-layout handling. M7.3 passed coordinator review and all twelve user acceptance checks.

- Reviewed General, Appearance, Paths, Game Systems, Dependencies and About in M7.2. Fixed folder precedence, affected-preview invalidation, fullscreen size persistence, and invalid-settings reset retry. Dependency status now checks chdman command capabilities. M7.2 awaits review and user acceptance.

- Removed the History workspace and Settings placeholder under the approved M7.1 scope revision. Legacy History workspace values fall back to Extract Files. Existing data, manual report exports, diagnostics and recovery remain available.
- Standardized Preview Files across all six tools, added consistent full-path tooltips, and improved keyboard focus and space for shared result details. M7.1 passed review and all ten user acceptance checks.

- Implemented M3U Creator for one game folder with CHD, CUE and GDI discovery, numeric and manual ordering, exact relative UTF-8 previews, verified playlist publication and protected replacement. M6 passed coordinator review and all 14 user acceptance checks on December 5, 2026, including playlist launch and disc switching on the user's setup. All six processing tools are accepted. M7 awaits separate approval.

- Accepted M5 on December 4, 2026. Convert to CHD and Convert to ISO are accepted, including eligible Btrfs source deletion. The user retest of *a user-supplied split-BIN Dreamcast game* resolved the split-BIN compatibility report. Local integration retains the alpha version and development history.

- Enabled opt-in permanent ISO source deletion on Btrfs after every selected output is verified and published. The ISO-specific policy accepts loss of raw sector and CUE layout information.
- Recorded final M5.1 user acceptance for CHD conversion and checkbox-only source deletion in CHD and Extract Files.

- Simplified Extract Files and Convert to CHD source deletion authorization to a default-off, current-operation checkbox. The checkbox resets after processing. Protected destination replacement retains its confirmation and recovery.

- Enabled permanent CHD source deletion for verified Btrfs layouts, with recursive ownership checks and production readback equivalence.

- Added opt-in, permanently deleting verified source archives on Btrfs. Interrupted staging and all historical recovery data remain accessible.
- Fixed CHD progress by streaming current-file compression percentages and showing a moving segment during stages without reliable percentages.

- Implemented CHD discovery, descriptor validation, read-only previews, staged chdman execution, verified publication, and modal results. Fixed command discovery when chdman prefixes its help lines with the invocation path. Verified seven generated disc layouts with chdman 0.289 on Btrfs. CHD source deletion was initially gated.

- Added the PySide6 window, sidebar, six tool workspaces, Settings, and an empty History page.
- Added System, Light and Dark themes with the original cartridge icon and version display.
- Added validated XDG preferences, atomic writes, recovery with backups, and safe reset.
- Fixed narrow tiled Settings layout by allowing the General and Appearance forms to wrap long rows.
- Fixed overlapping Settings category highlights with uniform, font-aware rows and independent selection bounds.
- Added shared operation plans, one-worker execution, cancellation, verified copies, safe output publication, and exportable results.
- Added dependency discovery and overrides, bounded subprocess handling, operation widgets, and rotating local diagnostics.
- Added the 27 preserved game systems, one-time safe development INI migration, and a searchable editor with native JSON import and export.
- Added a names-only Game Systems table with full selected details in narrow windows and retained the four-column view at wider widths.
- Connected saved system definitions and archive methods to the Extract Files selector.
- Added Game List Creator with read-only preview, filtering, exact-name duplicate handling, and verified UTF-8 BOM CSV output.
- Added verified no-overwrite migration of checkout CSV lists.
- Enabled explicitly confirmed protected replacement for CSV and report exports, with byte-verified recovery of displaced files and no-overwrite publication. The same policy protects Settings definition exports.
- Added Game Transfer with legacy-compatible CSV loading, selectable matches, verified copying, protected replacement, and missing-game export.
- Moved Game Transfer outcomes into a modal with report, activity, and recovery actions. Reflowed narrow inputs and actions and made selected match details expandable.
- Increased visible rows in the tiled Game Transfer preview with denser path controls, shorter totals, and expandable statistics.
- Added a responsive Game Transfer preview and isolated coverage for stale inputs, storage, cancellation, and recovery. Disc processing actions remain disabled.

- Standardized processing results popups for Game List Creator, Game Transfer, and Extract Files.
- Enabled verified ZIP and 7z processing, byte-verified intact archive and uncompressed file copying, and protected replacement in Extract Files. Source archive deletion remains gated.

- Added Linux exclusive-rename fallback for new files on destinations without hard links, with verified staging, directory synchronization, and FAT/exFAT validation. Protected replacement retains its recovery requirements.

- Added an opt-in Linux filesystem integration harness and verified the Btrfs workflows. User-run FAT32 and exFAT image workflows passed. Native ext4 remains pending.
- Added a device-specific runtime automount guard and verified cleanup checks to the loop-image launcher after an exFAT desktop remount.

- Dependencies distinguishes built-in ZIP, the libarchive 7z reader, and optional 7-Zip integrity checking. User-run FAT32, exFAT, and ext4 loop checks completed with automatic teardown.
- Detect unsupported protected replacement before staging or creating a recovery journal using destination capability checks.

- Recorded user acceptance of the FAT32 and exFAT protected replacement refusal retest.

- M4 accepted on December 3, 2026. The user completed all 22 acceptance checks. The local integration retains `2.0.0-alpha.1` and the M4 branch history. M5 awaits separate approval.

## Rom Processor v1.3
