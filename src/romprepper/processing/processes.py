"""Cancellable, bounded capture for external Linux tools."""

import os
import re
import selectors
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep

POLL_INTERVAL = 0.05
TERMINATION_GRACE = 0.35


def archive_worker_command(*arguments):
    # Packaged launchers add the application directory only to their own sys.path.
    package_root = str(Path(__file__).resolve().parents[2])
    bootstrap = (
        "import runpy, sys; "
        "sys.path.insert(0, sys.argv.pop(1)); "
        "runpy.run_module('romprepper.processing.archive_worker', run_name='__main__', alter_sys=True)"
    )
    return [sys.executable, "-I", "-B", "-c", bootstrap, package_root, *arguments]


@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    stdout: str
    stderr: str
    truncated: bool


class ProcessFailure(RuntimeError):
    def __init__(self, message, result=None):
        super().__init__(message)
        self.result = result


def _signal_group(process, signum):
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        return False
    return True


def _exited(process):
    # Pin the group leader's PID until the final signal has been sent.
    return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def _stop(process):
    if _signal_group(process, signal.SIGTERM):
        sleep(TERMINATION_GRACE)
        _signal_group(process, signal.SIGKILL)
    process.wait()


def run_process(arguments, cancellation, *, timeout=None, output_limit=65536, check=True, cwd=None, on_line=None, backspace_updates=False, pass_fds=()):
    if (not isinstance(arguments, (list, tuple)) or not arguments
            or any(not isinstance(arg, str) or "\0" in arg for arg in arguments)
            or not Path(arguments[0]).is_absolute()):
        raise ValueError("Use an argument list starting with an absolute executable path")
    if output_limit < 0 or (timeout is not None and timeout <= 0):
        raise ValueError("Invalid subprocess limits")
    cancellation.check()
    try:
        process = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True, cwd=cwd, pass_fds=pass_fds)
    except OSError as error:
        raise ProcessFailure(f"Unable to launch utility: {error.strerror}") from error

    captures = [bytearray(), bytearray()]
    pending = [b"", b""]
    oversized = [False, False]
    truncated = False
    separators = rb"[\r\n\x08]+" if backspace_updates else rb"[\r\n]"
    deadline = None if timeout is None else monotonic() + timeout
    try:
        with process.stdout, process.stderr, selectors.DefaultSelector() as reader:
            reader.register(process.stdout, selectors.EVENT_READ, 0)
            reader.register(process.stderr, selectors.EVENT_READ, 1)
            while reader.get_map() or not _exited(process):
                cancellation.check()
                remaining = POLL_INTERVAL if deadline is None else min(POLL_INTERVAL, deadline - monotonic())
                if remaining <= 0:
                    raise ProcessFailure("Utility timed out")
                if not reader.get_map():
                    sleep(remaining)
                    continue
                for key, _ in reader.select(remaining):
                    block = os.read(key.fd, 16384)
                    if not block:
                        reader.unregister(key.fileobj)
                        continue
                    capture = captures[key.data]
                    if on_line is not None:
                        stream = key.data
                        *lines, pending[stream] = re.split(separators, pending[stream] + block)
                        for line in lines:
                            if not oversized[stream] and len(line) <= 4096:
                                on_line(line)
                            oversized[stream] = False
                        if len(pending[stream]) > 4096:
                            oversized[stream] = True
                            pending[stream] = b""
                    room = output_limit - len(capture)
                    truncated |= len(block) > room
                    capture.extend(block[:room])
        cancellation.check()
    except BaseException:
        _stop(process)
        raise
    else:
        # A child with closed stdout/stderr may still be in the private process group.
        _signal_group(process, signal.SIGKILL)
        process.wait()
    result = ProcessResult(process.returncode, *(data.decode("utf-8", "replace") for data in captures), truncated)
    if check and result.returncode:
        raise ProcessFailure(f"Utility exited with status {result.returncode}", result)
    return result
