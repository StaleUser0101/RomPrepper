# Changelog

## 2.3.2

- Extract Files now lets large ZIP and 7z archives finish without fixed CPU, elapsed time, memory or expansion limits. Errors identify interrupted workers, oversized metadata and decoder failures.

## 2.3.1

- Convert to CHD restores the original Automatic behavior for standalone ISO9660 images of any size. Preview shows CD and conversion uses `chdman createcd`. Manual CD and DVD choices remain available.
- Restored the one-line install and upgrade command alongside the optional inspection steps.

## 2.3.0

- The Arch package adds theme-aware launcher icons for Omarchy’s Arcade and Papercraft sets. The original full-color icon remains available.

## 2.2.1

- Accept standard CUE flags and allow authorized deletion after required track and ownership checks. Warn in preview when conversion may omit audio playback flags.
- Validate the standard 7z signature before preview, extraction, or supplemental integrity checks. Self-extracting executables are refused.
- Keep supplemental 7-Zip checking optional. Report missing or unsuitable versions in Settings.
- Use one installer for Arch-family systems, Debian 13, Ubuntu 26.04, and Linux Mint 22.3. Resolve system dependencies automatically and provision a private Qt runtime on Mint.

## 2.2.0

### Added

- Game List Creator lists each valid multi-disc folder once under its full `.m3u` name when it contains a matching playlist, and flags invalid folders.
- Game Transfer copies and verifies whole multi-disc folders from CSV entries, preserving their relative paths and empty directories.
- The standalone installer resolves the latest stable release for installation or upgrade.

### Improved

- Game List Creator displays the default output path resolved from the XDG data directory.
- Confirmed replacement atomically publishes verified files without creating a backup. Opt-in source deletion rechecks file identities before unlinking. Historical recovery files remain accessible.
- Native filesystem checks covered replacement, eligible source deletion, and game-folder operations on Btrfs, ext4, exFAT, and FAT32. FAT32 retains its 4 GiB minus one byte per-file limit.

### Fixed

- Settings and Game Systems controls fit narrow windows on older Qt versions.

## 2.1.0

### Added

- Convert to CHD places single-disc output in the system folder and groups numbered multi-disc output in game folders.
- M3U Creator handles one game folder or a batch of folders and writes relative paths in numeric disc order. It renames each ready game folder to match the playlist filename, including the `.m3u` extension.

### Improved

- Disc previews identify incomplete, duplicate, and conflicting sets. CHD source deletion requires a complete eligible multi-disc selection and removes associated folders only when empty.

## 2.0.4

### Improved

- ZIP and 7z extraction check integrity during decoding. Eligible source removal retains the optional supplemental 7-Zip check.
- Extraction stages members on the destination filesystem and publishes verified new files without an extra copy where supported. Progress counts files as they are published.
- A single archive can extract to a nested destination. Directory scans still require separate source and destination trees.

### Fixed

- Cancel is the default action and receives initial keyboard focus in the Game Transfer replacement dialog.

## 2.0.3

### Improved

- Extract Files shows the current file, elapsed time, verified output counts, and cancellation in the progress panel shared with CHD and ISO conversion.

### Fixed

- Dreamcast CUE/BIN conversion preserves GD-ROM density markers and checks the high-density boundary before publishing the CHD.

## 2.0.2

### Fixed

- Packaged installations can launch the archive worker, restoring libarchive detection, 7z preview and extraction, and optional 7-Zip checks.

## 2.0.1

### Improved

- The bundled Sega Saturn definition prefers CHD. Saved definitions retain their formats.
- About displays version information, credits, the MIT license, and the project link.

## 2.0.0

### Added

- Linux desktop tools for archive extraction, ROM transfer, CSV game lists, CHD and ISO conversion, and M3U playlists.
- Arch package and generic Linux x86-64 archive with a SHA-256 manifest and standalone installer.
