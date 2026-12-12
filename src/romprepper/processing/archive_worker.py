"""Bounded archive reader. Only application-owned numeric staging names are written."""

import ctypes as C
import hashlib
import json
import os
import resource
import stat
import struct
import subprocess
import sys
import zipfile
from contextlib import contextmanager
from pathlib import Path

MAX_MEMBERS = 4096
MAX_EXPANSION = 16 * 1024**3
MAX_FILE = 8 * 1024**3
BLOCK = 256 * 1024
LIBARCHIVE = "libarchive.so.13"
SEVEN_ZIP_SIGNATURE = b"7z\xbc\xaf\x27\x1c"


def _function(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _require_7z_signature(fd):
    # Inspect the same descriptor the decoder will read, without moving its offset.
    signature = os.pread(fd, len(SEVEN_ZIP_SIGNATURE), 0)
    if signature.startswith((b"MZ", b"\x7fELF")):
        raise ValueError("Self-extracting executables are unsupported. Choose a standard 7z archive.")
    if signature != SEVEN_ZIP_SIGNATURE:
        raise ValueError("Invalid 7z signature. Choose a standard 7z archive.")


@contextmanager
def _seven(stream=None, *, library=None):
    if stream is not None:
        _require_7z_signature(stream.fileno())
    if library is None:
        library = C.CDLL(LIBARCHIVE)
    pointer, integer = C.c_void_p, C.c_int
    begin = _function(library, "archive_read_new", pointer)
    support = _function(library, "archive_read_support_format_7zip", integer, pointer)
    open_fd = _function(library, "archive_read_open_fd", integer, pointer, integer, C.c_size_t)
    advance = _function(library, "archive_read_next_header", integer, pointer, C.POINTER(pointer))
    skip = _function(library, "archive_read_data_skip", integer, pointer)
    read = _function(library, "archive_read_data", C.c_ssize_t, pointer, pointer, C.c_size_t)
    free = _function(library, "archive_read_free", integer, pointer)
    error = _function(library, "archive_error_string", C.c_char_p, pointer)
    name = _function(library, "archive_entry_pathname_utf8", C.c_char_p, pointer)
    kind = _function(library, "archive_entry_filetype", C.c_uint, pointer)
    size = _function(library, "archive_entry_size", C.c_int64, pointer)
    size_set = _function(library, "archive_entry_size_is_set", integer, pointer)
    encrypted = _function(library, "archive_entry_is_encrypted", integer, pointer)
    hardlink = _function(library, "archive_entry_hardlink", C.c_char_p, pointer)
    symlink = _function(library, "archive_entry_symlink", C.c_char_p, pointer)
    archive = begin()
    if not archive:
        raise ValueError("Could not allocate archive reader")

    def check(state):
        if state != 0:
            detail = error(archive) or b"Unsupported or malformed 7z archive"
            raise ValueError(detail.decode("utf-8", "replace"))

    def blocks():
        buffer = C.create_string_buffer(BLOCK)
        while True:
            count = read(archive, buffer, BLOCK)
            if count < 0:
                check(count)
            if count == 0:
                return
            yield buffer.raw[:count]

    def entries():
        while True:
            item = pointer()
            state = advance(archive, C.byref(item))
            if state == 1:  # ARCHIVE_EOF
                return
            check(state)
            raw = name(item)
            filetype = kind(item)
            if (raw is None or symlink(item) is not None or hardlink(item) is not None
                    or filetype not in (stat.S_IFREG, stat.S_IFDIR) or encrypted(item)):
                raise ValueError("Unsupported 7z member type, link, or encryption")
            length = size(item) if size_set(item) else -1
            yield raw.decode("utf-8"), length, filetype == stat.S_IFDIR, blocks
            check(skip(archive))

    try:
        check(support(archive))
        if stream is None:
            yield
            return
        check(open_fd(archive, stream.fileno(), BLOCK))
        yield entries()
    finally:
        free(archive)


def libarchive_status():
    """Check the same symbols and reader registration normally used for 7z."""
    try:
        library = C.CDLL(LIBARCHIVE)
    except OSError as error:
        return "unavailable", "", str(error)
    try:
        with _seven(library=library):
            pass
    except (AttributeError, OSError, ValueError) as error:
        return "incompatible", "", str(error)
    try:
        raw = _function(library, "archive_version_string", C.c_char_p)()
        version = raw.decode("ascii").removeprefix("libarchive ") if raw else ""
    except (AttributeError, OSError, ValueError):
        version = ""
    return "available", version, ""


@contextmanager
def _zip(stream):
    with zipfile.ZipFile(stream) as archive:
        def blocks(info):
            with archive.open(info) as member:
                while block := member.read(BLOCK):
                    yield block

        def entries():
            for info in archive.infolist():
                kind = stat.S_IFMT(info.external_attr >> 16) if info.create_system == 3 else 0
                directory = info.is_dir()
                if (info.flag_bits & 1 or kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                        or (kind and (kind == stat.S_IFDIR) != directory)):
                    raise ValueError("Unsupported ZIP member type, link, or encryption")
                extra = info.extra
                while extra:
                    if len(extra) < 4:
                        raise ValueError("Malformed ZIP member metadata")
                    tag, length = struct.unpack_from("<HH", extra)
                    if len(extra) < 4 + length or tag in (0x000D, 0x756E):
                        raise ValueError("Malformed or unsupported Unix ZIP member metadata")
                    extra = extra[4 + length:]
                yield info.orig_filename, info.file_size, directory, lambda info=info: blocks(info)

        yield entries()


def validate_name(name, directory):
    if directory and name.endswith("/"):
        name = name[:-1]
    parts = name.split("/")
    if (len(name) > 1024 or len(parts) > 32 or "\\" in name or ":" in name
            or any(ord(character) < 32 or ord(character) == 127 for character in name)
            or any(part in ("", ".", "..") or len(part.encode()) > 255 for part in parts)):
        raise ValueError(f"Unsafe archive member path: {name!r}")
    from .files import is_operation_temporary
    from .replacement import is_recovery_directory

    if any(is_recovery_directory(part) or is_operation_temporary(part) for part in parts):
        raise ValueError("Archive member uses a reserved RomPrepper name")
    return name


def read_archive(source, stage=None):
    total = 0
    directory_spelling, seen, manifest = {}, {}, []
    expected = None if stage is None else json.loads((stage / "manifest.json").read_text())
    selected = set() if expected is None else set(expected["selected"])
    digests = {}
    reader = _zip if source.suffix.casefold() == ".zip" else _seven
    from .files import regular_reader

    with regular_reader(source) as (stream, _), reader(stream) as entries:
        for index, (name, size, directory, read) in enumerate(entries):
            name = validate_name(name, directory)
            key = tuple(part.casefold() for part in name.split("/"))
            if index >= MAX_MEMBERS or not 0 <= size <= MAX_FILE:
                raise ValueError("Archive member count or size exceeds limits")
            if directory and size:
                raise ValueError("Archive directory has unexpected payload")
            total += size
            if total > MAX_EXPANSION:
                raise ValueError("Archive expansion exceeds the operation limit")
            parts = tuple(name.split("/"))
            for depth in range(1, len(parts) + int(directory)):
                prefix = key[:depth]
                if directory_spelling.setdefault(prefix, parts[:depth]) != parts[:depth]:
                    raise ValueError("Conflicting directory spelling in archive")
                if seen.get(prefix) is False:
                    raise ValueError("Archive file conflicts with a directory")
            if key in seen or (not directory and key in directory_spelling):
                raise ValueError("Duplicate or conflicting archive member")
            seen[key] = directory
            record = [name, size, directory]
            manifest.append(record)
            if stage is None:
                continue
            if index >= len(expected["members"]) or record != expected["members"][index]:
                raise ValueError("Archive manifest changed after preview")
            if str(index) not in selected:
                if not directory:
                    actual = 0
                    for block in read():
                        actual += len(block)
                        if actual > size:
                            raise ValueError("Archive member exceeds its declared size")
                    if actual != size:
                        raise ValueError("Truncated archive member")
                continue
            digest = hashlib.sha256()
            actual = 0
            with (stage / str(index)).open("xb") as output:
                for block in read():
                    actual += len(block)
                    if actual > size:
                        raise ValueError("Archive member exceeds its declared size")
                    output.write(block)
                    digest.update(block)
                if actual != size:
                    raise ValueError("Truncated archive member")
            digests[str(index)] = digest.hexdigest()
    if stage is not None and manifest != expected["members"]:
        raise ValueError("Archive manifest changed after preview")
    return manifest if stage is None else digests


def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CPU, (90, 90))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE + BLOCK, MAX_FILE + BLOCK))
    if sys.argv[1:] == ["--check-libarchive"]:
        print(json.dumps(libarchive_status()))
        return 0
    try:
        if len(sys.argv) == 4 and sys.argv[1] == "--test-tool":
            from .files import absolute, regular_reader

            utility, source = map(absolute, sys.argv[2:])
            format_name = "zip" if source.suffix.casefold() == ".zip" else "7z"
            with regular_reader(source) as (stream, _):
                fd = stream.fileno()
                if format_name == "7z":
                    _require_7z_signature(fd)
                return subprocess.run(
                    [str(utility), "t", f"-t{format_name}", "-bd", "-pROMPREPPER_NO_PASSWORD",
                     "--", f"/proc/self/fd/{fd}"], stdin=subprocess.DEVNULL, pass_fds=(fd,),
                ).returncode
        print(json.dumps(read_archive(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)))
    except (OSError, AttributeError, ValueError, RuntimeError, MemoryError, zipfile.BadZipFile) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
