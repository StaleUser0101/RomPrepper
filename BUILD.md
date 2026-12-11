# Build and verify RomPrepper

Build from the sanitized public source on Linux x86-64. Commands need Bash, Python 3.11+, GNU tar, gzip, zstd, bsdtar, ImageMagick and coreutils. The application uses external Python and PySide6/Qt. See the [dependency and redistribution notes](DEPENDENCIES.md). The build performs no downloads or system installs.

```bash
mkdir -p ../RomPrepper/dist
bash packaging/build.sh "$(pwd)/../RomPrepper/dist/2.2.0-local"
cd ../RomPrepper/dist/2.2.0-local
sha256sum -c SHA256SUMS.txt
```

Choose a new output directory outside the source checkout. The builder uses the Git commit timestamp unless SOURCE_DATE_EPOCH is provided. It emits unsigned artifacts. The Arch package is `romprepper-2.2.0-1-any.pkg.tar.zst` and contains Python and desktop resources. The tested machine architecture is x86-64. Both launchers report `2.2.0`.

## Install or inspect

To inspect the installer before running it, download it from the official latest stable release. The installer checks the selected download when run with `--check`. The version-independent URL supports fresh installations and upgrades from the official release channel.

```bash
curl -q --proto '=https' --proto-redir '=https' -fsSLO https://github.com/StaleUser0101/RomPrepper/releases/latest/download/install.sh
less install.sh
bash install.sh --check
bash install.sh
```

The optional one-line install uses the same release channel. Running it authorizes the downloaded Bash installer to begin installation.

```bash
curl -q --proto '=https' --proto-redir '=https' -fsSL https://github.com/StaleUser0101/RomPrepper/releases/latest/download/install.sh | bash
```

For a downloaded release or a local candidate, keep all four files together. Run `sha256sum -c SHA256SUMS.txt`, inspect `install.sh` and the selected archive, then run `bash install.sh --check .` and `bash install.sh .`. The installer rejects unstable tags and downgrades. The installer and release packages are unsigned and rely on the official GitHub HTTPS channel for publisher trust. A SHA-256 manifest from the same source detects corruption and cannot independently authenticate that source. The native installer rechecks the checksum and package identity in root-owned staging before invoking pacman under the machine's existing package policy.

The quick installer selects the Arch package on Arch-family systems and the generic archive elsewhere. Use `bash install.sh --generic` (add `.` for local files) to choose a per-user installation. Upgrades retain existing preferences and data. The installer detects an existing managed generic installation when choosing the install method and skips an already-current version. Debian-family installation is deferred for both delivery methods. Inspection with `--check --generic` is available on those systems.

Generic installation checks for Python 3.11+, PySide6 and Qt 6.12.1 or newer within Qt 6, libarchive 3.8.11+ when the 7z library is present, and 7-Zip 26.06+ when found on PATH. Use maintained dependency builds with applicable security updates. See [dependency and redistribution notes](DEPENDENCIES.md). Add `~/.local/bin` to PATH and keep the checked Python runtime on PATH when launching the app.

For direct Arch installation, after inspecting and verifying the package, use `sudo pacman -U ./romprepper-2.2.0-1-any.pkg.tar.zst` in an environment with the reviewed dependencies.

For manual generic use, verify the manifest and inspect the archive member list with `tar -tzf`. Extract the trusted archive into a new user-owned directory and run its `bin/romprepper` launcher under the reviewed runtime. Managed generic upgrades use the installer to replace the active release and retain XDG preferences and data.

Use `sudo pacman -R romprepper` to uninstall the Arch package or `bash install.sh --uninstall` for a generic installation. User preferences, XDG data, logs and ROMs remain available.
