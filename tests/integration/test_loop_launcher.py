"""Unprivileged tests for loop launcher cleanup decisions."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


LAUNCHER = Path(__file__).with_name("loop_images.sh").resolve()

FIXTURE = r"""
source "$1"
root=$2
image=$root/test.img
target=$root/mount
rule=
filesystem=exfat
loop=/dev/loop123
loop_identity=7:123
mkdir "$target"
touch "$image"
image_identity=$(stat -c '%Hd:%Ld %i' -- "$image")
sleep() { :; }
udevadm() { :; }
require_unmounted() { return 0; }
"""


class LauncherTests(unittest.TestCase):
    def shell(self, commands):
        with tempfile.TemporaryDirectory() as temp:
            return subprocess.run(
                ["bash", "-c", FIXTURE + commands, "_", str(LAUNCHER), temp],
                capture_output=True, text=True, check=True,
            ).stdout

    def test_replaced_image_fails_ownership_check(self):
        self.shell(r"""
            owned_image
            mv -- "$image" "$image.original"
            touch "$image"
            if owned_image; then exit 8; fi
        """)

    def test_secondary_mount_unmounted_but_unrelated_mount_skipped(self):
        output = self.shell(r"""
            findmnt() {
                if [[ $* == *--mountpoint* ]]; then
                    echo "7:123 exfat"
                elif [[ ! -e "$root/unmounted" ]]; then
                    printf '%s\n' '7:123 exfat /run/media/user/test\x20image' '7:4 exfat /other'
                fi
            }
            loop_matches() { owned_image; }
            sudo() {
                [[ $* == "-n umount -- /run/media/user/test image" ]] || return 9
                touch "$root/unmounted"
                printf 'action: <%s>\n' "$4"
            }
            unmount_owned
        """)
        self.assertIn("action: </run/media/user/test image>", output)
        self.assertNotIn("/other", output)

    def test_unmount_rejects_reused_loop_or_shadow_mount(self):
        self.shell(r"""
            owned_mounts() { echo "7:123 exfat /secondary"; }
            sudo() { touch "$root/unsafe"; }
            loop_matches() { return 1; }
            if unmount_owned; then exit 8; fi
            loop_matches() { return 0; }
            mount_matches() { return 1; }
            if unmount_owned; then exit 9; fi
            [[ ! -e "$root/unsafe" ]]
        """)

    def test_deferred_detach_retries_then_cleans_up(self):
        self.shell(r"""
            loop_matches() { owned_image; }
            owned_mounts() { :; }
            sudo() {
                case "$*" in
                    *--detach*) touch "$root/detached" ;;
                    *--associated*)
                        [[ -e "$root/settled" ]] || echo "$loop"
                        ;;
                    *) return 9 ;;
                esac
            }
            sleep() {
                [[ -f "$root/detached" ]] || return 9
                rm -- "$root/detached"
                # Delete this marker upon the final confirmed association lookup.
                touch "$root/settled"
            }
            rm() {
                if [[ ${2:-} == "$image" ]]; then command rm -- "$root/settled"; fi
                command rm "$@"
            }
            cleanup_resources
            [[ ! -e "$root" ]]
        """)

    def test_failed_detach_leaves_image_and_is_bounded(self):
        self.shell(r"""
            loop_matches() { owned_image; }
            owned_mounts() { :; }
            count=0
            sleep() { count=$((count + 1)); }
            sudo() {
                case "$*" in
                    *--associated*) echo "$loop" ;;
                    *--detach*) return 0 ;;
                    *) return 9 ;;
                esac
            }
            if cleanup_resources; then exit 8; fi
            [[ -f "$image" && $count == 20 ]]
        """)

    def test_runtime_rule_matches_the_exact_backing_file(self):
        output = self.shell(r"""
            sudo() {
                case "$*" in
                    "-n mkdir -p -- /run/udev/rules.d") ;;
                    "-n mktemp --suffix=.rules /run/udev/rules.d/99-romprepper-loop.XXXXXXXX")
                        echo /run/udev/rules.d/99-romprepper-loop.fixture.rules ;;
                    "-n tee -- /run/udev/rules.d/99-romprepper-loop.fixture.rules")
                        cat >"$root/rule" ;;
                    "-n udevadm control --reload") ;;
                    *) return 9 ;;
                esac
            }
            install_automount_rule
            grep -Fq "ATTR{loop/backing_file}==\"$image\"" "$root/rule"
            cat "$root/rule"
        """)
        self.assertIn('ENV{UDISKS_IGNORE}="1"', output)
        self.assertIn('ENV{UDISKS_AUTO}="0"', output)

    @unittest.skipIf(os.geteuid() == 0, "credential path requires regular-user invocation")
    def test_credential_refusal_precedes_resource_creation(self):
        result = subprocess.run(
            ["bash", "-c", 'source "$1"; sudo() { return 1; }; mktemp() { exit 8; }; main exfat',
             "_", str(LAUNCHER)],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Authenticate with sudo -v", result.stderr)


if __name__ == "__main__":
    unittest.main()
