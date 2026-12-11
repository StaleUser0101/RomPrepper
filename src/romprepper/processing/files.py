"""Descriptor-relative file I/O for local Linux filesystems."""

import ctypes
import errno
import hashlib
import os
import re
import secrets
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

CHUNK_SIZE = 1024 * 1024
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


# Linux x86-64 statfs starts with a native long f_type. Reserve aligned
# storage larger than the complete libc structure.
_LIBC = ctypes.CDLL(None, use_errno=True)
_STATFS = _LIBC.fstatfs
_STATFS.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_long)]
_STATFS.restype = ctypes.c_int
_RENAME = getattr(_LIBC, "renameat2", None)
if _RENAME is not None:
    _RENAME.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    _RENAME.restype = ctypes.c_int

BTRFS_SUPER_MAGIC = 0x9123683E
EXT4_SUPER_MAGIC = 0xEF53
MSDOS_SUPER_MAGIC = 0x4D44
EXFAT_SUPER_MAGIC = 0x2011BAB0
FAT_FILE_LIMIT = (1 << 32) - 1
_UNSUPPORTED_LINK = {errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM}
_UNSUPPORTED_RENAME = {errno.EOPNOTSUPP, errno.ENOSYS, errno.EINVAL}
_FAT_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", re.IGNORECASE)


def _filesystem_type(descriptor):
    data = (ctypes.c_long * 32)()
    if _STATFS(descriptor, data):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return data[0]


def _validate_destination_name(filesystem, name):
    if filesystem not in (MSDOS_SUPER_MAGIC, EXFAT_SUPER_MAGIC):
        return
    if (name.endswith((" ", ".")) or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in name)
            or _FAT_RESERVED.fullmatch(name.partition(".")[0].rstrip(" "))):
        raise UnsafePath(f"Destination name {name!r} is incompatible with FAT/exFAT. "
                         "Choose a compatible name or another destination.")


def _validate_destination_size(filesystem, size):
    if filesystem == MSDOS_SUPER_MAGIC and size is not None and size > FAT_FILE_LIMIT:
        raise UnsafePath("This file exceeds the FAT file size limit (4 GiB minus 1 byte). "
                         "Choose another destination.")


def rename_noreplace(source_fd, source, target_fd, target):
    """Move a directory entry only when the kernel can guarantee an unused name."""
    if _RENAME is None:
        raise OSError(errno.ENOSYS, "Filesystem-safe rename is unavailable")
    if _RENAME(source_fd, os.fsencode(source), target_fd, os.fsencode(target), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _publish_new(source_fd, source, target_fd, target, cancellation):
    try:
        os.link(source, target, src_dir_fd=source_fd, dst_dir_fd=target_fd, follow_symlinks=False)
    except OSError as error:
        if error.errno not in _UNSUPPORTED_LINK:
            raise
        cancellation.check()
        try:
            rename_noreplace(source_fd, source, target_fd, target)
        except OSError as rename_error:
            if rename_error.errno not in _UNSUPPORTED_RENAME:
                raise
            raise UnsafePath("The destination supports neither hard-link publication nor "
                             "exclusive rename. Choose another destination.") from rename_error


def _sync_destination(descriptor):
    try:
        os.fsync(descriptor)
    except OSError as error:
        raise OSError(error.errno, f"Cannot synchronize the destination directory: {error}. "
                      "Choose another destination or check the device.") from error


def is_operation_temporary(name):
    return re.fullmatch(r"\.romprepper-[0-9a-f]{32}\.tmp", name) is not None


class UnsafePath(ValueError):
    """A path or snapshot cannot safely be used."""


class PublishedOutputError(UnsafePath):
    """Publication committed before synchronization or recovery finalization failed."""

    def __init__(self, message, recovery=None):
        super().__init__(message)
        self.recovery = recovery


@dataclass(frozen=True)
class FileStamp:
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int
    links: int

    @classmethod
    def from_stat(cls, metadata):
        if not stat.S_ISREG(metadata.st_mode):
            raise UnsafePath("Expected a regular file (symbolic links are refused)")
        return cls(metadata.st_dev, metadata.st_ino, metadata.st_size,
                   metadata.st_mtime_ns, metadata.st_ctime_ns, metadata.st_nlink)

    @property
    def identity(self):
        return self.device, self.inode


def absolute(path):
    path = Path(path)
    if path.anchor != "/" or ".." in path.parts or "\0" in str(path):
        raise UnsafePath("Expected an absolute path without traversal")
    return path


def contained(root, path):
    root, path = absolute(root), absolute(path)
    if path == root or not path.is_relative_to(root):
        raise UnsafePath("Destination must be inside its approved root")
    return path


@contextmanager
def open_directory(path):
    """Open each ancestor without following symbolic links."""
    descriptor = os.open("/", DIRECTORY_FLAGS)
    try:
        for name in absolute(path).parts[1:]:
            child = os.open(name, DIRECTORY_FLAGS, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def create_destination_directory(root, path, cancellation, *, root_identity=None, created=None):
    """Create requested descendants under an existing, symlink-free approved root."""
    root = absolute(root)
    path = contained(root, path)
    with open_directory(root) as parent:
        if root_identity is not None and directory_identity(parent) != root_identity:
            raise UnsafePath("Destination ancestor changed after preview")
        fd = os.dup(parent)
        created_parents = []
        current_path = root
        try:
            for component in path.relative_to(root).parts:
                cancellation.check()
                current_path /= component
                made = False
                try:
                    _validate_destination_name(_filesystem_type(fd), component)
                    os.mkdir(component, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                else:
                    made = True
                    created_parents.append(os.dup(fd))
                child = os.open(component, DIRECTORY_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
                if created is not None:
                    identity = directory_identity(fd)
                    if made:
                        created[current_path] = identity
                    elif created.get(current_path) != identity:
                        raise UnsafePath("Destination directory appeared after preview")
            for created_parent in reversed(created_parents):
                _sync_destination(created_parent)
            with open_directory(path) as current:
                identity = directory_identity(fd)
                if directory_identity(current) != identity:
                    raise UnsafePath("Destination directory changed during creation")
                return identity
        finally:
            for created_parent in created_parents:
                os.close(created_parent)
            os.close(fd)


def directory_identity(descriptor):
    metadata = os.fstat(descriptor)
    return metadata.st_dev, metadata.st_ino


def stamp_at(descriptor, name):
    try:
        return FileStamp.from_stat(os.stat(name, dir_fd=descriptor, follow_symlinks=False))
    except FileNotFoundError:
        return None


def snapshot(path):
    path = absolute(path)
    with open_directory(path.parent) as descriptor:
        return stamp_at(descriptor, path.name)


@contextmanager
def regular_reader(path, expected=None):
    path = absolute(path)
    with open_directory(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            before = FileStamp.from_stat(os.fstat(stream.fileno()))
            if expected is not None and before != expected:
                raise UnsafePath("Source changed after preview")
            yield stream, before
            if (FileStamp.from_stat(os.fstat(stream.fileno())) != before
                    or stamp_at(parent, path.name) != before or snapshot(path) != before):
                raise UnsafePath("Source changed while reading")


def stream_hash(stream, cancellation):
    digest = hashlib.sha256()
    while True:
        cancellation.check()
        block = stream.read(CHUNK_SIZE)
        if not block:
            return digest.hexdigest()
        digest.update(block)


def hash_file(path, cancellation):
    with regular_reader(path) as (stream, _):
        return stream_hash(stream, cancellation)


@dataclass(frozen=True)
class Verification:
    output_exists: bool | None
    regular_file: bool | None
    size_matches: bool | None = None
    equivalent: bool | None = None
    sha256: str | None = None
    detail: str = ""


def verify_output(output, cancellation, *, source=None, expected_size=None):
    """Generic checks do not establish format integrity or deletion eligibility."""
    cancellation.check()
    exists = regular = None
    try:
        output = absolute(output)
        with open_directory(output.parent) as directory:
            try:
                info = os.stat(output.name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                return Verification(False, False, detail="Output is missing")
            exists = True
            regular = stat.S_ISREG(info.st_mode)
            target = FileStamp.from_stat(info)
        if source is None:
            digest = hash_file(output, cancellation)
            size_matches = None if expected_size is None else target.size == expected_size
            if snapshot(output) != target:
                raise UnsafePath("Output changed during verification")
            return Verification(True, True, size_matches, sha256=digest)
        with regular_reader(source) as (original, before), regular_reader(output, target) as (copy, after):
            if before.size != after.size:
                return Verification(True, True, False, False, detail="File sizes differ")
            source_digest = stream_hash(original, cancellation)
            output_digest = stream_hash(copy, cancellation)
        return Verification(True, True, True, source_digest == output_digest, output_digest,
                            "" if source_digest == output_digest else "SHA-256 digests differ")
    except (UnsafePath, OSError) as error:
        return Verification(exists, regular, detail=str(error))


def free_bytes(descriptor):
    info = os.fstatvfs(descriptor)
    return info.f_bavail * info.f_frsize


@contextmanager
def _prepared_output(directory, name, digest, cancellation, filesystem, expected_size):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        written = FileStamp.from_stat(metadata)
        if metadata.st_uid != os.geteuid() or metadata.st_mode & 0o022 or written.links != 1:
            raise UnsafePath("The destination cannot protect staged output from other writers.")
        if written.size != expected_size:
            raise UnsafePath("Staged member has the wrong length")
        _validate_destination_size(filesystem, written.size)
        if stream_hash(stream, cancellation) != digest:
            raise UnsafePath("Staged archive member failed SHA-256 verification")
        os.fsync(stream.fileno())
        if FileStamp.from_stat(os.fstat(stream.fileno())) != written:
            raise UnsafePath("Temporary output changed during verification or synchronization")
        yield directory, name, written


@contextmanager
def _written_output(directory, filesystem, write):
    name = f".romprepper-{secrets.token_hex(16)}.tmp"
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    temporary = os.open(name, flags, 0o600, dir_fd=directory)
    metadata = os.fstat(temporary)
    owned = (metadata.st_dev, metadata.st_ino)
    try:
        with os.fdopen(temporary, "w+b") as stream:
            if metadata.st_uid != os.geteuid() or metadata.st_mode & 0o022:
                raise UnsafePath("The destination cannot protect staged output from other writers. "
                                 "Use a destination mounted with your ownership and without group or other write access.")
            try:
                write(stream)
                stream.flush()
            except OSError as error:
                if error.errno == errno.EFBIG and filesystem == MSDOS_SUPER_MAGIC:
                    raise UnsafePath("The staged output exceeds the destination FAT file size limit. "
                                     "Choose another destination.") from error
                raise
            written = FileStamp.from_stat(os.fstat(stream.fileno()))
            _validate_destination_size(filesystem, written.size)
            os.fsync(stream.fileno())
            if FileStamp.from_stat(os.fstat(stream.fileno())) != written:
                raise UnsafePath("Temporary output changed during synchronization")
        yield directory, name, written
    finally:
        try:
            remaining = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if (remaining.st_dev, remaining.st_ino) == owned:
                os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass


def publish_output(path, expected, parent_identity, cancellation, write, *, replacement=False, recheck=None, approval=None, expected_size=None, prepared=None):
    """Publish an owned temporary file or a verified, pre-staged new output."""
    path = absolute(path)
    if prepared is not None and expected is not None:
        raise ValueError("Prepared publication requires a new destination")
    if expected is not None and not replacement:
        raise FileExistsError("Replacement requires explicit authorization")
    if expected is not None:
        from .replacement import capture_replacement

        if approval is None:
            approval = capture_replacement(path, expected, cancellation)
        if approval.path != path or approval.stamp != expected:
            raise UnsafePath("Replacement authorization does not match the destination")
    with open_directory(path.parent) as directory:
        if directory_identity(directory) != parent_identity or stamp_at(directory, path.name) != expected:
            raise UnsafePath("Destination changed after preview")
        cancellation.check()
        filesystem = _filesystem_type(directory)
        _validate_destination_name(filesystem, path.name)
        _validate_destination_size(filesystem, expected_size)
        staging = (_written_output(directory, filesystem, write) if prepared is None else
                   _prepared_output(*prepared, cancellation, filesystem, expected_size))
        with staging as (stage_directory, name, written):
            cancellation.check()
            with open_directory(path.parent) as current:
                if directory_identity(current) != parent_identity:
                    raise UnsafePath("Destination directory changed during the operation")
                _sync_destination(current)
                if recheck is not None:
                    recheck()
                staged = stamp_at(stage_directory, name)
                if staged != written:
                    raise UnsafePath("Temporary output changed before publication")
                cancellation.check()
                if stamp_at(current, path.name) != expected:
                    raise UnsafePath("Destination changed during the operation")
                if expected is None:
                    _publish_new(stage_directory, name, current, path.name, cancellation)
                    # Publication committed. A late cancel must leave the complete file in place.
                    try:
                        if prepared is not None and stamp_at(stage_directory, name) is not None:
                            # Linking adds a reference. Drop it before callers capture the published stamp.
                            os.unlink(name, dir_fd=stage_directory)
                    except OSError as error:
                        raise PublishedOutputError(f"Output was published to {path}, but staging cleanup "
                                                   f"failed: {error}") from error
                    try:
                        _sync_destination(current)
                    except OSError as error:
                        raise PublishedOutputError(f"Output was published to {path}, but its directory "
                                                   f"could not be synced: {error}") from error
                else:
                    os.replace(name, path.name, src_dir_fd=stage_directory, dst_dir_fd=current)
                    try:
                        _sync_destination(current)
                    except OSError as error:
                        raise PublishedOutputError(f"Replacement was published to {path}, but its directory "
                                                   f"could not be synced: {error}") from error
