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
import re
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
        if previous is not None:
            if version_file.is_symlink() or not version_file.is_file() or previous.is_symlink():
                raise ValueError("Existing generic installation has no trusted version marker.")
            installed = re.fullmatch(r"RomPrepper ([0-9]+\.[0-9]+\.[0-9]+)", version_file.read_text().strip())
            if installed is None or tuple(map(int, installed[1].split("."))) > tuple(map(int, version.split("."))):
                raise ValueError("Cannot upgrade this generic installation to the selected release.")
        if (version_file.is_file() and version_file.read_text().strip() == f"RomPrepper {version}"
                and all(owned_link(link, target) for link, target in paths.items())):
            print(f"RomPrepper {version} is already installed.")
            return

        release = Path(tempfile.mkdtemp(prefix="release-", dir=root))
        created = []
        next_link = release / ".current"
        try:
            allowed = tuple(map(Path, ("bin", "bin/romprepper", "lib", "lib/romprepper", "share",
                "share/applications", "share/doc", "share/doc/romprepper", "share/icons",
                "share/icons/hicolor", "share/licenses", "share/licenses/romprepper")))
            ancestors = {parent for prefix in allowed for parent in prefix.parents}
            trees = {Path("lib/romprepper"), Path("share/doc/romprepper"), Path("share/icons/hicolor"),
                     Path("share/licenses/romprepper")}
            exact_files = {value.relative_to(current) for value in paths.values()} | {
                Path("share/doc/romprepper/VERSION")}
            with tarfile.open(artifact, "r:gz") as archive:
                seen = set()
                for item in archive:
                    name = Path(item.name)
                    if (item.issparse() or name.is_absolute() or ".." in name.parts or not name.parts
                            or name in seen or not (item.isfile() or item.isdir())
                            or (name not in exact_files and not any(name.is_relative_to(prefix) for prefix in trees)
                                and not (item.isdir() and (name in allowed or name in ancestors)))):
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
            application = release / "lib/romprepper/romprepper/__init__.py"
            expected = f'__version__ = "{version}"'
            if expected not in application.read_text(encoding="utf-8").splitlines():
                raise ValueError("Archive application identity or version mismatch.")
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

# Copy to root-owned storage and check the same bytes pacman will read.
install_arch() {
    sudo -- /usr/bin/bash -c '
        set -euo pipefail
        umask 077
        export PATH=/usr/bin:/bin
        scratch=$(mktemp -d /tmp/romprepper-install.XXXXXXXX)
        trap "rm -rf -- \"$scratch\"" EXIT
        install -m600 -- "$1" "$scratch/$2"
        (cd "$scratch" && printf "%s  %s\n" "$3" "$2" | sha256sum -c -)
        [[ $(pacman -Qp -- "$scratch/$2") == "romprepper $4" ]]
        current=$(pacman -Q romprepper 2>/dev/null || :)
        if [[ -n $current && $(vercmp "${current#romprepper }" "$4") -gt 0 ]]; then
            echo "RomPrepper: refusing to downgrade." >&2
            exit 1
        fi
        pacman -U -- "$scratch/$2"
    ' romprepper-install "$1" "$2" "$3" "$4"
}

main() {
    local method=auto check=0 source= native_version asset digest version installed terminal id="" like=""
    local official=https://github.com/StaleUser0101/RomPrepper
    local stable='(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
    [[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || fail 'Requires Linux x86-64.'
    [[ $(id -u) != 0 ]] || fail 'Run as the regular desktop user.'
    if [[ ${1:-} == --uninstall ]]; then
        [[ $# == 1 ]] || fail 'Use --uninstall alone for a generic installation.'
        generic remove "" ""
        return
    fi
    while (($#)); do
        case $1 in
            --check) check=1 ;;
            --generic) method=generic ;;
            --help) echo 'Usage: install.sh [--check] [--generic] [RELEASE_DIRECTORY] | --uninstall'; return ;;
            -*) fail "Unknown option: $1" ;;
            *) [[ -z $source && -d $1 ]] || fail 'Give one existing local release directory.'; source=$1 ;;
        esac
        shift
    done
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
    local generic_root
    generic_root=$(python3 -I -c '
import os
from pathlib import Path
data = Path(os.environ.get("XDG_DATA_HOME") or "")
print((data if data.is_absolute() else Path.home() / ".local/share") / "romprepper-install/current")
')
    if [[ $method == auto ]]; then
        case " $id $like " in
            *" arch "*)
                if [[ -L $generic_root ]] && ! pacman -Q romprepper >/dev/null 2>&1; then
                    method=generic
                else
                    method=arch
                fi ;;
            *) method=generic ;;
        esac
    fi
    if ((!check)); then
        if [[ $method == arch && -L $generic_root ]]; then
            fail 'A generic installation already exists. Uninstall it explicitly before switching to Arch.'
        fi
        if [[ $method == generic ]] && command -v pacman >/dev/null && pacman -Q romprepper >/dev/null 2>&1; then
            fail 'A native installation already exists. Uninstall it explicitly before switching to generic.'
        fi
        if [[ $method == arch ]]; then
            pacman -T 'python>=3.11' 'pyside6>=6.12.1' 'qt6-base>=6.12.1' hicolor-icon-theme ||
                fail 'Install the required Arch dependencies from your normal repositories first.'
        else
            check_generic_runtime
        fi
    fi

    scratch=$(mktemp -d)
    trap 'rm -rf -- "$scratch"' EXIT
    download() {
        curl --disable --proto '=https' --proto-redir '=https' --location --max-redirs 5 \
            --fail --silent --show-error --connect-timeout 15 --max-time 180 "$@"
    }
    if [[ -z $source ]]; then
        terminal=$(download --output /dev/null --write-out '%{url_effective}' "$official/releases/latest")
        [[ $terminal == "$official/releases/tag/"* ]] || fail 'Unexpected latest release location.'
        version=${terminal#"$official/releases/tag/v"}
        [[ $version =~ ^$stable$ ]] || fail 'Expected a stable release tag from the official repository.'
    fi
    fetch() {
        if [[ -n $source ]]; then
            cp -- "$source/$1" "$scratch/$1"
        else
            local effective
            effective=$(download --output "$scratch/$1" --write-out '%{url_effective}' \
                "$official/releases/download/v$version/$1")
            case $effective in
                "$official/releases/download/v$version/$1"|https://release-assets.githubusercontent.com/*|https://objects.githubusercontent.com/*) ;;
                *) fail 'Unexpected GitHub asset location.' ;;
            esac
        fi
    }
    fetch SHA256SUMS.txt
    if [[ -n $source ]]; then
        version=$(python3 -I - "$scratch/SHA256SUMS.txt" <<'PYVERSION'
import re
import sys
from pathlib import Path

text = Path(sys.argv[1]).read_text(encoding="ascii")
versions = re.findall(r"(?m)^[a-fA-F0-9]{64} [ *]romprepper-([0-9]+\.[0-9]+\.[0-9]+)-linux-x86_64\.tar\.gz$", text)
if len(versions) != 1:
    sys.exit("Expected one stable RomPrepper release in the checksum manifest.")
print(versions[0])
PYVERSION
)
        [[ $version =~ ^$stable$ ]] || fail 'Expected a stable release version.'
    fi
    native_version=$version-1
    case $method in
        arch) asset="romprepper-$native_version-any.pkg.tar.zst" ;;
        generic) asset="romprepper-$version-linux-x86_64.tar.gz" ;;
    esac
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
    case $method in
        arch)
            [[ $(pacman -Qp -- "$scratch/$asset") == "romprepper $native_version" ]] ||
                fail 'Arch package name or version mismatch.'
            if ((!check)); then
                installed=$(pacman -Q romprepper 2>/dev/null || :)
                if [[ $installed == "romprepper $native_version" ]]; then
                    echo "RomPrepper $version is already installed."
                elif [[ -n $installed && $(vercmp "${installed#romprepper }" "$native_version") -gt 0 ]]; then
                    fail 'Refusing to downgrade.'
                else
                    install_arch "$scratch/$asset" "$asset" "$digest" "$native_version" </dev/tty
                fi
            fi ;;
        generic)
            if ((!check)); then
                generic install "$version" "$scratch/$asset"
            fi ;;
    esac
}

main "$@"
