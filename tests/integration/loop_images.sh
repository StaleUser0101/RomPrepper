#!/usr/bin/env bash
# Run from an interactive terminal after authenticating sudo there.
set -euo pipefail
umask 077

owned_image() {
    [[ -f $image && ! -L $image && -O $image &&
        $(realpath -e -- "$image") == "$root/test.img" &&
        $(stat -c '%Hd:%Ld %i' -- "$image") == "$image_identity" ]]
}

loop_matches() {
    local details
    owned_image && [[ $loop =~ ^/dev/loop[0-9]+$ && -b $loop ]] || return 1
    details=$(sudo -n losetup --list --noheadings --raw \
        --output BACK-FILE,BACK-INO,MAJ:MIN -- "$loop") || return 1
    [[ $details == "$image ${image_identity##* } $loop_identity" ]]
}

mount_matches() {
    local current
    current=$(findmnt -rn --mountpoint "${1:-$target}" --output MAJ:MIN,FSTYPE) || return 1
    [[ $current == "$loop_identity $filesystem" ]]
}

owned_mounts() {
    local all
    all=$(findmnt --kernel --raw --noheadings --output MAJ:MIN,FSTYPE,TARGET) || return 1
    awk -v id="$loop_identity" '$1 == id {print}' <<< "$all"
}

unmount_owned() {
    local mounts identity type encoded path
    mounts=$(owned_mounts) || return 1
    [[ -n $mounts ]] || return 0
    while read -r identity type encoded; do
        [[ $identity == "$loop_identity" && $type == "$filesystem" && -n $encoded ]] || return 1
        # findmnt --raw hex-escapes unsafe characters in mount paths.
        printf -v path '%b' "$encoded"
        [[ $path == /* ]] && loop_matches && mount_matches "$path" || return 1
        sudo -n umount -- "$path" || return 1
        printf 'Unmounted %s\n' "$path"
    done <<< "$mounts"
    mounts=$(owned_mounts) || return 1
    [[ -z $mounts ]]
}

wait_for_detachment() {
    local backing mounts attempt
    for ((attempt = 0; attempt < 20; attempt++)); do
        backing=$(sudo -n losetup --list --noheadings --output NAME --associated "$image") || return 1
        mounts=$(owned_mounts) || return 1
        [[ -z $backing && -z $mounts ]] && return 0
        if [[ -n $mounts ]]; then
            [[ $backing == "$loop" ]] && unmount_owned || return 1
        fi
        sleep 0.25
    done
    return 1
}

install_automount_rule() {
    local name
    sudo -n mkdir -p -- /run/udev/rules.d || return 1
    name=$(sudo -n mktemp --suffix=.rules /run/udev/rules.d/99-romprepper-loop.XXXXXXXX) || return 1
    rule=$name
    printf 'SUBSYSTEM=="block", KERNEL=="loop[0-9]*", ATTR{loop/backing_file}=="%s", ENV{UDISKS_IGNORE}="1", ENV{UDISKS_AUTO}="0"\n' "$image" |
        sudo -n tee -- "$rule" >/dev/null || return 1
    sudo -n udevadm control --reload || return 1
}

require_unmounted() {
    local status=0
    mountpoint -q -- "$target" || status=$?
    [[ $status == 32 ]]
}

cleanup() {
    local code=$?
    trap - EXIT
    trap '' INT HUP TERM
    if ! cleanup_resources; then
        printf 'Cleanup stopped. Inspect image %s, mount %s, loop %s and rule %s.\n' \
            "$image" "$target" "${loop:-unknown}" "${rule:-none}" >&2
        exit 1
    fi
    exit "$code"
}

cleanup_resources() {
    local backing
    if [[ -n $loop ]]; then
        if [[ -z $loop_identity ]] || ! unmount_owned || ! require_unmounted; then
            return 1
        fi
        owned_image || return 1
        backing=$(sudo -n losetup --list --noheadings --output NAME --associated "$image") || return 1
        if [[ -n $backing ]]; then
            # Detach may return before the kernel has released the backing file.
            [[ $backing == "$loop" ]] && loop_matches && sudo -n losetup --detach -- "$loop" || return 1
            udevadm settle --timeout=5 || :
        fi
        wait_for_detachment || return 1
    elif [[ -d $target ]]; then
        require_unmounted || return 1
    fi
    if [[ -e $image || -L $image ]]; then
        owned_image || return 1
        backing=$(sudo -n losetup --list --noheadings --output NAME --associated "$image") || return 1
        [[ -z $backing ]] || return 1
    fi
    if [[ -n $rule ]]; then
        [[ $rule =~ ^/run/udev/rules\.d/99-romprepper-loop\.[a-zA-Z0-9]+\.rules$ ]] || return 1
        sudo -n rm -- "$rule" && sudo -n udevadm control --reload || return 1
        printf 'Removed temporary udev rule %s\n' "$rule"
    fi
    if [[ -e $image ]]; then
        rm -- "$image" || return 1
    fi
    if [[ -d $target ]]; then
        rmdir -- "$target" || return 1
    fi
    rmdir -- "$root" || return 1
    printf 'Verified removal of test resources under %s\n' "$root"
}

main() {
    if (( EUID == 0 )); then
        echo 'Run as the ordinary development user.' >&2
        exit 1
    fi
    if [[ $# != 1 || ( $1 != vfat && $1 != exfat && $1 != ext4 ) ]]; then
        echo 'Usage: bash tests/integration/loop_images.sh {vfat|exfat|ext4}' >&2
        exit 2
    fi
    filesystem=$1
    project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
    if ! sudo -n -v </dev/null; then
        echo 'Authenticate with sudo -v in this terminal, then rerun this script there.' >&2
        exit 1
    fi

    base=$(realpath -e -- "${TMPDIR:-/tmp}")
    available=$(stat -f --format='%a %S' -- "$base")
    read -r blocks block_size <<< "$available"
    if (( blocks * block_size < 512 * 1024 * 1024 )); then
        echo 'The temporary image directory needs at least 512 MiB available.' >&2
        exit 1
    fi
    if [[ ! $base =~ ^/[a-zA-Z0-9_./-]+$ ]]; then
        echo 'Use a TMPDIR without spaces or special characters for the exact udev path match.' >&2
        exit 1
    fi
    root=$(mktemp -d -- "$base/romprepper-loop.XXXXXXXX")
    image=$root/test.img
    target=$root/mount
    loop=
    loop_identity=
    image_identity=
    rule=
    uid=$(id -u)
    gid=$(id -g)

    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' HUP TERM

    mkdir -- "$target"
    (set -C; : > "$image")
    image_identity=$(stat -c '%Hd:%Ld %i' -- "$image")
    owned_image
    truncate -s 128M -- "$image"
    owned_image
    case $filesystem in
        vfat) mkfs.vfat -F 32 "$image" ;;
        exfat) mkfs.exfat -P none "$image" ;;
        ext4) mkfs.ext4 -q -F "$image" ;;
    esac
    owned_image
    [[ $(realpath -e -- "$target") == "$root/mount" && -O $target ]]
    if ! require_unmounted; then
        echo 'Could not confirm the mountpoint is unused.' >&2
        exit 1
    fi

    # Install the rule before the first event for the formatted loop device.
    install_automount_rule
    loop=$(sudo -n losetup --find --show --nooverlap -- "$image")
    [[ $loop =~ ^/dev/loop[0-9]+$ ]]
    loop_identity=$(cat "/sys/class/block/${loop##*/}/dev")
    loop_matches
    udevadm settle --timeout=10
    properties=$(udevadm info --query=property --name="$loop")
    if ! grep -Fxq 'UDISKS_IGNORE=1' <<< "$properties" || ! grep -Fxq 'UDISKS_AUTO=0' <<< "$properties"; then
        echo 'The loop device did not receive the expected UDisks protection.' >&2
        exit 1
    fi
    mounts=$(owned_mounts)
    [[ -z $mounts ]] && loop_matches || exit 1
    printf 'Image %s, loop %s, mountpoint %s\n' "$image" "$loop" "$target"
    options=nosuid,nodev,noexec
    if [[ $filesystem != ext4 ]]; then
        options+=,uid=$uid,gid=$gid,fmask=0177,dmask=0077
    fi
    require_unmounted
    sudo -n mount -t "$filesystem" -o "$options" -- "$loop" "$target"
    mount_matches
    loop_matches
    if [[ $filesystem == ext4 ]]; then
        # mkfs.ext4 creates this empty directory on the disposable image.
        sudo -n rmdir -- "$target/lost+found"
        sudo -n chown -- "$uid:$gid" "$target"
    fi
    args=(--disposable-destination "$target" --filesystem "$filesystem")
    if [[ -n ${ROMPREPPER_TEST_7ZIP:-} ]]; then
        args+=(--sevenzip "$ROMPREPPER_TEST_7ZIP")
    fi
    cd -- "$project"
    PYTHONPATH=src python tests/integration/native_filesystems.py "${args[@]}"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    main "$@"
fi
