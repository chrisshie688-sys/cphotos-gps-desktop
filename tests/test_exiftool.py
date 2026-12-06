from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import deque
from io import StringIO
from pathlib import Path
from queue import Queue

from PIL import Image

from cphotos_gps.exiftool import ExifToolSession, minor_only_write_failure, resolve_exiftool


class BlockingLineStream:
    def __init__(self) -> None:
        self.lines: Queue[str | None] = Queue()

    def feed(self, *lines: str) -> None:
        for line in lines:
            self.lines.put(line)

    def close(self) -> None:
        self.lines.put(None)

    def __iter__(self) -> BlockingLineStream:
        return self

    def __next__(self) -> str:
        line = self.lines.get(timeout=2)
        if line is None:
            raise StopIteration
        return line


class FakeProcess:
    def __init__(self) -> None:
        self.stdin = StringIO()
        self.stdout = BlockingLineStream()
        self.stderr = BlockingLineStream()
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode


DRIVER = """import os,signal,sys
from cphotos_gps.exiftool import ExifToolSession, resolve_exiftool
session = ExifToolSession(resolve_exiftool())
print(session.process.pid, flush=True)
os._exit(91) if sys.argv[1] == "exit" else os.kill(os.getpid(), signal.SIGKILL)
"""


def ended(pid: int, timeout: float = 10) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


@unittest.skipIf(os.name == "nt", "the parent-exit relay is POSIX only")
class ExifToolProcessLifetimeTests(unittest.TestCase):
    def test_exiftool_ends_when_parent_dies_without_closing_the_session(self) -> None:
        for how in ("exit", "kill"):
            with self.subTest(how=how):
                completed = subprocess.run(
                    [sys.executable, "-c", DRIVER, how], capture_output=True, text=True, timeout=30
                )
                self.assertIn(completed.returncode, (91, -signal.SIGKILL), completed.stderr)
                pid = int(completed.stdout)
                try:
                    self.assertTrue(ended(pid), "ExifTool outlived the process that started it")
                finally:
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGTERM)

    def test_close_ends_every_helper_and_can_repeat(self) -> None:
        session = ExifToolSession(resolve_exiftool())
        pid, relay = session.process.pid, session._relay
        session.close()
        session.close()
        self.assertIsNotNone(session.process.returncode)
        self.assertIsNotNone(relay.returncode, "the relay must be reaped, not left as a zombie")
        self.assertTrue(ended(pid))

    def test_close_survives_a_broken_command_pipe(self) -> None:
        session = ExifToolSession(resolve_exiftool())
        session._relay.stdin.close()
        session.close()
        self.assertIsNotNone(session.process.returncode)
        self.assertIsNotNone(session._relay.returncode)

    def test_commands_work_through_the_relay(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "相片 一.jpg"
            Image.new("RGB", (32, 24)).save(path)
            with ExifToolSession(resolve_exiftool()) as session:
                session.write_gps(str(path), 25.0, 121.5)
                record = session.extract([str(path)])[0][0]
            self.assertAlmostEqual(record["GPSLatitude"], 25.0)
            self.assertAlmostEqual(record["GPSLongitude"], 121.5)


class ExifToolSessionTests(unittest.TestCase):
    def test_execute_waits_for_delayed_stderr_ready_marker(self) -> None:
        process = FakeProcess()
        process.stdout.feed(
            "0 image files updated\n",
            "1 files weren't updated due to errors\n",
            "{ready1}\n",
        )
        session = object.__new__(ExifToolSession)
        session.executable = ("fake-exiftool",)
        session.process = process  # type: ignore[assignment]
        session._token = 0
        session._warnings = deque(maxlen=10_000)
        session._stderr_ready = set()
        session._stderr_condition = threading.Condition()
        session._stderr_thread = threading.Thread(target=session._read_stderr, daemon=True)
        session._stderr_thread.start()

        def delayed_stderr() -> None:
            time.sleep(0.05)
            process.stderr.feed(
                "Warning: [minor] Possibly incorrect maker notes offsets\n",
                "Error: [minor] IFD1 pointer references previous directory\n",
                "__CPHOTOS_STDERR_READY_1__\n",
            )

        producer = threading.Thread(target=delayed_stderr)
        producer.start()
        output, warnings = session.execute(["photo.jpg"])
        producer.join(timeout=1)
        process.stderr.close()

        self.assertIn("0 image files updated", output)
        self.assertEqual(len(warnings), 2)
        self.assertIn("Error: [minor]", warnings[1])
        self.assertIn("-echo4\n__CPHOTOS_STDERR_READY_1__\n", process.stdin.getvalue())

    def test_minor_only_failure_is_retried_with_ignore_minor_errors(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source.jpg"
            output_path = Path(temporary) / "output.jpg"
            source.write_bytes(b"jpeg")
            calls: list[list[str]] = []

            session = object.__new__(ExifToolSession)

            def execute(arguments: list[str]) -> tuple[str, list[str]]:
                calls.append(list(arguments))
                if len(calls) == 1:
                    return (
                        "0 image files updated\n1 files weren't updated due to errors",
                        [
                            "Warning: [minor] Possibly incorrect maker notes offsets",
                            "Error: [minor] IFD1 pointer references previous InteropIFD directory",
                        ],
                    )
                return (
                    "1 image files created",
                    ["Warning: IFD1 pointer references previous InteropIFD directory"],
                )

            session.execute = execute  # type: ignore[method-assign]
            result = session.write_gps(
                str(source),
                -37.8142454,
                144.9631732,
                output_path=str(output_path),
            )

            self.assertEqual(result[0], "1 image files created")
            self.assertEqual(len(calls), 2)
            self.assertNotIn("-m", calls[0])
            self.assertEqual(calls[1][0], "-m")
            self.assertEqual(calls[1][1:], calls[0])

    def test_non_minor_error_is_not_retried(self) -> None:
        calls: list[list[str]] = []
        session = object.__new__(ExifToolSession)

        def execute(arguments: list[str]) -> tuple[str, list[str]]:
            calls.append(list(arguments))
            return (
                "0 image files updated\n1 files weren't updated due to errors",
                ["Error: Not a valid JPEG"],
            )

        session.execute = execute  # type: ignore[method-assign]
        result = session.write_gps("bad.jpg", 1.0, 2.0, output_path="out.jpg")

        self.assertEqual(result[0], "0 image files updated\n1 files weren't updated due to errors")
        self.assertEqual(len(calls), 1)

    def test_minor_classifier_rejects_mixed_error_severity(self) -> None:
        self.assertFalse(
            minor_only_write_failure(
                "0 image files updated\n1 files weren't updated due to errors",
                [
                    "Error: [minor] IFD1 pointer references previous directory",
                    "Error: Not a valid JPEG",
                ],
            )
        )


if __name__ == "__main__":
    unittest.main()


def windows_process_ended(pid: int, timeout: float = 10) -> bool:
    """os.kill(pid, 0) would terminate a Windows process, so wait on a handle instead."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return True  # Already gone.
    try:
        return kernel32.WaitForSingleObject(handle, int(timeout * 1000)) == 0
    finally:
        kernel32.CloseHandle(handle)


GRANDCHILD = """import subprocess,sys,time
child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(120)'])
print(child.pid,flush=True)
time.sleep(120)
"""


@unittest.skipUnless(os.name == "nt", "Job Objects are a Windows feature")
class WindowsJobObjectTests(unittest.TestCase):
    def test_closing_the_job_ends_the_process_and_its_children(self) -> None:
        import ctypes
        from ctypes import wintypes

        from cphotos_gps import exiftool

        job = exiftool.create_kill_on_close_job()
        process = exiftool.popen_in_job(job, [sys.executable, "-c", GRANDCHILD],
                                        stdout=subprocess.PIPE, text=True)
        try:
            # The child runs (it was resumed) and its own child joined the job too,
            # like perl.exe under the exiftool.exe launcher.
            grandchild = int(process.stdout.readline())
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
            inside = wintypes.BOOL()
            self.assertTrue(kernel32.IsProcessInJob(int(process._handle), job, ctypes.byref(inside)))
            self.assertTrue(inside.value)
            self.assertFalse(windows_process_ended(process.pid, timeout=0.2))
        finally:
            # What Windows does for the app when Task Manager ends it.
            ctypes.WinDLL("kernel32").CloseHandle(wintypes.HANDLE(job))
        self.assertIsNotNone(process.wait(timeout=10))
        self.assertTrue(windows_process_ended(grandchild))
        process.stdout.close()

    def test_exiftool_session_runs_inside_the_app_job(self) -> None:
        import ctypes
        from ctypes import wintypes

        from cphotos_gps import exiftool

        fake = [sys.executable, "-c", "import sys\nfor line in sys.stdin:\n    if line.strip()=='False':break"]
        session = ExifToolSession(fake)
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
            inside = wintypes.BOOL()
            self.assertTrue(kernel32.IsProcessInJob(int(session.process._handle), exiftool._exiftool_job(),
                                                    ctypes.byref(inside)))
            self.assertTrue(inside.value)
        finally:
            session.close()
        self.assertIsNotNone(session.process.returncode)


class WindowsJobObjectPortabilityTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "checks the POSIX path")
    def test_posix_sessions_never_touch_job_objects(self) -> None:
        from unittest.mock import patch

        from cphotos_gps import exiftool

        with patch.object(exiftool, "popen_in_job", side_effect=AssertionError("Windows only")):
            fake = [sys.executable, "-c", "import sys\nfor line in sys.stdin:\n    if line.strip()=='False':break"]
            with ExifToolSession(fake) as session:
                self.assertIsNone(session.process.poll())
