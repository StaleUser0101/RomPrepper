"""Availability probes using each utility's non-processing information command."""

import json
import os
import re
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .processing.processes import ProcessFailure, archive_worker_command, run_process


@dataclass(frozen=True)
class Utility:
    key: str
    name: str
    purpose: str
    candidates: tuple[str, ...]
    arguments: tuple[str, ...]
    banner: str


UTILITIES = (
    Utility("sevenzip", "7-Zip", "Optional ZIP and 7z integrity check", ("7zz", "7z", "7za"), ("i",),
            r"(?im)^\s*(?:7-Zip(?:\s+\([^)]*\))?|p7zip Version)\s+(\d+(?:\.\d+)+)"),
    Utility("chdman", "chdman", "CHD disc conversion", ("chdman",), (),
            r"(?im)^\s*chdman\s+-\s+.*?\b(\d+\.\d+(?:\.\d+)?)\s*(?:\(|$)"),
    Utility("bchunk", "bchunk", "CUE/BIN data and audio track extraction", ("bchunk",), (),
            r"(?im)^\s*(?:bchunk|binchunker)(?: for Unix, version)?\s+(\d+(?:\.\d+)+)"),
)
UTILITY_KEYS = frozenset(utility.key for utility in UTILITIES)


class Availability(StrEnum):
    AVAILABLE = "Available"
    BUILTIN = "Built in"
    REQUIRED = "Required for 7z — unavailable"
    INCOMPATIBLE = "Incompatible"
    MISSING = "Missing from PATH"
    INVALID = "Invalid custom path"
    FAILED = "Probe failed"
    UNSUPPORTED = "Unsupported capabilities"
    UNREVIEWED = "Optional check disabled"


@dataclass(frozen=True)
class Detection:
    key: str
    status: Availability
    path: str = ""
    version: str = ""
    detail: str = ""


def chdman_commands(path, text):
    # Help can prefix commands with argv[0], including a path containing spaces.
    invocation = rf"(?:{re.escape(str(path))}|{re.escape(Path(path).name)})"
    command_line = rf"(?m)^[ \t]*(?:{invocation}[ \t]+)?(createcd|createdvd|info|verify|extractdvd|extractcd)[ \t]*:"
    return frozenset(re.findall(command_line, text))


def supports_chd_conversion(commands):
    return "info" in commands and bool({"createcd", "createdvd"} & commands)


def _probe(utility, path, cancellation):
    try:
        result = run_process([path, *utility.arguments], cancellation, timeout=1.5,
                             output_limit=32768, check=False)
    except ProcessFailure as error:
        return Detection(utility.key, Availability.FAILED, path, detail=str(error))
    text = result.stdout + "\n" + result.stderr
    version_match = re.search(utility.banner, text)
    version = version_match.group(1) if version_match else ""
    if utility.key == "sevenzip":
        formats = text.partition("Formats:")[2].partition("Codecs:")[0]
        if result.returncode != 0:
            return Detection(utility.key, Availability.FAILED, path, detail="Information command failed")
        if not all(re.search(rf"(?im)^\s*[A-Z0-9.+ -]*\s{kind}\s", formats)
                   for kind in ("7z", "zip")):
            return Detection(utility.key, Availability.UNSUPPORTED, path,
                             detail="ZIP and 7z support could not both be confirmed")
        # Match the existing release policy for the supplemental checker.
        if not version or tuple(map(int, version.split("."))) < (26, 6):
            return Detection(utility.key, Availability.UNREVIEWED, path, version,
                             "Use 7-Zip 26.06 or later for supplemental checks.")
    elif utility.key == "bchunk":
        if (not version or tuple(map(int, version.split("."))) < (1, 2, 2)
                or not re.search(r"(?im)^usage:\s+bchunk\b[^\n]*-w", text)
                or not re.search(r"<image\.bin>\s+<image\.cue>\s+<basename>", text)):
            return Detection(utility.key, Availability.UNSUPPORTED, path, version,
                             "Expected bchunk 1.2.2 or newer with BIN/CUE and WAV usage")
    else:
        # chdman returns a usage code when called without input.
        if not version and not ("usage:" in text.lower() and utility.key in text.lower()):
            return Detection(utility.key, Availability.FAILED, path, detail="Utility response was not recognized")
        commands = chdman_commands(path, text)
        if result.truncated or not supports_chd_conversion(commands):
            return Detection(utility.key, Availability.UNSUPPORTED, path, version,
                             "Expected compatible conversion and information commands")
        detail = "Commands: " + ", ".join(sorted(commands))
        if not version:
            detail += ". Version could not be determined"
        return Detection(utility.key, Availability.AVAILABLE, path, version, detail)
    return Detection(utility.key, Availability.AVAILABLE, path, version,
                     "" if version else "Version could not be determined")


def detect(custom_paths, cancellation, *, search_path=None, utilities=UTILITIES):
    results = []
    search_path = os.environ.get("PATH", os.defpath) if search_path is None else search_path
    search_path = os.pathsep.join(p for p in search_path.split(os.pathsep) if os.path.isabs(p))
    for utility in utilities:
        cancellation.check()
        custom = custom_paths.get(utility.key)
        if custom:
            if (not Path(custom).is_absolute() or "\0" in custom or not Path(custom).is_file()
                    or not os.access(custom, os.X_OK)):
                results.append(Detection(utility.key, Availability.INVALID, custom,
                                         detail="Choose an existing executable file using an absolute path"))
            else:
                results.append(_probe(utility, custom, cancellation))
            continue
        fallback = Detection(utility.key, Availability.MISSING)
        tried = set()
        for candidate in utility.candidates:
            executable = shutil.which(candidate, path=search_path)
            if executable:
                path = os.path.abspath(executable)
                identity = os.path.realpath(path)
                if identity in tried:
                    continue
                tried.add(identity)
                result = _probe(utility, path, cancellation)
                if result.status is Availability.AVAILABLE:
                    fallback = result
                    break
                if fallback.status is Availability.MISSING:
                    fallback = result
        results.append(fallback)
    return tuple(results)


def detect_archive_readers(cancellation):
    """Probe the native library in the same bounded worker used for archive reads."""
    builtin = Detection("zip", Availability.BUILTIN, detail="Compression support depends on the Python runtime.")
    try:
        response = run_process(archive_worker_command("--check-libarchive"), cancellation,
                               timeout=1.5, output_limit=4096)
        state, version, detail = json.loads(response.stdout)
        status = {"available": Availability.AVAILABLE, "unavailable": Availability.REQUIRED,
                  "incompatible": Availability.INCOMPATIBLE}[state]
        result = Detection("libarchive", status, version=version,
                           detail=detail or ("Version unknown" if not version else ""))
    except (ProcessFailure, ValueError, KeyError, TypeError) as error:
        result = Detection("libarchive", Availability.FAILED, detail=str(error))
    return builtin, result
