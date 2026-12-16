"""A small init for ``ushka run`` when it is process 1 of a container.

Linux hands every orphaned process to process 1, which has to wait for it.
A server does not, so each orphan (a health check that timed out, a child left
behind by a subprocess) stays as a zombie until the container runs out of
process ids. Here process 1 forks: the parent only reaps and forwards signals,
and the server runs in the child. The server itself never calls ``waitpid(-1)``,
which would steal the exit status of the subprocesses your app starts.
"""

from __future__ import annotations

import os
import signal
import sys

FORWARDED = ("SIGTERM", "SIGINT", "SIGQUIT", "SIGHUP", "SIGUSR1", "SIGUSR2", "SIGTTIN", "SIGTTOU", "SIGWINCH")


def become_init() -> None:
    """Forks and returns in the child. The parent stays as the init and exits with the child's status."""
    forwarded = {getattr(signal, name) for name in FORWARDED if hasattr(signal, name)}
    watched = forwarded | {signal.SIGCHLD}
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    # Blocked before the fork, so no signal is lost between the fork and the loop.
    before = signal.pthread_sigmask(signal.SIG_BLOCK, watched)
    sys.stdout.flush()
    sys.stderr.flush()
    child = os.fork()
    if child == 0:
        os.setpgid(0, 0)  # Ctrl+C in a terminal reaches the server once, through the init
        signal.pthread_sigmask(signal.SIG_SETMASK, before)
        return
    while True:
        received = signal.sigwait(watched)
        if received != signal.SIGCHLD:
            os.kill(child, received)
            continue
        status = _reap(child)
        if status is not None:
            os._exit(status)


def _reap(child: int) -> int | None:
    """Reaps every process that ended. Returns the exit status of `child` if it was one of them."""
    status = None
    while True:
        try:
            pid, raw = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return status
        if pid == 0:
            return status
        if pid == child:
            code = os.waitstatus_to_exitcode(raw)
            status = code if code >= 0 else 128 - code  # the shell's way to say "killed by a signal"


__all__ = ["become_init"]
