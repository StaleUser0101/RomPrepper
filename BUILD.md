# Build and install RomPrepper

## Install or inspect

Download RomPrepper from the [official GitHub releases](https://github.com/StaleUser0101/RomPrepper/releases). Packages target Linux x86-64. The Arch package requires Python 3.11+, Qt Base and PySide6 6.12.1+ within Qt 6, and `hicolor-icon-theme`. The managed generic install requires Python 3.11+ and PySide6/Qt 6.12.1+ within Qt 6. If present, libarchive must be 3.8.11+ and 7-Zip on PATH must be 26.06+. Use maintained distribution builds. [Dependency details](DEPENDENCIES.md)

The installer and packages are unsigned. The release SHA-256 manifest checks download integrity. Publisher trust relies on the official GitHub HTTPS channel.

### Quick installer

Run as your desktop user. The installer selects the Arch package on Arch-family systems or the per-user generic archive on other eligible systems. It requests elevation for native package installation. Debian-family installation is blocked. Use `--generic` to select the per-user method explicitly.

```bash
curl -q --proto '=https' --proto-redir '=https' -fsSLO https://github.com/StaleUser0101/RomPrepper/releases/latest/download/install.sh
less install.sh
bash install.sh --check
bash install.sh
```

The `--check` option verifies the selected package or archive without installing it. Add `--generic` to both Bash commands to select the generic archive. Inspection with `--check --generic` also works on Debian-family systems.

After reviewing the installer, you can also run it directly from the latest release URL.

```bash
curl -q --proto '=https' --proto-redir '=https' -fsSL https://github.com/StaleUser0101/RomPrepper/releases/latest/download/install.sh | bash
```

### Install from downloaded files

For 2.2.0, put `install.sh`, the Arch package, the generic archive, and `SHA256SUMS.txt` from the same release into one directory. Verify the manifest and inspect the installer before running it.

```bash
sha256sum -c SHA256SUMS.txt
less install.sh
bash install.sh --check .
bash install.sh .
```

For direct native installation, verify and inspect the package, install the required dependencies from your distribution's normal repositories, then run the following command.

```bash
sudo pacman -U ./romprepper-2.2.0-1-any.pkg.tar.zst
```

For standalone use, inspect the verified generic archive with `tar -tzf romprepper-2.2.0-linux-x86_64.tar.gz`. Extract it into a new user-owned directory and run its `bin/romprepper` with the required Python and Qt runtime. This method leaves desktop integration and updates to you.

### Launch, upgrade, or uninstall

- Launch **RomPrepper** from your application menu or run `romprepper`. For a managed generic install, put `~/.local/bin` and the checked Python runtime on PATH.
- Upgrade a managed installation by repeating the quick installer steps with the latest release. The default installer selection respects a managed generic installation on Arch-family systems. It skips a current installation and rejects downgrades. For manual Arch installs, use `pacman -U` with the newer verified package. For manually extracted archives, extract the newer verified archive to a new directory and use its launcher.
- Remove the Arch package with `sudo pacman -R romprepper`. Remove a managed generic installation with `bash install.sh --uninstall` as the same desktop user and with the same XDG paths. To remove a manually extracted copy, remove its extracted program directory.
- Upgrades and managed uninstall preserve preferences, XDG data, logs, and ROMs. To switch between native and managed generic installations, uninstall the existing installation first.

## Build from source

The builder requires Linux x86-64, Git, Bash, Python 3.11+, GNU tar, gzip, zstd, bsdtar, ImageMagick, and coreutils. It uses external Python and PySide6/Qt runtimes and performs no downloads or system installs. Run from the checkout root with an absolute output path outside the checkout. The output directory must not exist.

```bash
bash packaging/build.sh "$PWD/../romprepper-build"
(cd ../romprepper-build && sha256sum -c SHA256SUMS.txt)
```

The builder uses `SOURCE_DATE_EPOCH` when set and the Git commit timestamp otherwise. It emits an unsigned Arch package and Linux x86-64 archive, a standalone installer, and the checksum manifest. The Arch package is labeled `any` because it contains Python and desktop resources. Release installation was verified on x86-64.

## Tests

Run the unit suite from the checkout root.

```bash
QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m unittest discover -s tests -v
```

See the [native filesystem test guide](tests/integration/README.md) for integration fixtures and requirements.
