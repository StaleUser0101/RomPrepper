# Dependencies and redistribution

RomPrepper requires Python 3.11+ and PySide6 6.8+ with Qt 6. The compatibility floor in project metadata is independent of the security requirements for a release. ZIP support uses Python's standard library. libarchive is needed for 7z extraction. 7-Zip is an optional archive integrity checker. CHD and ISO conversion use chdman and bchunk respectively.

## Release dependency selection

Use supported builds with distribution security updates. Match advisories to the exact package revision and its documented backports. Test the resulting runtime and optional capabilities before announcing a target as supported.

| Delivery | Dependency policy |
| --- | --- |
| Arch native | Use maintained Arch packages for Python, PySide6/Qt, and installed feature dependencies. Verify package revisions and optional features in a clean environment. |
| Debian native | Use supported packages and security revisions accepted for the target release. If the supported packages cannot satisfy the functional and security requirements, defer that target or obtain approval for an alternative dependency strategy. |
| Generic Linux tar.gz | Keep system runtimes and native tools external. If PySide6 is provisioned from upstream wheels, verify the exact wheel and bundled Qt build. Use Qt 6.12.1 or later patched maintenance releases for an upstream 6.12 runtime. |
| Quick installer | Select the exact verified artifact for the distribution and require the same dependency policy. Preserve an inspection path and verify the artifact checksum. |

The application directly uses Qt Core, Gui and Widgets. Its bundled PNG is decoded by Qt Gui. It does not call Qt Multimedia WAV playback or decoding, Qt Quick VectorImage, QDom or QXmlSimpleReader, or Qt Network HTTP APIs. ISO WAV verification uses Python, which limits direct exposure to the reviewed Qt Multimedia advisory. Qt modules and desktop plugins can still be loaded by the runtime. Check the distro tracker for open Qt Core advisories such as the CBOR parsing issues, even though RomPrepper settings and report inputs are JSON. The local Qt 6.12.0 test result is functional evidence. Verify the release candidate with patched dependencies. [Qt security advisories](https://www.qt.io/security-advisories) · [Qt 6.12.1 release](https://www.qt.io/blog/qt-6.12.1-released) · [Debian Qt Base tracker](https://security-tracker.debian.org/tracker/source-package/qt6-base)

Prefer the current supported libarchive security release or documented distro equivalent for the 7z reader. Arch's libarchive 3.8.11-2 incorporates the upstream 3.8.11 security release. For optional 7-Zip, use a maintained build with fixes through upstream 26.06 or documented equivalent coverage. Later fixes may be needed. Read-only archive testing still exposes decoder code. The locally audited 26.04 predates later upstream security fixes. [Libarchive releases](https://github.com/libarchive/libarchive/releases) · [Debian libarchive tracker](https://security-tracker.debian.org/tracker/source-package/libarchive) · [7-Zip changelog](https://www.7-zip.org/history.txt)

Locally verified conversion tools were chdman 0.289 and bchunk 1.2.2. Use maintained distributor builds and verify the specific tool and capabilities on the target. MAME advisories can cover packages containing tools, and advisory coverage for bchunk is limited. Confirm the exact package risk at release review. [MAME distro advisory example](https://ubuntu.com/security/notices/USN-7913-1) · [bchunk upstream](https://github.com/hessu/bchunk)

## Notices

RomPrepper's MIT notice applies to the project. This source tree does not redistribute the dependency binaries. Python, Qt/PySide6 and each optional native dependency retain their own terms. Distribution packages that rely on external dependencies should identify them. A future artifact bundling any dependency would require a separate component and license inventory with applicable license texts, attribution, source or relinking obligations where required, and verification of notices against that artifact. [Python license](https://docs.python.org/3/license.html) · [Qt for Python licenses](https://doc.qt.io/qtforpython-6/licenses.html) · [Libarchive notices](https://github.com/libarchive/libarchive/blob/master/COPYING) · [7-Zip license](https://www.7-zip.org/license.txt) · [MAME license](https://github.com/mamedev/mame/blob/master/COPYING) · [bchunk upstream license](https://github.com/hessu/bchunk)

## Release candidate package revisions

The Arch candidate passed dependency-resolved installation, offscreen launch, upgrade and removal in a disposable Arch root. Installed revisions included Python 3.14.10-1, Qt Base, PySide6 and Qt Wayland 6.12.1-1, libarchive 3.8.11-2, 7-Zip 26.06-1, mame-tools 0.289-1 and bchunk 1.2.2-8. The installed dependency display and a synthetic 7z extraction passed. Live desktop integration remains pending. [Arch Qt Base](https://archlinux.org/packages/extra/x86_64/qt6-base/) · [Arch PySide6](https://archlinux.org/packages/extra/x86_64/pyside6/) · [Arch libarchive](https://archlinux.org/packages/core/x86_64/libarchive/) · [Arch 7-Zip](https://archlinux.org/packages/extra/x86_64/7zip/)

Debian 13 lists PySide6 QtWidgets 6.8.2.1-4. Debian still tracks open issues in Qt Base 6.8.2+dfsg-9+deb13u2, libarchive 3.7.4-4+deb13u1 and optional 7-Zip 25.01+dfsg-1~deb13u2. The security gate and native lifecycle checks remain open pending patched packages or an approved dependency strategy. [Debian QtWidgets](https://packages.debian.org/trixie/python3-pyside6.qtwidgets) · [Debian Qt Base tracker](https://security-tracker.debian.org/tracker/source-package/qt6-base) · [Debian libarchive tracker](https://security-tracker.debian.org/tracker/source-package/libarchive) · [Debian 7-Zip tracker](https://security-tracker.debian.org/tracker/source-package/7zip)
