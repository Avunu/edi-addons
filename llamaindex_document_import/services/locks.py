# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Transaction-scoped PostgreSQL advisory locks, in place of the Frappe app's redis
locks.

PostgreSQL releases them at commit or rollback, so a job that dies cannot leave one
behind, and they need no TTL.
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

DEFAULT_WAIT_S = 30.0
_POLL_S = 0.25

# Patched by tests.
_sleep = time.sleep
_monotonic = time.monotonic


class LockTimeoutError(Exception):
    """The lock was still held by another transaction after the wait. Retryable."""


@contextmanager
def create_lock(cr: Any, key: str, *, wait_s: float = DEFAULT_WAIT_S) -> Iterator[None]:
    """Hold the advisory lock for key until the transaction ends. Raises
    LockTimeoutError after wait_s.

    The lock is not released when the block exits: it stays until the caller's next
    commit or rollback, which is what makes a check made under it hold until the record
    it guards is committed.
    """
    deadline = _monotonic() + wait_s
    while not _try_lock(cr, key):
        if _monotonic() >= deadline:
            raise LockTimeoutError(f"lock {key} is held by another job")
        _sleep(_POLL_S)
    yield


def _try_lock(cr: Any, key: str) -> bool:
    cr.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", [key])
    return bool(cr.fetchone()[0])
