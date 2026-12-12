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
import re
import sys
import tarfile
import tempfile

action, version, artifact, runtime, digest = sys.argv[1:]
home = Path.home()
data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
if not data.is_absolute():
    data = home / ".local/share"
root = data / "romprepper-install"
current = root / "current"
command = home / ".local/bin/romprepper"
paths = {
    command: current / "bin/romprepper",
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

def install_qt(release):
    requirements = release / "qt-requirements.txt"
    requirements.write_text(
        "PySide6-Essentials==6.12.1 --hash=sha256:a00502f8690532b30eb5a40fc2b9268cb43448c668030812f29b542c09f5cec2\n"
        "shiboken6==6.12.1 --hash=sha256:d03e14ac31e1c14929ac3962120000165a14d87ffef518c6b06457786c1b6f03\n",
        encoding="ascii",
    )
    subprocess.run([sys.executable, "-I", "-m", "venv", str(release / "runtime")], check=True)
    python = release / "runtime/bin/python"
    pip_env = {key: value for key, value in os.environ.items() if not key.startswith("PIP_")}
    pip_env["PIP_CONFIG_FILE"] = os.devnull
    subprocess.run([python, "-I", "-m", "pip", "--disable-pip-version-check", "--no-input", "install",
                    "--index-url", "https://pypi.org/simple", "--only-binary=:all:", "--no-deps",
                    "--no-cache-dir", "--require-hashes", "-r", requirements], env=pip_env, check=True)
    subprocess.run([python, "-I", "-c", "from PySide6 import QtWidgets; from shiboken6 import Shiboken"],
                   check=True)
    launcher = release / "bin/romprepper"
    launcher.rename(launcher.with_suffix(".py"))
    launcher.write_text(
        '#!/bin/sh\n'
        'launcher=$(realpath -- "$0") || exit 1\n'
        'bin=${launcher%/*}\n'
        'exec "$bin/../runtime/bin/python" -I "$bin/romprepper.py" "$@"\n'
    )
    launcher.chmod(0o755)

    # The desktop session may have started before ~/.local/bin existed.
    desktop = release / "share/applications/romprepper.desktop"
    text = desktop.read_text(encoding="utf-8")
    if "\nExec=romprepper\n" not in text or any(ord(c) < 32 for c in str(command)):
        raise ValueError("Cannot register the desktop launcher.")
    argument = re.sub(r'([\\`"$])', r'\\\1', str(command)).replace("%", "%%")
    argument = argument.replace("\\", "\\\\")
    desktop.write_text(text.replace("\nExec=romprepper\n", f'\nExec="{argument}"\n'), encoding="utf-8")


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
        installed_digest = current / "archive-sha256"
        if (version_file.is_file() and version_file.read_text().strip() == f"RomPrepper {version}"
                and installed_digest.is_file() and not installed_digest.is_symlink()
                and installed_digest.read_text(encoding="ascii").strip() == digest
                and (current / "runtime").is_dir() == (runtime == "isolated")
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
            if runtime == "isolated":
                install_qt(release)
            (release / "archive-sha256").write_text(digest + "\n", encoding="ascii")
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
except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
    sys.exit(f"RomPrepper: {error}")
PY
}

check_generic_runtime() {
    python3 -I - "$1" <<'PYTHON'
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

if not version_at_least(sys.argv[1], (2, 2, 1)):
    try:
        archive = ctypes.CDLL("libarchive.so.13")
    except OSError:
        archive = None
    if archive is not None and archive.archive_version_number() < 3008011:
        sys.exit("RomPrepper: Update libarchive to 3.8.11 or newer before installing.")

if not version_at_least(sys.argv[1], (2, 2, 1)):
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
        if ! pacman -T "python>=3.11" "pyside6>=6.12.1" "qt6-base>=6.12.1" hicolor-icon-theme; then
            pacman -S --needed -- python pyside6 qt6-base hicolor-icon-theme
        fi
        pacman -U -- "$scratch/$2"
    ' romprepper-install "$1" "$2" "$3" "$4"
}

debian_package_identity() {
    dpkg-deb --show --showformat='${Package} ${Version} ${Architecture}' -- "$1"
}

install_debian() {
    sudo -- /usr/bin/bash -c '
        set -euo pipefail
        export PATH=/usr/sbin:/usr/bin:/sbin:/bin
        scratch=$(mktemp -d /tmp/romprepper-install.XXXXXXXX)
        trap "rm -rf -- \"$scratch\"" EXIT
        chmod 755 "$scratch"
        install -m644 -- "$1" "$scratch/$2"
        (cd "$scratch" && printf "%s  %s\n" "$3" "$2" | sha256sum -c -)
        [[ $(dpkg-deb --show --showformat="\${Package} \${Version} \${Architecture}" -- "$scratch/$2") == "romprepper $4 all" ]]
        current=$(dpkg-query -W -f="\${Version}" romprepper 2>/dev/null || :)
        if [[ -n $current ]] && dpkg --compare-versions "$current" gt "$4"; then
            echo "RomPrepper: refusing to downgrade." >&2
            exit 1
        fi
        apt-get --no-remove install -- "$scratch/$2"
    ' romprepper-install "$1" "$2" "$3" "$4"
}

mint_dependencies() {
    local package
    local -a missing=()
    for package in ca-certificates python3-venv hicolor-icon-theme libarchive13t64 \
        libegl1 libgl1 libglib2.0-0t64 libdbus-1-3 libfontconfig1 libxkbcommon-x11-0 \
        libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 \
        libxcb-render-util0 libxcb-shape0 libxcb-xkb1; do
        if [[ $(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || :) != installed ]]; then
            missing+=("$package")
        fi
    done
    ((${#missing[@]})) || return 0
    printf 'RomPrepper will use APT to install these missing system packages and their dependencies:\n  %s\n' "${missing[*]}"
    if ! apt-get --simulate --no-remove install -- "${missing[@]}"; then
        printf 'RomPrepper will ask to refresh package lists and retry dependency resolution.\n'
        sudo -- /usr/bin/apt-get update </dev/tty
        apt-get --simulate --no-remove install -- "${missing[@]}" ||
            fail 'Could not resolve the required packages from the configured APT repositories.'
    fi
    sudo -- /usr/bin/apt-get --no-remove install -- "${missing[@]}" </dev/tty
}

remove_installation() {
    local method=$1 generic_root=$2
    if [[ -L $generic_root ]]; then
        generic remove "" "" system ""
        return
    fi
    case $method in
        arch)
            if pacman -Q romprepper >/dev/null 2>&1; then
                printf 'RomPrepper will ask pacman to remove the installed package.\n'
                sudo -- /usr/bin/pacman -R -- romprepper </dev/tty
            fi ;;
        deb)
            if [[ $(dpkg-query -W -f='${db:Status-Status}' romprepper 2>/dev/null || :) == installed ]]; then
                printf 'RomPrepper will ask APT to remove the installed package.\n'
                sudo -- /usr/bin/apt-get remove -- romprepper </dev/tty
            fi ;;
    esac
}

os_value() {
    local name=$1 value
    value=$(sed -n "s/^${name}=//p" /etc/os-release)
    case $value in
        \"*\") value=${value:1:-1} ;;
        \'*\') value=${value:1:-1} ;;
    esac
    printf '%s' "$value"
}

main() {
    local method=auto check=0 source= native_version asset digest version installed terminal id="" os_version="" like="" runtime=system remove=0 mint_alias=0
    local official=https://github.com/StaleUser0101/RomPrepper
    local stable='(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
    [[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || fail 'Requires Linux x86-64.'
    [[ $(id -u) != 0 ]] || fail 'Run as the regular desktop user.'
    if [[ ${1:-} == --uninstall ]]; then
        [[ $# == 1 ]] || fail 'Use --uninstall by itself.'
        remove=1
        shift
    fi
    while (($#)); do
        case $1 in
            --check) check=1 ;;
            --generic) method=generic ;;
            --mint-runtime) mint_alias=1 ;;
            --help) echo 'Usage: install.sh [--check] [--generic] [RELEASE_DIRECTORY] | --uninstall'; return ;;
            -*) fail "Unknown option: $1" ;;
            *) [[ -z $source && -d $1 ]] || fail 'Give one existing local release directory.'; source=$1 ;;
        esac
        shift
    done
    id=$(os_value ID)
    os_version=$(os_value VERSION_ID)
    like=$(os_value ID_LIKE)
    [[ -n $id ]] || fail 'Could not identify the distribution.'
    local data=${XDG_DATA_HOME:-$HOME/.local/share}
    [[ $data == /* ]] || data=$HOME/.local/share
    local generic_root=$data/romprepper-install/current

    case "$id:$os_version" in
        debian:13|ubuntu:26.04)
            [[ $method != auto ]] || method=deb ;;
        linuxmint:22.3)
            method=generic
            runtime=isolated ;;
        *)
            case " $id $like " in
                *" debian "*|*" ubuntu "*|*" linuxmint "*)
                    if ((!check && !remove)); then
                        fail 'This Debian-family release has no verified installation route.'
                    fi ;;
            esac ;;
    esac
    (( !mint_alias )) || [[ $runtime == isolated ]] || fail '--mint-runtime requires Linux Mint 22.3.'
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
    if ((remove)); then
        remove_installation "$method" "$generic_root"
        return
    fi
    if ((!check)); then
        if [[ $method != generic && -L $generic_root ]]; then
            fail 'A generic installation already exists. Uninstall it explicitly before switching to a native package.'
        fi
        if [[ $method == generic ]] && command -v pacman >/dev/null && pacman -Q romprepper >/dev/null 2>&1; then
            fail 'A native installation already exists. Uninstall it explicitly before switching to generic.'
        fi
        if [[ $method == generic ]] && command -v dpkg-query >/dev/null &&
                [[ $(dpkg-query -W -f='${db:Status-Status}' romprepper 2>/dev/null || :) == installed ]]; then
            fail 'A native installation already exists. Uninstall it explicitly before switching to generic.'
        fi
    fi

    scratch=$(mktemp -d)
    trap "$(printf 'rm -rf -- %q' "$scratch")" EXIT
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
        version=$(sed -nE 's/^[a-fA-F0-9]{64} [ *]romprepper-([0-9]+\.[0-9]+\.[0-9]+)-linux-x86_64\.tar\.gz$/\1/p' "$scratch/SHA256SUMS.txt")
        [[ $version =~ ^$stable$ ]] || fail 'Expected a stable release version.'
    fi
    if [[ $runtime == isolated ]] &&
            ! dpkg --compare-versions "$version" ge 2.2.1; then
        fail 'The isolated Qt runtime requires RomPrepper 2.2.1 or later.'
    fi
    if ((!check)) && [[ $method == generic && $runtime == system ]]; then
        check_generic_runtime "$version"
    fi
    native_version=$version-1
    case $method in
        deb) asset="romprepper_${native_version}_all.deb" ;;
        arch) asset="romprepper-$native_version-any.pkg.tar.zst" ;;
        generic) asset="romprepper-$version-linux-x86_64.tar.gz" ;;
    esac
    fetch "$asset"
    digest=$(awk -v artifact="$asset" '
        substr($0, 65, 1) == " " && substr($0, 66, 1) ~ /[ *]/ && substr($0, 67) == artifact {
            print substr($0, 1, 64)
        }
    ' "$scratch/SHA256SUMS.txt")
    [[ $digest =~ ^[a-fA-F0-9]{64}$ ]] || fail 'Expected one SHA-256 checksum for the selected artifact.'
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
                    printf 'RomPrepper will ask pacman to install the package and any missing runtime dependencies.\n'
                    install_arch "$scratch/$asset" "$asset" "$digest" "$native_version" </dev/tty
                fi
            fi ;;
        deb)
            [[ $(debian_package_identity "$scratch/$asset") == "romprepper $native_version all" ]] ||
                fail 'Debian package name, version, or architecture mismatch.'
            if ((!check)); then
                installed=$(dpkg-query -W -f='${db:Status-Status} ${Version}' romprepper 2>/dev/null || :)
                if [[ $installed == "installed $native_version" ]]; then
                    echo "RomPrepper $version is already installed."
                else
                    printf 'RomPrepper will ask APT to install the package and its dependencies.\n'
                    if ! apt-get --simulate --no-remove install -- "$scratch/$asset"; then
                        printf 'RomPrepper will ask to refresh package lists and retry dependency resolution.\n'
                        sudo -- /usr/bin/apt-get update </dev/tty
                        apt-get --simulate --no-remove install -- "$scratch/$asset" ||
                            fail 'Could not resolve dependencies from the configured APT repositories.'
                    fi
                    install_debian "$scratch/$asset" "$asset" "$digest" "$native_version" </dev/tty
                fi
            fi ;;
        generic)
            if ((!check)); then
                if [[ $runtime == isolated ]]; then
                    printf 'RomPrepper uses a private Qt runtime with hash-verified PySide6 and Shiboken wheels from PyPI.\n'
                    mint_dependencies
                fi
                generic install "$version" "$scratch/$asset" "$runtime" "$digest"
            fi ;;
    esac
}

main "$@"
