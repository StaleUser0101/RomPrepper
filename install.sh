#!/usr/bin/env bash
# Keep the entry point last so an incomplete download cannot start installation.
set -euo pipefail

fail() { printf 'RomPrepper: %s\n' "$*" >&2; exit 1; }

generic() {
    python3 -I - "$@" <<'PY'
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

action, version, artifact = sys.argv[1:]
home = Path.home()
data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
if not data.is_absolute():
    data = home / ".local/share"
root = data / "romprepper-install"
current = root / "current"
paths = {
    home / ".local/bin/romprepper": current / "bin/romprepper",
    data / "applications/romprepper.desktop": current / "share/applications/romprepper.desktop",
}
for size in (32, 48, 64, 128, 256, 512):
    name = f"icons/hicolor/{size}x{size}/apps/romprepper.png"
    paths[data / name] = current / "share" / name

marker = root / "owner"
owner = "RomPrepper generic installation v1\n"

def exists(path):
    return os.path.lexists(path)

def owned_link(link, target):
    return link.is_symlink() and link.readlink() == target

def run():
    if root.is_symlink() or (exists(root) and not root.is_dir()):
        raise ValueError("Installation directory is not a regular directory.")
    if not root.exists():
        if action == "remove":
            return
        for link in paths:
            if exists(link):
                raise ValueError(f"Existing installation entry: {link}")
        root.mkdir(parents=True, mode=0o700)
        with marker.open("x") as stream:
            stream.write(owner)
    if marker.is_symlink() or not marker.is_file() or marker.read_text() != owner:
        raise ValueError("Installation directory is not managed by RomPrepper.")
    lock = os.open(root / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for link, target in paths.items():
            if exists(link) and not owned_link(link, target):
                raise ValueError(f"Existing installation entry: {link}")
        if exists(current) and (not current.is_symlink() or
                                current.readlink().parent != root or
                                not current.readlink().name.startswith("release-")):
            raise ValueError("Unexpected current installation link.")
        if action == "remove":
            for link, target in paths.items():
                if owned_link(link, target):
                    link.unlink()
            if current.is_symlink():
                release = current.readlink()
                current.unlink()
                if release.is_dir() and not release.is_symlink():
                    shutil.rmtree(release)
            return

        previous = current.readlink() if current.is_symlink() else None
        version_file = current / "share/doc/romprepper/VERSION"
        if (version_file.is_file() and version_file.read_text().strip() == f"RomPrepper {version}"
                and all(owned_link(link, target) for link, target in paths.items())):
            print(f"RomPrepper {version} is already installed.")
            return

        release = Path(tempfile.mkdtemp(prefix="release-", dir=root))
        created = []
        next_link = release / ".current"
        try:
            with tarfile.open(artifact, "r:gz") as archive:
                seen = set()
                for item in archive:
                    name = Path(item.name)
                    if (name.is_absolute() or ".." in name.parts or not name.parts
                            or name.parts[0] not in {"bin", "lib", "share"}
                            or name in seen or not (item.isfile() or item.isdir())):
                        raise ValueError("Unexpected archive member.")
                    seen.add(name)
                    output = release / name
                    if item.isdir():
                        output.mkdir(parents=True, exist_ok=True)
                    else:
                        output.parent.mkdir(parents=True, exist_ok=True)
                        with archive.extractfile(item) as source, output.open("xb") as dest:
                            shutil.copyfileobj(source, dest)
                        output.chmod(0o755 if name == Path("bin/romprepper") else 0o644)
            for target in paths.values():
                if not (release / target.relative_to(current)).is_file():
                    raise ValueError("Archive is missing a launcher or icon.")
            if (release / "share/doc/romprepper/VERSION").read_text().strip() != f"RomPrepper {version}":
                raise ValueError("Archive version mismatch.")
            for link, target in paths.items():
                link.parent.mkdir(parents=True, exist_ok=True)
                if not exists(link):
                    link.symlink_to(target)
                    created.append(link)
            next_link.symlink_to(release)
            next_link.replace(current)
        except BaseException:
            for link in created:
                if owned_link(link, paths[link]):
                    link.unlink()
            shutil.rmtree(release)
            raise
        if previous is not None and previous.is_dir() and not previous.is_symlink():
            shutil.rmtree(previous)
        print(f"Installed RomPrepper {version} in {root}.")
    finally:
        os.close(lock)

try:
    run()
except (OSError, ValueError, tarfile.TarError) as error:
    sys.exit(f"RomPrepper: {error}")
PY
}

check_generic_runtime() {
    python3 -I - <<'PYTHON'
import ctypes
import re
import shutil
import subprocess
import sys

def version_at_least(value, minimum):
    return re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", value) and tuple(
        map(int, value.split("."))
    ) >= minimum

try:
    from PySide6 import QtWidgets, __version__
    from PySide6.QtCore import qVersion
except ImportError:
    sys.exit("RomPrepper: Install a supported Python 3.11+ and patched PySide6/Qt runtime first.")

if sys.version_info < (3, 11) or not all(
    version_at_least(value, (6, 12, 1)) and value.startswith("6.")
    for value in (__version__, qVersion())
):
    sys.exit("RomPrepper: Generic installation requires Python 3.11+ and PySide6/Qt 6.12.1 or newer within Qt 6.")

try:
    archive = ctypes.CDLL("libarchive.so.13")
except OSError:
    archive = None
if archive is not None and archive.archive_version_number() < 3008011:
    sys.exit("RomPrepper: Update libarchive to 3.8.11 or newer before installing.")

for name in ("7zz", "7z", "7za"):
    executable = shutil.which(name)
    if executable is None:
        continue
    try:
        banner = subprocess.check_output([executable, "i"], timeout=2, text=True, errors="replace")
    except (OSError, subprocess.SubprocessError):
        sys.exit(f"RomPrepper: Could not verify the version of {name}.")
    match = re.search(r"(?im)^\s*7-Zip(?:\s+\([^)]*\))?\s+(\d+(?:\.\d+)+)", banner)
    if match is None or not version_at_least(match[1], (26, 6)):
        sys.exit(f"RomPrepper: Update {name} to 7-Zip 26.06 or newer before installing.")
PYTHON
}

main() {
    local version=2.0.4
    local method=auto check=0 source= native_version asset digest id="" like=""
    [[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || fail 'Requires Linux x86-64.'
    [[ $(id -u) != 0 ]] || fail 'Run as the regular desktop user.'
    if [[ ${1:-} == --uninstall ]]; then
        [[ $# == 1 ]] || fail 'Use --uninstall alone for a generic installation.'
        generic remove "$version" ""
        return
    fi
    while (($#)); do
        case $1 in
            --check) check=1 ;;
            --generic) method=generic ;;
            --help) echo 'Usage: install.sh [--check] [--generic] RELEASE_DIRECTORY_OR_HTTPS_URL | --uninstall'; return ;;
            -*) fail "Unknown option: $1" ;;
            *) [[ -z $source ]] || fail 'Give one release directory or HTTPS base URL.'; source=$1 ;;
        esac
        shift
    done
    [[ -n $source ]] || fail 'Provide a release directory or HTTPS base URL.'
    read -r id like < <(python3 -I - <<'PYTHON'
from pathlib import Path
import shlex

data = {}
for line in Path("/etc/os-release").read_text().splitlines():
    key, sep, raw = line.partition("=")
    if sep and key in {"ID", "ID_LIKE"}:
        data[key] = " ".join(shlex.split(raw))
print(data["ID"], data.get("ID_LIKE", ""))
PYTHON
) || fail 'Could not identify the distribution.'
    [[ -n $id ]] || fail 'Could not identify the distribution.'
    case " $id $like " in
        *" debian "*|*" ubuntu "*|*" linuxmint "*)
            if ((!check)); then
                fail 'Installation on Debian-family systems is deferred pending dependency security verification.'
            fi ;;
    esac
    if [[ $method == auto ]]; then
        case " $id $like " in
            *" arch "*) method=arch ;;
            *) method=generic ;;
        esac
    fi
    case $method in
        arch) native_version=${version/-rc./rc}-1; asset="romprepper-$native_version-any.pkg.tar.zst" ;;
        generic) asset="romprepper-$version-linux-x86_64.tar.gz" ;;
    esac
    scratch=$(mktemp -d)
    trap 'rm -rf -- "$scratch"' EXIT
    fetch() {
        if [[ -d $source ]]; then
            cp -- "$source/$1" "$scratch/$1"
        elif [[ $source == https://* ]]; then
            curl --disable --proto '=https' --proto-redir '=https' --location --fail --silent --show-error \
                --connect-timeout 15 --max-time 180 --output "$scratch/$1" "${source%/}/$1"
        else
            fail 'Expected an existing release directory or HTTPS URL.'
        fi
    }
    fetch SHA256SUMS.txt
    fetch "$asset"
    digest=$(python3 -I - "$scratch/SHA256SUMS.txt" "$asset" <<'PY'
import re, sys
from pathlib import Path
matches = [m[1] for line in Path(sys.argv[1]).read_text(encoding="ascii").splitlines()
           if (m := re.fullmatch(r"([a-fA-F0-9]{64}) [ *]" + re.escape(sys.argv[2]), line))]
if len(matches) != 1:
    sys.exit("Expected exactly one checksum for the selected artifact.")
print(matches[0])
PY
)
    (cd "$scratch" && printf '%s  %s\n' "$digest" "$asset" | sha256sum -c -) || fail 'Checksum verification failed.'
    if ((!check)); then
        local installed
        case $method in
            arch)
                installed=$(pacman -Q romprepper 2>/dev/null || :)
                if [[ $installed == "romprepper $native_version" ]]; then
                    echo "RomPrepper $version is already installed."
                else
                    sudo pacman -U -- "$scratch/$asset"
                fi ;;
            generic)
                check_generic_runtime
                generic install "$version" "$scratch/$asset" ;;
        esac
    fi
}

main "$@"
