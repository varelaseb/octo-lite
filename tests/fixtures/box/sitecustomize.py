"""Test fixture: a box disk as full as the file FAKE_DISK says, and memory as
available as the file FAKE_MEMORY says, for the command-time hook's disk and
memory warnings (spec/domains/disk.spec.html#warning,
spec/domains/memory.spec.html#warning).

On PYTHONPATH, Python imports it at start, so the hook reads the root
filesystem as a 100 GiB disk, 5% kept for root as ext4 keeps it, whose df
Use% is the number FAKE_DISK holds, and /proc/meminfo as 100 GiB of memory,
the share FAKE_MEMORY holds available; anything else there fails the read.
Every other path, and every run without them, reads the real one.
With FAKE_SPAWNS set, each process it starts is logged there, one argv a line.
With FAKE_BOUND set, each process it runs with a time bound, as the scratch
sizing runs du (disk.spec.html#warning-bound), is bounded to that many seconds.
"""

import builtins
import io
import os
import sys
from types import SimpleNamespace

_statvfs, _open = os.statvfs, builtins.open


def statvfs(path):
    disk = os.environ.get("FAKE_DISK")
    if not disk or os.fspath(path) != "/":
        return _statvfs(path)
    with open(disk) as f:
        full = int(f.read())
    blocks = 100 * 2**30 // 4096
    usable = blocks * 95 // 100
    used = usable * full // 100
    return SimpleNamespace(f_frsize=4096, f_bsize=4096, f_blocks=blocks,
                           f_bfree=blocks - used, f_bavail=usable - used)


def fake_open(file, *args, **kwargs):
    memory = os.environ.get("FAKE_MEMORY")
    if not memory or file != "/proc/meminfo":
        return _open(file, *args, **kwargs)
    with _open(memory) as f:
        share = float(f.read())
    total = 100 * 2**20
    return io.StringIO(f"MemTotal:       {total} kB\nMemFree:        0 kB\n"
                       f"MemAvailable:   {round(total * share / 100)} kB\nBuffers:        0 kB\n")


os.statvfs, builtins.open = statvfs, fake_open


def spawned(event, args):
    if event == "subprocess.Popen" and os.environ.get("FAKE_SPAWNS"):
        with open(os.environ["FAKE_SPAWNS"], "a") as f:
            f.write(" ".join(map(str, args[1])) + "\n")


sys.addaudithook(spawned)

if os.environ.get("FAKE_BOUND"):
    import subprocess

    _run = subprocess.run

    def run(*args, timeout=None, **kwargs):
        if timeout is not None:
            timeout = min(timeout, float(os.environ["FAKE_BOUND"]))
        return _run(*args, timeout=timeout, **kwargs)

    subprocess.run = run
