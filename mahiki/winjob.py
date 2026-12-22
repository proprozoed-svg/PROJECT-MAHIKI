"""Windows Job Object for an opened app's whole process tree (finding #56).

Every process an opened app starts, and every process those start, belongs to the job, so one call
ends the whole tree even when the app has already started children or the parent exits. The job
is closed with KILL_ON_JOB_CLOSE, so the tree also dies if Mahiki itself crashes.

Status: written but NOT RUN. The build machine for this change is Linux, so nothing here has been
executed. Every function returns None or False when the platform is not Windows or a call fails,
and the caller then falls back to the process-group and environment-token kill used on Linux.
"""
from __future__ import annotations

import os
from typing import Any

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001


def available() -> bool:
    return os.name == "nt"


def _structs():  # imported only on Windows: ctypes.windll does not exist elsewhere
    import ctypes
    from ctypes import wintypes

    class BasicLimit(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class ExtendedLimit(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimit),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    return ctypes, wintypes, ExtendedLimit


def create_job(pid: int) -> Any | None:
    """Put the process `pid` in a new job that kills its tree on close. Returns the job handle, or None."""
    if not available():
        return None
    try:
        ctypes, wintypes, ExtendedLimit = _structs()
        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.OpenProcess.restype = wintypes.HANDLE
        job = kernel.CreateJobObjectW(None, None)
        if not job:
            return None
        info = ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                                            ctypes.byref(info), ctypes.sizeof(info))
        proc = kernel.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        if not ok or not proc:
            kernel.CloseHandle(job)
            return None
        try:
            if not kernel.AssignProcessToJobObject(job, proc):
                kernel.CloseHandle(job)
                return None
        finally:
            kernel.CloseHandle(proc)
        return job
    except Exception:  # a failed call here must not stop the app from opening; the fallback still runs
        return None


def terminate_job(job: Any | None, exit_code: int = 1) -> bool:
    """End every process in the job at once. Returns True when the call was made."""
    if not available() or not job:
        return False
    try:
        import ctypes
        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel.TerminateJobObject(job, exit_code)
        kernel.CloseHandle(job)
        return True
    except Exception:
        return False
