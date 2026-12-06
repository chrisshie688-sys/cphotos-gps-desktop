from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Any, Sequence


TAGS = (
    "FileType",
    "MIMEType",
    "Make",
    "Model",
    "Software",
    "SubSecDateTimeOriginal",
    "DateTimeOriginal",
    "OffsetTimeOriginal",
    "CreateDate",
    "CreationDate",
    "MediaCreateDate",
    "GPSLatitude",
    "GPSLongitude",
    "GPSAltitude",
    "GPSCoordinates",
    "ImageDescription",
    "UserComment",
    "Title",
    "Subject",
    "Keywords",
    "SpecialType",
    "ScreenCaptureType",
    "ContentIdentifier",
    "MediaGroupUUID",
    "Duration",
    "ImageWidth",
    "ImageHeight",
    "ImageDataHash",
    "Orientation",
    "Error",
    "Warning",
)


MINOR_ERROR_PATTERN = re.compile(r"^Error:\s*\[minor\]", re.IGNORECASE)
STDERR_READY_PREFIX = "__CPHOTOS_STDERR_READY_"


def minor_only_write_failure(output: str, warnings: Sequence[str]) -> bool:
    """Return True only when ExifTool refused a write solely for minor errors."""

    refused = (
        "0 image files updated" in output
        or "0 image files created" in output
        or "files weren't updated due to errors" in output
    )
    error_lines = [line.strip() for line in warnings if line.strip().startswith("Error:")]
    return refused and bool(error_lines) and all(
        MINOR_ERROR_PATTERN.match(line) is not None for line in error_lines
    )


def resolve_exiftool(configured: str | None = None) -> tuple[str, ...]:
    candidates = [configured, os.environ.get("CPHOTOS_EXIFTOOL"), shutil.which("exiftool")]
    if getattr(sys, 'frozen', False):
        bundled_root = Path(sys._MEIPASS) / 'exiftool'
        candidates[1:1] = [str(bundled_root / 'exiftool.exe'), str(bundled_root / 'exiftool')]
    bundled = Path(__file__).resolve().parents[2] / "exiftool" / "exiftool"
    candidates.append(str(bundled))
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).expanduser()
        if path.is_file():
            if os.access(path, os.X_OK):
                return (str(path.resolve()),)
            return ("perl", str(path.resolve()))
        executable = shutil.which(candidate)
        if executable:
            return (executable,)
    raise FileNotFoundError(
        "ExifTool was not found. Set exiftool_path in config or CPHOTOS_EXIFTOOL."
    )


# The leading newline ends any argument a dying parent had only half written.
RELAY_COMMAND = ("/bin/sh", "-c", r"/bin/cat; printf '\n-stay_open\nFalse\n'")

CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_job_lock = threading.Lock()
_job = None


def _kernel32():
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.OpenThread.restype = wintypes.HANDLE
    kernel32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.ResumeThread.restype = wintypes.DWORD
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel32


def create_kill_on_close_job() -> int:
    """A Windows Job Object that ends every process in it once its last handle closes.

    The app never closes its handle, so Windows closes it when the app ends for
    any reason, including Task Manager. ExifTool and its perl.exe child then
    end too instead of locking the install folder.
    """
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel32 = _kernel32()
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                            ctypes.byref(limits), ctypes.sizeof(limits)):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(job)
        raise ctypes.WinError(error)
    return job


def _resume_process(pid: int) -> None:
    """Resume the threads of a process started with CREATE_SUSPENDED."""
    import ctypes
    from ctypes import wintypes

    class ThreadEntry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
                    ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", wintypes.LONG),
                    ("tpDeltaPri", wintypes.LONG), ("dwFlags", wintypes.DWORD)]

    kernel32 = _kernel32()
    kernel32.Thread32First.argtypes = kernel32.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x4, 0)  # TH32CS_SNAPTHREAD
    if snapshot in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    resumed = 0
    try:
        entry = ThreadEntry()
        entry.dwSize = ctypes.sizeof(entry)
        found = kernel32.Thread32First(snapshot, ctypes.byref(entry))
        while found:
            if entry.th32OwnerProcessID == pid:
                thread = kernel32.OpenThread(0x0002, False, entry.th32ThreadID)  # THREAD_SUSPEND_RESUME
                if thread:
                    if kernel32.ResumeThread(thread) != 0xFFFFFFFF:
                        resumed += 1
                    kernel32.CloseHandle(thread)
            found = kernel32.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    if not resumed:
        raise OSError(f"Could not resume process {pid}")


def popen_in_job(job: int | None, command: Sequence[str], **options: Any) -> subprocess.Popen[Any]:
    """Start a process inside a Job Object before it can run or start children."""
    flags = options.pop("creationflags", 0) | CREATE_SUSPENDED
    process = subprocess.Popen(command, creationflags=flags, **options)
    try:
        # A failed assignment (a locked-down Windows) still runs ExifTool, only
        # without the safety net, as in earlier versions.
        if job:
            _kernel32().AssignProcessToJobObject(job, int(process._handle))
        _resume_process(process.pid)
    except BaseException:
        process.kill()
        process.wait()
        raise
    return process


def _exiftool_job() -> int | None:
    global _job
    with _job_lock:
        if _job is None:
            try:
                _job = create_kill_on_close_job()
            except OSError:
                _job = 0  # Not available; ExifTool still runs, as in earlier versions.
        return _job or None


class ExifToolSession:
    """One persistent ExifTool process using the official stay_open protocol."""

    def __init__(self, executable: Sequence[str]) -> None:
        self.executable = tuple(executable)
        self._relay = self._start_relay()
        options: dict[str, Any] = dict(
            stdin=self._relay.stdout if self._relay else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        command = [*self.executable, "-stay_open", "True", "-@", "-"]
        try:
            if os.name == 'nt':
                # Windows has no relay: a Job Object ends ExifTool if the app is killed.
                self.process = popen_in_job(_exiftool_job(), command,
                                            creationflags=subprocess.CREATE_NO_WINDOW, **options)
            else:
                self.process = subprocess.Popen(command, **options)
        except BaseException:
            if self._relay:
                self._relay.stdin.close()
                self._relay.stdout.close()
                self._relay.wait()
            raise
        if self._relay:
            # Only ExifTool may hold the read end, or a dead reader would go unnoticed.
            self._relay.stdout.close()
            self.process.stdin = self._relay.stdin
        if not self.process.stdin or not self.process.stdout or not self.process.stderr:
            raise RuntimeError("Failed to open ExifTool pipes")
        self._token = 0
        self._warnings: deque[str] = deque(maxlen=10_000)
        self._stderr_ready: set[str] = set()
        self._stderr_condition = threading.Condition()
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stderr_thread.start()

    @staticmethod
    def _start_relay() -> subprocess.Popen[str] | None:
        # ExifTool keeps polling a closed -@ pipe forever, so a parent that dies
        # before close() would leave it running. The relay outlives the parent
        # just long enough to send the official stop command once its pipe closes.
        if os.name == 'nt':
            return None
        return subprocess.Popen(
            RELAY_COMMAND,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            stripped = line.rstrip()
            if stripped:
                with self._stderr_condition:
                    if stripped.startswith(STDERR_READY_PREFIX):
                        self._stderr_ready.add(stripped)
                    else:
                        self._warnings.append(stripped)
                    self._stderr_condition.notify_all()

    def _drain_warnings(self) -> list[str]:
        with self._stderr_condition:
            warnings = list(self._warnings)
            self._warnings.clear()
        return warnings

    def _wait_for_stderr(self, marker: str) -> list[str]:
        """Wait until stderr has delivered every diagnostic for this command."""

        with self._stderr_condition:
            ready = self._stderr_condition.wait_for(
                lambda: marker in self._stderr_ready or self.process.poll() is not None,
                timeout=10,
            )
            if marker in self._stderr_ready:
                self._stderr_ready.remove(marker)
                warnings = list(self._warnings)
                self._warnings.clear()
                return warnings
        if not ready:
            raise RuntimeError("ExifTool stderr ended before the ready marker")
        raise RuntimeError(f"ExifTool exited with code {self.process.returncode}")

    def extract(self, paths: Sequence[str]) -> tuple[list[dict[str, Any]], list[str]]:
        if not paths:
            return [], []
        if self.process.poll() is not None:
            raise RuntimeError(f"ExifTool exited with code {self.process.returncode}")
        self._drain_warnings()
        self._token += 1
        token = self._token
        stderr_ready = f"{STDERR_READY_PREFIX}{token}__"
        arguments = ["-json", "-n", "-charset", "filename=UTF8"]
        arguments.extend(f"-{tag}" for tag in TAGS)
        arguments.extend(paths)
        arguments.extend(["-echo4", stderr_ready])
        assert self.process.stdin is not None
        assert self.process.stdout is not None
        for argument in arguments:
            self.process.stdin.write(argument + "\n")
        self.process.stdin.write(f"-execute{token}\n")
        self.process.stdin.flush()

        ready = f"{{ready{token}}}"
        output: list[str] = []
        for line in self.process.stdout:
            if line.rstrip() == ready:
                break
            output.append(line)
        else:
            raise RuntimeError("ExifTool output ended before the ready marker")
        text = "".join(output).strip()
        records = json.loads(text) if text else []
        if not isinstance(records, list):
            raise RuntimeError("ExifTool returned an unexpected JSON payload")
        return records, self._wait_for_stderr(stderr_ready)

    def execute(self, arguments: Sequence[str]) -> tuple[str, list[str]]:
        if self.process.poll() is not None:
            raise RuntimeError(f"ExifTool exited with code {self.process.returncode}")
        if any("\n" in argument or "\r" in argument for argument in arguments):
            raise ValueError("ExifTool arguments cannot contain newlines")
        self._drain_warnings()
        self._token += 1
        token = self._token
        stderr_ready = f"{STDERR_READY_PREFIX}{token}__"
        assert self.process.stdin is not None
        assert self.process.stdout is not None
        for argument in [*arguments, "-echo4", stderr_ready]:
            self.process.stdin.write(argument + "\n")
        self.process.stdin.write(f"-execute{token}\n")
        self.process.stdin.flush()
        ready = f"{{ready{token}}}"
        output: list[str] = []
        for line in self.process.stdout:
            if line.rstrip() == ready:
                break
            output.append(line)
        else:
            raise RuntimeError("ExifTool output ended before the ready marker")
        return "".join(output).strip(), self._wait_for_stderr(stderr_ready)

    def write_gps(
        self,
        path: str,
        latitude: float,
        longitude: float,
        *,
        output_path: str | None = None,
    ) -> tuple[str, list[str]]:
        arguments = [
            "-charset",
            "filename=UTF8",
            "-P",
            f"-GPSPosition={latitude:.8f}, {longitude:.8f}",
        ]
        if output_path is None:
            arguments.append("-overwrite_original_in_place")
        else:
            arguments.extend(["-o", output_path])
        arguments.append(path)
        output, warnings = self.execute(arguments)
        if not minor_only_write_failure(output, warnings):
            return output, warnings

        # ExifTool deliberately refuses malformed metadata by default.  Its
        # documented -m option permits a retry only for errors explicitly
        # classified as [minor].  The caller still verifies the GPS values and
        # JPEG image-data hash before deleting the transactional source backup.
        return self.execute(["-m", *arguments])

    def close(self) -> None:
        if self.process.poll() is not None:
            self._close_streams()
            return
        assert self.process.stdin is not None
        try:
            self.process.stdin.write("-stay_open\nFalse\n")
            self.process.stdin.flush()
        except (OSError, ValueError):
            pass  # The pipe is gone; the wait below still ends ExifTool.
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=5)
        finally:
            self._close_streams()

    def _close_streams(self) -> None:
        # Repeated short-lived writer sessions must not leak pipes/file descriptors.
        self._stderr_thread.join(timeout=2)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        if self._relay:
            try:
                self._relay.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._relay.kill()
                self._relay.wait()

    def __enter__(self) -> ExifToolSession:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
