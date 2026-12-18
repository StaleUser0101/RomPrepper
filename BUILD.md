# Build and install RomPrepper

## Install, inspect, or update

Run this command as your desktop user to install or upgrade from the latest GitHub release. It executes the downloaded installer immediately.

```bash
curl -q --proto '=https' --proto-redir '=https' -fsSL https://github.com/StaleUser0101/RomPrepper/releases/latest/download/install.sh | bash
```

To inspect the installer first, use these commands instead.

```bash
curl -q --proto '=https' --proto-redir '=https' -fsSLO https://github.com/StaleUser0101/RomPrepper/releases/latest/download/install.sh
less install.sh
bash install.sh
```

Use `bash install.sh --check` to verify the selected artifact without installing
software or requesting elevation. For a downloaded release directory, run
`bash install.sh /path/to/release` or `bash install.sh --check /path/to/release`.
The directory must contain the selected artifact and `SHA256SUMS.txt`.
The unsigned release uses SHA-256 for download integrity and the official
GitHub HTTPS channel for publisher trust.

The 2.3.1 installer uses pacman on Arch-family systems and APT on Debian 13 and
Ubuntu 26.04. On Linux Mint 22.3, APT provides any missing system runtime
libraries, and the installer downloads hash-verified PySide6 Essentials and
Shiboken 6.12.1 from PyPI into a private virtual environment. Mint installs
RomPrepper and its desktop launcher for the current user. System changes are
described before elevation. Package managers use their normal repository
and signature checks. Optional CHD, ISO and supplemental 7-Zip tools are
available separately. [Dependency details](DEPENDENCIES.md)

Launch **RomPrepper** from the application menu or run `romprepper`.
For a per-user install, the terminal command is at `~/.local/bin/romprepper`.
Repeat the installation command to update. The installer refuses downgrades.

## Remove

Run `bash install.sh --uninstall` as the same desktop user with the same
XDG directories. This removes the native package or the managed per-user
application and its private runtime. Settings, ROMs and system dependencies
are preserved.

## Build from source

The builder requires Linux x86-64, Git, Bash, Python 3.11+, GNU tar, gzip, zstd, bsdtar, GNU ar, ImageMagick, and coreutils. It uses external Python and PySide6/Qt runtimes. The Arch step requires Arch devtools and elevation to prepare a clean chroot and download build dependencies. Run from the checkout root with an absolute output path outside the checkout. The output directory must not exist.

```bash
bash packaging/build.sh "$PWD/../romprepper-build"
(cd ../romprepper-build && sha256sum -c SHA256SUMS.txt)
```

The builder uses `SOURCE_DATE_EPOCH` when set and the Git commit timestamp otherwise. It emits unsigned Arch and Debian packages, a generic Linux x86-64 archive, a standalone installer, and the checksum manifest. The Arch package is labeled `any` because it contains Python and desktop resources. Release installation was verified on x86-64.

## Tests

Run the unit suite from the checkout root.

```bash
QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m unittest discover -s tests -v
```

See the [native filesystem test guide](tests/integration/README.md) for integration fixtures and requirements.
