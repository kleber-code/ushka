"""`ushka run` as process 1 reaps orphans, without taking the exit status of the app's own subprocesses."""

import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

if not sys.platform.startswith("linux"):  # pragma: no cover
    pytest.skip("needs Linux", allow_module_level=True)

# A subreaper receives orphans as process 1 does, without a container.
PRELUDE = """
import ctypes, os, signal, subprocess, sys, time
assert ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
from ushka.core.init import become_init
print("before")
become_init()
"""


def _start(body: str) -> subprocess.Popen:
    code = PRELUDE + textwrap.dedent(body)
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _run(body: str) -> tuple[int, str]:
    proc = _start(body)
    out, err = proc.communicate(timeout=30)
    assert not err, err
    return proc.returncode, out


def _zombies_of(pid: int) -> int:
    found = 0
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            state, parent = stat.read_text().rpartition(")")[2].split()[:2]
        except OSError:  # it ended while we looked
            continue
        found += state == "Z" and int(parent) == pid
    return found


def test_orphans_are_reaped():
    proc = _start("""
        for _ in range(5):
            subprocess.run(["sh", "-c", "sleep 0.2 & echo $!"], stdout=subprocess.DEVNULL)
        time.sleep(1)
        print("ready", flush=True)
        time.sleep(30)
    """)
    try:
        assert proc.stdout.readline() == "before\n"
        assert proc.stdout.readline() == "ready\n"
        assert _zombies_of(proc.pid) == 0
    finally:
        proc.terminate()
        proc.communicate(timeout=10)


def test_the_app_keeps_the_exit_status_of_its_subprocesses():
    code, out = _run("""
        print([subprocess.run(["sh", "-c", f"exit {n}"]).returncode for n in range(5)])
    """)
    assert (code, out) == (0, "before\n[0, 1, 2, 3, 4]\n"), "output is written once and no status is lost"


def test_the_exit_status_is_the_one_of_the_server():
    assert _run("sys.exit(3)")[0] == 3
    assert _run("os.kill(os.getpid(), signal.SIGKILL)")[0] == 128 + signal.SIGKILL


def test_signals_reach_the_server():
    proc = _start("""
        signal.signal(signal.SIGTERM, lambda *a: sys.exit(7))
        print("ready", flush=True)
        while True:
            time.sleep(0.1)
    """)
    assert [proc.stdout.readline(), proc.stdout.readline()] == ["before\n", "ready\n"]
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) == 7
    proc.communicate()


@pytest.mark.parametrize(("pid", "calls"), [(1, 1), (4321, 0)])
def test_only_process_1_becomes_the_init(monkeypatch, pid, calls):
    pytest.importorskip("uvicorn")
    from ushka.core import server as srv

    class Ready:
        started = True

        def __init__(self, config):
            pass

        def run(self):
            pass

    seen = []
    monkeypatch.setattr(srv, "become_init", lambda: seen.append(1))
    monkeypatch.setattr(srv, "QuietServer", Ready)
    monkeypatch.setattr(os, "getpid", lambda: pid)
    srv.run_server("x:y", host="127.0.0.1", port=0, workers=1, log_config=None)
    assert len(seen) == calls
