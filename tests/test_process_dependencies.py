import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from romprepper.dependencies import Availability, detect
from romprepper.processing.cancellation import Cancellation, Cancelled
from romprepper.processing.processes import ProcessFailure, run_process


class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.token = Cancellation()

    def test_argument_list_output_and_bounding(self):
        result = run_process(
            [sys.executable, "-c", "import sys; print(sys.argv[1]); sys.stderr.write('x'*300000)",
             "argument with spaces; and punctuation"], self.token, output_limit=512, timeout=3,
        )
        self.assertEqual(result.stdout.strip(), "argument with spaces; and punctuation")
        self.assertEqual(len(result.stderr), 512)
        self.assertTrue(result.truncated)
        with self.assertRaises(ValueError):
            run_process("echo unsafe", self.token)

    def test_streams_carriage_return_updates_across_read_boundaries(self):
        seen = []
        script = (
            "import os,time; os.write(2,b'Compress'); time.sleep(0.03); "
            "os.write(2,b'ing, 35.4% complete... (ratio=39.0%)\\r'); "
            "os.write(1,b'output\\n'); os.write(2,b'x'*5000+b'\\rrecovered\\r')"
        )
        result = run_process([sys.executable, "-c", script], self.token, timeout=3,
                             output_limit=64, on_line=seen.append)
        self.assertCountEqual(seen, [b"Compressing, 35.4% complete... (ratio=39.0%)",
                                     b"output", b"recovered"])
        self.assertTrue(result.truncated)

    def test_missing_and_nonzero(self):
        with self.assertRaisesRegex(ProcessFailure, "launch"):
            run_process(["/no-such-romprepper-fixture"], self.token)
        with self.assertRaises(ProcessFailure) as failure:
            run_process([sys.executable, "-c", "import sys; print('diagnostic'); sys.exit(8)"], self.token)
        self.assertEqual(failure.exception.result.returncode, 8)
        self.assertIn("diagnostic", failure.exception.result.stdout)

    def test_timeout_and_running_cancellation(self):
        command = [sys.executable, "-c", "import time; time.sleep(30)"]
        with self.assertRaisesRegex(ProcessFailure, "timed out"):
            run_process(command, self.token, timeout=0.1)
        timer = threading.Timer(0.12, self.token.cancel)
        timer.start()
        try:
            started = time.monotonic()
            with self.assertRaises(Cancelled):
                run_process(command, self.token, timeout=3)
            self.assertLess(time.monotonic() - started, 2)
        finally:
            timer.cancel()
            timer.join()

    def test_timeout_kills_process_group_descendants(self):
        with tempfile.TemporaryDirectory() as temporary:
            pidfile = Path(temporary) / "child"
            program = (
                "import subprocess,sys,time; from pathlib import Path; "
                "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']); "
                "Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(30)"
            )
            with self.assertRaisesRegex(ProcessFailure, "timed out"):
                run_process([sys.executable, "-c", program, str(pidfile)], self.token, timeout=0.7)
            status = Path("/proc") / pidfile.read_text() / "stat"
            deadline = time.monotonic() + 1
            while status.exists() and time.monotonic() < deadline:
                try:
                    if status.read_text().split(") ")[1][0] == "Z":
                        break
                except FileNotFoundError:
                    break
                time.sleep(0.02)
            self.assertTrue(not status.exists() or status.read_text().split(") ")[1][0] == "Z")


class DependencyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.token = Cancellation()

    def executable(self, name, output, *, exit_code=0):
        path = self.folder / name
        path.write_text(f"#!{sys.executable}\nimport sys\nprint({output!r})\nsys.exit({exit_code})\n")
        os.chmod(path, 0o700)
        return path

    def detect(self, custom=None):
        return detect(custom or {}, self.token, search_path=str(self.folder))

    def test_missing_and_invalid_custom_path(self):
        self.assertTrue(all(r.status is Availability.MISSING for r in self.detect()))
        result = self.detect({"bchunk": str(self.folder / "missing")})[-1]
        self.assertIs(result.status, Availability.INVALID)

    def test_7zip_variant_requires_both_formats(self):
        self.executable("7zz", "7-Zip (z) 26.06\nFormats:\n 0 C... 7z 7z\nCodecs:")
        self.assertIs(self.detect()[0].status, Availability.UNSUPPORTED)
        formats = "\nFormats:\n 0 C...+ 7z 7z\n 0 C... Zip zip\nCodecs:"
        old = self.executable("7z", "7-Zip 25.01" + formats)
        self.assertIs(self.detect({"sevenzip": str(old)})[0].status, Availability.UNREVIEWED)
        supported = self.executable("7za", "7-Zip 26.06" + formats)
        result = self.detect()[0]
        self.assertIs(result.status, Availability.AVAILABLE)
        self.assertEqual(result.path, str(supported))
        self.assertEqual(result.version, "26.06")

    def test_custom_with_spaces_and_unknown_version(self):
        path = self.executable("bin chunk custom", "binchunker for Unix, version 1.2.2 by Heikki\n"
                               "Usage: bchunk [-w] <image.bin> <image.cue> <basename>", exit_code=1)
        result = self.detect({"bchunk": str(path)})[-1]
        self.assertIs(result.status, Availability.AVAILABLE)
        self.assertEqual(result.version, "1.2.2")
        self.executable("chdman", "usage: chdman commands", exit_code=1)
        self.assertIs(self.detect()[1].status, Availability.UNSUPPORTED)
        self.executable("chdman", "usage: chdman commands\ncreatecd: create a CD\ninfo: show metadata",
                        exit_code=1)
        self.assertIs(self.detect()[1].status, Availability.AVAILABLE)
        self.assertIn("createcd, info", self.detect()[1].detail)
        self.assertEqual(self.detect()[1].version, "")

    def test_timed_out_override_is_unavailable_without_masking_other_probes(self):
        path = self.folder / "slow utility"
        path.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(5)\n")
        path.chmod(0o700)
        result = self.detect({"chdman": str(path)})
        self.assertIs(result[1].status, Availability.FAILED)
        self.assertIn("timed out", result[1].detail)
        self.assertIs(result[2].status, Availability.MISSING)

    def test_probe_failure_and_refresh(self):
        path = self.executable("chdman", "unexpected", exit_code=9)
        self.assertIs(self.detect()[1].status, Availability.FAILED)
        path.unlink()
        self.assertIs(self.detect()[1].status, Availability.MISSING)
