"""Pace of the attempts of the background tasks of a Tapo / Kasa config entry.

The event manager and the clock synchronisation reach a device outside of its
coordinator, and wait longer after each failure in a row. A device back from an
outage would otherwise be left alone until the longest of these waits ends, so
the recovery its coordinator meets ends the wait under way. The delays then
start again from the first one, since a service of the device may come back
later than its control channel.
"""

import asyncio
from collections.abc import Callable, Sequence
from contextlib import suppress
from typing import Self

from homeassistant.core import CALLBACK_TYPE, callback


class TapoKasaRetry:
    """Waits of a task between its attempts, which the recovery of its device ends.

    The recoveries are followed within the context. One met during an attempt
    that fails ends the wait that follows, since the attempt may have started
    before the device was back.
    """

    _unlisten: CALLBACK_TYPE

    def __init__(
        self,
        listen: Callable[[CALLBACK_TYPE], CALLBACK_TYPE],
        delays: Sequence[float],
    ) -> None:
        """Prepare the waits of a task.

        The first argument registers a listener of the recoveries of the device
        and returns its removal. The last delay repeats while the failures last.
        """
        self._listen = listen
        self._delays = delays
        # Set by a recovery, until an attempt succeeds or a wait ends.
        self._recovered = asyncio.Event()
        # Failures in a row since the last success or the last recovery.
        self._failures = 0

    def __enter__(self) -> Self:
        """Follow the recoveries of the device."""
        self._unlisten = self._listen(self._async_recovered)
        return self

    def __exit__(self, *_: object) -> None:
        """Stop following the recoveries of the device."""
        self._unlisten()

    @callback
    def _async_recovered(self) -> None:
        """Start the delays again and end the wait under way, or the next one."""
        self._failures = 0
        self._recovered.set()

    @callback
    def async_succeeded(self) -> None:
        """Forget the failures, and the recovery a successful attempt followed."""
        self._failures = 0
        self._recovered.clear()

    @callback
    def async_failed(self) -> float:
        """Count a failure; return the delay before the next attempt."""
        self._failures += 1
        return self._delays[min(self._failures, len(self._delays)) - 1]

    async def async_wait(self, delay: float) -> None:
        """Wait for a delay in seconds, or until the device recovers."""
        with suppress(TimeoutError):
            async with asyncio.timeout(delay):
                await self._recovered.wait()
        self._recovered.clear()
