# Dependencies and redistribution

RomPrepper requires Python 3.11+ and PySide6 6.8+ with Qt 6. The compatibility floor in project metadata is independent of the security requirements for a release. ZIP support uses Python's standard library. libarchive is needed for 7z extraction. 7-Zip is an optional supplemental integrity checker for eligible source removal. CHD and ISO conversion use chdman and bchunk respectively.

## Runtime security

Use supported dependency builds with applicable security updates. Distribution backports can supply fixes without matching upstream version numbers. The 2.2.0 installer enforces the runtime versions described in the [installation guide](BUILD.md#install-or-inspect).

The application directly uses Qt Core, Gui and Widgets. Its bundled PNG is decoded by Qt Gui. It does not call Qt Multimedia WAV playback or decoding, Qt Quick VectorImage, QDom or QXmlSimpleReader, or Qt Network HTTP APIs. ISO WAV verification uses Python, which limits direct exposure to the reviewed Qt Multimedia advisory. Qt modules and desktop plugins can still be loaded by the runtime. Check the distro tracker for open Qt Core advisories such as the CBOR parsing issues, even though RomPrepper settings and report inputs are JSON. [Qt security advisories](https://www.qt.io/security-advisories) · [Qt 6.12.1 release](https://www.qt.io/blog/qt-6.12.1-released) · [Debian Qt Base tracker](https://security-tracker.debian.org/tracker/source-package/qt6-base)

Use a maintained libarchive package for the 7z reader. RomPrepper validates the standard 7z signature on the open archive before decoding. This prevents executable headers from reaching libarchive’s self-extracting archive detection. Arch's libarchive 3.8.11-2 incorporates the upstream 3.8.11 security release. For optional 7-Zip, use a maintained build with fixes through upstream 26.06 or documented equivalent coverage. Later fixes may be needed. Read-only archive testing still exposes decoder code. 7-Zip 26.04 predates later upstream security fixes. [Libarchive releases](https://github.com/libarchive/libarchive/releases) · [Debian libarchive tracker](https://security-tracker.debian.org/tracker/source-package/libarchive) · [7-Zip changelog](https://www.7-zip.org/history.txt)

Conversion checks used chdman 0.289 and bchunk 1.2.2. Use maintained distributor builds and verify the specific tool and capabilities on the target. MAME advisories can cover packages containing tools, and advisory coverage for bchunk is limited. [MAME distro advisory example](https://ubuntu.com/security/notices/USN-7913-1) · [bchunk upstream](https://github.com/hessu/bchunk)

## Notices

RomPrepper's MIT notice applies to the project. This source tree does not redistribute the dependency binaries. Python, Qt/PySide6 and each optional native dependency retain their own terms. [Python license](https://docs.python.org/3/license.html) · [Qt for Python licenses](https://doc.qt.io/qtforpython-6/licenses.html) · [Libarchive notices](https://github.com/libarchive/libarchive/blob/master/COPYING) · [7-Zip license](https://www.7-zip.org/license.txt) · [MAME license](https://github.com/mamedev/mame/blob/master/COPYING) · [bchunk upstream license](https://github.com/hessu/bchunk)

## Verified package revisions

The Arch package was checked for installation, offscreen launch, upgrade, and removal in an isolated Arch environment. Installed revisions included Python 3.14.10-1, Qt Base, PySide6 and Qt Wayland 6.12.1-1, libarchive 3.8.11-2, 7-Zip 26.06-1, mame-tools 0.289-1 and bchunk 1.2.2-8. The checks also covered dependency detection, 7z extraction, and native Wayland launch through the desktop entry on Omarchy. [Arch Qt Base](https://archlinux.org/packages/extra/x86_64/qt6-base/) · [Arch PySide6](https://archlinux.org/packages/extra/x86_64/pyside6/) · [Arch libarchive](https://archlinux.org/packages/core/x86_64/libarchive/) · [Arch 7-Zip](https://archlinux.org/packages/extra/x86_64/7zip/)

Debian 13 and Ubuntu 26.04 use their maintained distribution PySide6 and Qt packages. The reviewed advisories cover application paths such as CBOR parsing, XML parsing, Qt Network and QML VectorImage that RomPrepper does not use. The Mint 22.3 installer resolves required system libraries through APT and downloads PySide6 Essentials 6.12.1 and Shiboken 6.12.1 separately from PyPI into a per-user environment. They retain their upstream license terms. [Debian Qt tracker](https://security-tracker.debian.org/tracker/source-package/qt6-base) · [Ubuntu Qt advisory](https://ubuntu.com/security/notices/USN-9721-1) · [Qt for Python licenses](https://doc.qt.io/qtforpython-6/licenses.html)

The optional 7-Zip check runs only when a suitable 26.06 or newer executable is available. Built-in ZIP and libarchive verification, including the mandatory readback for eligible source removal, continues when this optional check is unavailable.
