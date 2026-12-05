# Build and verify RomPrepper

Build from the sanitized public source on Linux x86-64. Commands need Bash, Python 3.11+, GNU tar, gzip, GNU ar, zstd, bsdtar, ImageMagick and coreutils. The application uses external Python and PySide6/Qt. See the [dependency and redistribution notes](DEPENDENCIES.md). The build performs no downloads or system installs.

```bash
bash packaging/build.sh "$(pwd)/../romprepper-rc-artifacts"
cd ../romprepper-rc-artifacts
sha256sum -c SHA256SUMS.txt
```

Choose a new output directory outside the source checkout. The builder uses the Git commit timestamp unless SOURCE_DATE_EPOCH is provided. It emits unsigned artifacts. The native package labels are Arch `any` and Debian `all` because the payload is Python, data and desktop resources. The tested target is x86-64. Native package versions are `2.0.0rc1-1` and `2.0.0~rc1-1`. Both launchers report `2.0.0-rc.1`.

## Install or inspect

Use a trusted local copy of the candidate directory. Verify its checksums, then inspect the script and native payloads before installing. No public download location is configured. If supplied with a trusted HTTPS artifact directory, the installer downloads the selected artifact and verifies its manifest entry. The unsigned manifest protects against accidental corruption. It does not authenticate the release source.

```bash
less install.sh
bash install.sh --check .
bash install.sh .
```

The quick installer selects Arch, Debian-family, or generic Linux from os-release. It checks the selected package before installation and uses elevation only for a native package manager. To force the per-user standalone installation, use `bash install.sh --generic .`. Generic installation needs an existing supported Python and patched PySide6 runtime. Add `~/.local/bin` to PATH for the command and desktop launcher. Install the archive with this script so the program and launcher links stay synchronized.

For direct native installation, after inspecting and verifying the package, use `sudo pacman -U ./romprepper-2.0.0rc1-1-any.pkg.tar.zst` on Arch or `sudo apt install ./romprepper_2.0.0~rc1-1_all.deb` in a compatible Debian environment. Use a disposable environment for release checks. Final target package revisions, dependency remediation and installed desktop behavior still require verification.

To uninstall, use the native package manager (`sudo pacman -R romprepper` or `sudo apt remove romprepper`) or `bash install.sh --uninstall` for a generic installation. User preferences, XDG data, logs and ROMs remain available. The generic installer retains its ownership marker and lock so a later install can reuse the same location safely.
