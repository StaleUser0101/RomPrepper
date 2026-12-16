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
archive() {
    local root=$1
    shift
    tar --sort=name --mtime="@$epoch" --owner=0 --group=0 --numeric-owner --format=gnu -C "$root" -cf - "$@"
}
archive "$tmp/payload/usr" bin lib share | gzip -n > "$out/romprepper-$version-linux-x86_64.tar.gz"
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
mkdir "$tmp/arch"
payload="romprepper-$version-linux-x86_64.tar.gz"
cp "$out/$payload" assets/romprepper.svg.tpl packaging/romprepper.install "$tmp/arch/"
sed -e "s/@VERSION@/$archversion/" -e "s/@ARCHIVE@/$payload/" \
    -e "s/@PAYLOAD_HASH@/$(sha256sum "$out/$payload" | cut -d' ' -f1)/" \
    -e "s/@ICON_HASH@/$(sha256sum assets/romprepper.svg.tpl | cut -d' ' -f1)/" \
    packaging/PKGBUILD.in > "$tmp/arch/PKGBUILD"
(cd "$tmp/arch" && extra-x86_64-build)
cp "$tmp/arch/romprepper-$archversion-1-any.pkg.tar.zst" "$out/"
(cd "$out" && sha256sum -- *.deb *.pkg.tar.zst *.tar.gz install.sh > SHA256SUMS.txt && sha256sum -c SHA256SUMS.txt)
