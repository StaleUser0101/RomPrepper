# Native filesystem integration tests

These checks are separate from ordinary unittest discovery. Run them as the development user. They create synthetic data, use isolated XDG paths, and exercise the processing engines and exports. The normal offscreen suite covers the shared results dialogs. The native harness checks engine results and bytes directly.

## Btrfs scratch run

From the project root, provide a canonical, empty directory you own on a writable Btrfs mount. The harness uses and removes its own unique fixture directory inside it.

```sh
scratch=$(mktemp -d "$PWD/../.romprepper-btrfs.XXXXXXXX")
scratch=$(realpath "$scratch")
PYTHONPATH=src python tests/integration/native_filesystems.py \
  --filesystem btrfs --disposable-destination "$scratch"
rmdir -- "$scratch"
```

## FAT32, exFAT, and ext4 loop images

In a regular-user interactive terminal, authenticate with sudo and run each image independently.

```sh
sudo -v
bash tests/integration/loop_images.sh vfat
bash tests/integration/loop_images.sh exfat
bash tests/integration/loop_images.sh ext4
```

The launcher creates one new sparse 128 MiB regular image in a private temporary directory. It verifies ownership and the canonical image path before formatting, checks the exact backing file before mounting, and uses `nosuid,nodev,noexec`. It uses noninteractive sudo for loop setup, mount preparation, unmount, and detach. All formatting and Python processing run as the regular user. It installs a temporary rule under `/run/udev/rules.d` before attachment and checks that udev sets `UDISKS_IGNORE=1` and `UDISKS_AUTO=0` for the exact backing path. The rule leaves other devices eligible for desktop automount. Use a canonical `TMPDIR` without spaces or special characters so the rule has a literal path match. No prompt is handled by the launcher. The image and loop operations require the corresponding kernel drivers and `mkfs.vfat`, `mkfs.exfat`, `mkfs.ext4`, `losetup`, and mount utilities.

If supplying already mounted disposable images, pass the empty canonical mountpoint and its type to `native_filesystems.py` as in the Btrfs example. The harness checks the mount type, loop source, restrictive options, ownership, and emptiness. Use an image no larger than 256 MiB for the bounded capacity check. Never pass a physical volume or a directory holding real data.

The harness uses `bsdtar` to build a disposable 7z fixture. Python's ZIP reader and the installed libarchive 7z reader do the extraction. Set `ROMPREPPER_TEST_7ZIP` for the launcher, or pass `--sevenzip /path/to/7zz` to the Python harness, to include the optional integrity checker.

The Python harness logs primitive selection, observed errors, fixture verification, and timings. Pass `--verify-source-operations` to the Python harness to also exercise verified archive, CHD and ISO deletion, empty-folder cleanup, M3U folder renaming and complete game-folder transfer. This option requires chdman and bchunk. Loop-image timings represent the host backing filesystem and kernel loop device. The FAT-size check uses a declared oversized length without allocating a multi-gigabyte file. Case tests cover representative names and do not establish complete Unicode case behavior.

The launcher prints the image, loop, and mountpoint associations. On completion or a catchable interruption it verifies both loop and mount identity before unmounting its filesystems, including secondary mounts in the current namespace. It settles udev and polls for deferred detach. It removes the rule, image, and scratch paths only after verifying the image has no remaining association or mount. If cleanup stops, keep the image and scoped rule while resolving the reported association.

For manual cleanup, authenticate in the terminal and compare `sudo losetup --list --associated <reported-image>` with the recorded device. If the association still matches, use `findmnt --source <matching-loop>` to locate its mounts and verify them before unmounting those exact locations. Recheck the backing association before detaching. Once the match has no mount or loop association, remove only the printed RomPrepper runtime rule and reload with `sudo udevadm control --reload`, then remove the image and empty paths. A reused loop number alone is insufficient evidence. A killed process, busy mount, other mount namespace, or power loss may require manual cleanup.

Run the focused unprivileged launcher tests with `python tests/integration/test_loop_launcher.py -v`.

## Disc conversion fixtures

Run the following from the checkout root with `TMPDIR` set to a disposable Btrfs directory. Allow at least 450 MiB for CHD fixtures. The CHD tests require chdman and the ISO tests require bchunk.

```sh
PYTHONPATH=src python -m unittest discover -s tests/integration -p test_native_chd.py -v
PYTHONPATH=src python -m unittest discover -s tests/integration -p test_native_chd_deletion.py -v
PYTHONPATH=src python -m unittest discover -s tests/integration -p test_native_iso.py -v
```
