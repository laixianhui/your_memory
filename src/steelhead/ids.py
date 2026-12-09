"""UUIDv7 helpers for event ids."""

from __future__ import annotations

import os
import time
import uuid


def uuid7() -> str:
    """Return a time-ordered UUIDv7 string.

    Layout: 48-bit unix milliseconds, 4-bit version, 12-bit rand_a,
    2-bit variant, 62-bit rand_b.
    """

    timestamp = int(time.time() * 1000) & ((1 << 48) - 1)
    rand_a = int.from_bytes(os.urandom(2), "big") & 0x0FFF
    rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)
    value = (timestamp << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    return str(uuid.UUID(int=value))
