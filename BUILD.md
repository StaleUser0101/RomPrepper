# Build and verify RomPrepper

Build from the sanitized public source on Linux x86-64. Commands need Bash, Python 3.11+, GNU tar, gzip, zstd, bsdtar, ImageMagick and coreutils. The application uses external Python and PySide6/Qt. See the [dependency and redistribution notes](DEPENDENCIES.md). The build performs no downloads or system installs.

```bash
mkdir -p ../RomPrepper/dist
bash packaging/build.sh "$(pwd)/../RomPrepper/dist/2.0.4"
cd ../RomPrepper/dist/2.0.4
sha256sum -c SHA256SUMS.txt
```

Choose a new output directory outside the source checkout. The builder uses the Git commit timestamp unless SOURCE_DATE_EPOCH is provided. It emits unsigned artifacts. The Arch package is `romprepper-2.0.4-1-any.pkg.tar.zst` and contains Python and desktop resources. The tested machine architecture is x86-64. Both launchers report `2.0.4`.

## Install or inspect

Use a trusted local copy of the release directory. Verify its checksums, then inspect the script and native payloads before installing. No public download location is configured. If supplied with a trusted HTTPS artifact directory, the installer downloads the selected artifact and verifies its manifest entry. The unsigned manifest protects against accidental corruption. It does not authenticate the release source.

```bash
less install.sh
bash install.sh --check .
bash install.sh .
```

The quick installer selects the Arch package on Arch-family systems and the generic archive elsewhere. Use `bash install.sh --generic .` to choose a per-user installation. Debian-family installation is deferred for both delivery methods. Inspection with `--check --generic` is available on those systems.

Generic installation checks for Python 3.11+, PySide6 and Qt 6.12.1 or newer within Qt 6, libarchive 3.8.11+ when the 7z library is present, and 7-Zip 26.06+ when found on PATH. Use maintained dependency builds with applicable security updates. See [dependency and redistribution notes](DEPENDENCIES.md). Add `~/.local/bin` to PATH and keep the checked Python runtime on PATH when launching the app.

For direct Arch installation, after inspecting and verifying the package, use `sudo pacman -U ./romprepper-2.0.4-1-any.pkg.tar.zst` in an environment with the reviewed dependencies.

Use `sudo pacman -R romprepper` to uninstall the Arch package or `bash install.sh --uninstall` for a generic installation. User preferences, XDG data, logs and ROMs remain available.
