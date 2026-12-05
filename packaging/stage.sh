#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
prefix=${1:?Provide an absolute staging prefix}
[[ $prefix = /* && -d $prefix && -z $(ls -A -- "$prefix") ]] || {
    echo 'Use an empty absolute staging prefix.' >&2; exit 1;
}
install -d "$prefix/bin" "$prefix/lib/romprepper/romprepper" "$prefix/share/doc/romprepper"
while IFS= read -r -d '' path; do
    case $path in
        *.py|src/romprepper/rp.png|src/romprepper/default-systems.json)
            [[ -f $path && ! -L $path ]]
            install -Dm644 "$path" "$prefix/lib/romprepper/${path#src/}" ;;
    esac
done < <(git ls-files -z -- src/romprepper)
install -Dm755 packaging/romprepper "$prefix/bin/romprepper"
install -Dm644 packaging/romprepper.desktop "$prefix/share/applications/romprepper.desktop"
install -Dm644 LICENSE "$prefix/share/licenses/romprepper/LICENSE"
install -m644 README.md CHANGELOG.md DEPENDENCIES.md "$prefix/share/doc/romprepper/"
for size in 32 48 64 128 256 512; do
    icon="$prefix/share/icons/hicolor/${size}x${size}/apps/romprepper.png"
    install -d "$(dirname -- "$icon")"
    magick src/romprepper/rp.png -resize "${size}x${size}" -strip -define png:exclude-chunks=all "$icon"
done
PYTHONDONTWRITEBYTECODE=1 "$prefix/bin/romprepper" --version > "$prefix/share/doc/romprepper/VERSION"
