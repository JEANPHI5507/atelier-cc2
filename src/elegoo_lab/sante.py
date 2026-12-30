"""The workshop runs for weeks next to the printer: gives unused memory back to the system, and tells systemd it is
alive (a frozen workshop is restarted, the print goes on: it runs inside the printer).

Reading a big G-code or a coloured model takes hundreds of MB for a few seconds. Python frees them, but the C library
keeps them for itself, per thread: after a few dozen models the process held several GB for nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import gc
import logging
import os
import socket
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)

TICK_S = 20.0
GROWTH_MB = 150  # memory taken since the last clean-up that makes a new one worthwhile
LIMIT_MB = 1200  # above this once freed memory is returned, the previews kept at hand go too
_clear: list[Callable[[], object]] = []


def a_vider(clear: Callable[[], object]) -> None:
    """Registers how to empty a cache that can be rebuilt."""
    _clear.append(clear)


def memoire_mb() -> int:
    """Memory held by this process (0 when the system does not say)."""
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 2**20
    except (OSError, ValueError, IndexError):
        return 0


def rendre() -> int:
    """Returns freed memory to the system; the memory still held, in MB."""
    gc.collect()
    with contextlib.suppress(OSError, AttributeError):  # glibc only
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    return memoire_mb()


async def menage(limit: int = LIMIT_MB) -> int:
    left = await asyncio.to_thread(rendre)
    if left > limit:
        for clear in list(
            _clear
        ):  # here, not in a thread: the pages' requests use these caches on this loop
            with contextlib.suppress(Exception):  # a cache in use: next time
                clear()
        left = await asyncio.to_thread(rendre)
        log.info("mémoire : aperçus gardés vidés, %d Mo occupés", left)
    return left


def signaler(message: str) -> bool:
    """One word to systemd (sd_notify); nothing outside a service that asks for it."""
    to = os.environ.get("NOTIFY_SOCKET")
    if not to:
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect("\0" + to[1:] if to.startswith("@") else to)
            s.send(message.encode())
    except OSError:
        return False
    return True


async def boucle() -> None:
    """Background task (app lifespan)."""
    base, last = memoire_mb(), time.monotonic()
    while True:
        signaler("WATCHDOG=1")  # sent from the event loop: a frozen loop sends nothing
        now = memoire_mb()
        if now - base > GROWTH_MB or (now > LIMIT_MB and time.monotonic() - last > 600):
            try:
                base, last = await menage(), time.monotonic()
            except Exception:  # noqa: BLE001 - the loop must survive anything
                log.exception("ménage mémoire")
        await asyncio.sleep(TICK_S)
