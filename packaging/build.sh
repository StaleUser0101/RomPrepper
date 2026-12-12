#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
out=${1:?Provide an absolute output directory outside the checkout}
[[ $# == 1 ]]
[[ $out = /* && $(realpath -m -- "$out") != "$PWD" && $(realpath -m -- "$out") != "$PWD/"* ]]
mkdir -- "$out"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
export LC_ALL=C TZ=UTC
epoch=${SOURCE_DATE_EPOCH:-$(git log -1 --format=%ct)}
mkdir -p "$tmp/payload/usr"
bash packaging/stage.sh "$tmp/payload/usr"
version=$(sed 's/^RomPrepper //' "$tmp/payload/usr/share/doc/romprepper/VERSION")
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]]
archversion=${version/-rc./rc}
bytes=$(du -sb "$tmp/payload/usr" | cut -f1)
archive() {
    local root=$1
    shift
    tar --sort=name --mtime="@$epoch" --owner=0 --group=0 --numeric-owner --format=gnu -C "$root" -cf - "$@"
}
archive "$tmp/payload/usr" bin lib share | gzip -n > "$out/romprepper-$version-linux-x86_64.tar.gz"
cat > "$tmp/payload/.PKGINFO" <<INFO
pkgname = romprepper
pkgbase = romprepper
pkgver = $archversion-1
pkgdesc = Desktop tools for preparing local ROM collections
builddate = $epoch
packager = StaleUser0101
size = $bytes
arch = any
license = MIT
depend = python>=3.11
depend = pyside6>=6.12.1
depend = qt6-base>=6.12.1
depend = hicolor-icon-theme
optdepend = libarchive: 7z extraction
optdepend = 7zip: supplemental archive verification
optdepend = mame-tools: CHD conversion
optdepend = bchunk: ISO conversion
INFO
find "$tmp/payload" -exec touch -hd "@$epoch" {} +
(cd "$tmp/payload" && bsdtar -cf - --format=mtree --options='!all,type,uid,gid,mode,time,size,md5,sha256,link' --uid 0 --gid 0 .PKGINFO usr) | gzip -n > "$tmp/payload/.MTREE"
archive "$tmp/payload" .PKGINFO .MTREE usr | zstd -q > "$out/romprepper-$archversion-1-any.pkg.tar.zst"
install -m755 install.sh "$out/install.sh"
mkdir -- "$tmp/deb"
cat > "$tmp/deb/control" <<CONTROL
Package: romprepper
Version: ${version/-rc./~rc}-1
Architecture: all
Maintainer: StaleUser0101 <361301097+StaleUser0101@users.noreply.github.com>
Depends: python3 (>= 3.11), python3-pyside6.qtwidgets (>= 6.8), hicolor-icon-theme
Recommends: libarchive13t64, qt6-wayland
Suggests: mame-tools, bchunk
Section: utils
Priority: optional
Description: Desktop tools for preparing local ROM collections
 Extract, transfer, list, convert, and organize local game files.
CONTROL
install -Dm644 LICENSE "$tmp/payload/usr/share/doc/romprepper/copyright"
archive "$tmp/deb" ./control | gzip -n > "$tmp/control.tar.gz"
archive "$tmp/payload" ./usr | gzip -n > "$tmp/data.tar.gz"
printf '2.0\n' > "$tmp/debian-binary"
deb="romprepper_${version/-rc./~rc}-1_all.deb"
(cd "$tmp" && ar crD "$out/$deb" debian-binary control.tar.gz data.tar.gz)
(cd "$out" && sha256sum -- *.deb *.pkg.tar.zst *.tar.gz install.sh > SHA256SUMS.txt && sha256sum -c SHA256SUMS.txt)
