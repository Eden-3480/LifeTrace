"""Repeatable 40,880-row synthetic history-point comparison and cancellation."""
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread, Timer
from time import perf_counter
import ctypes
import json
import os
import tracemalloc

from activity import Store
import backup_compare
import backup_points
import year_benchmark


def _rss_sampler():
    if os.name != "nt":
        return lambda: 0
    from ctypes import wintypes as w
    class Counters(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("faults", w.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("peak_working", "working", "quota_peak_paged",
                "quota_paged", "quota_peak_nonpaged", "quota_nonpaged", "pagefile", "peak_pagefile")
        ]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = w.HANDLE
    process = kernel.GetCurrentProcess()
    getter = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    getter.argtypes = w.HANDLE, ctypes.POINTER(Counters), w.DWORD
    getter.restype = w.BOOL
    def rss():
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        return counters.working if getter(process, ctypes.byref(counters), counters.cb) else 0
    return rss


def exercise():
    with TemporaryDirectory() as root:
        # A local in-memory fixture only, with no live database or media.
        path = Path(root)
        store = Store(":memory:")
        with closing(store.db):
            year_benchmark.populate(store, date(2026, 1, 4), 96, 12)
            identity = backup_points.identify(path)
            first_password = "benchmark-synthetic-archive-first"
            second_password = "benchmark-synthetic-archive-second"
            left = backup_points.create(store, path, first_password, expected=identity)
            with store.db:
                store.db.execute("UPDATE notes SET body=? WHERE id=?", ("synthetic revision", "note-0-0"))
                store.db.execute("DELETE FROM notes WHERE id=?", ("note-0-1",))
                store.db.execute("INSERT INTO notes VALUES (?,?,?,?,?)",
                                 ("inserted", "2026-01-04", "11:30", "synthetic", "only on right"))
            right = backup_points.create(store, path, second_password, expected=identity)

        def compare(guard=None):
            return backup_compare.compare(path, left, first_password, path, right, second_password,
                                          left_expected=identity, right_expected=identity, guard=guard)

        start = perf_counter()
        result = compare()
        seconds = perf_counter()-start
        seen = {key: sum(getattr(row,key) for row in result.rows)
                for key in ("same", "changed", "left_only", "right_only", "incomparable")}
        if seen != dict(same=40878, changed=1, left_only=1, right_only=1, incomparable=0):
            raise ValueError("Synthetic comparison counts differ")
        stop_sample = Event()
        rss = _rss_sampler()
        initial_rss = rss()
        peak = [initial_rss]
        def sample():
            while not stop_sample.is_set():
                peak[0] = max(peak[0],rss())
                stop_sample.wait(.02)
        sampling = Thread(target=sample,daemon=True)
        sampling.start()
        tracemalloc.start()
        try:
            if compare() != result:
                raise ValueError("Repeated comparison differs")
            python_peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
            stop_sample.set()
            sampling.join()
        cancelled = Event()
        cancel_time = []
        def cancel():
            cancel_time.append(perf_counter())
            cancelled.set()
        def guard():
            if cancelled.is_set():
                raise InterruptedError("synthetic compare cancelled")
        trigger = Timer(.15,cancel)
        trigger.start()
        try:
            compare(guard)
        except InterruptedError:
            cancel_latency = perf_counter()-cancel_time[0]
        else:
            raise ValueError("Cancellation was not observed")
        finally:
            trigger.cancel()
            trigger.join()
        return dict(rows_per_point=40880, compare_seconds=round(seconds,3),
                    python_peak_mib=round(python_peak/1048576,2),
                    rss_start_mib=round(initial_rss/1048576,2),
                    rss_sampled_peak_mib=round(peak[0]/1048576,2),
                    rss_increment_mib=round((peak[0]-initial_rss)/1048576,2),
                    cancel_latency_ms=round(cancel_latency*1000,1), **seen)


if __name__ == "__main__":
    print(json.dumps(exercise(), sort_keys=True))
