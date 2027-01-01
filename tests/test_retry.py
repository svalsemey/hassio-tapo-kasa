"""Tests of the waits between the attempts of the background tasks.

The test announces the recoveries of the device itself, and moves the clock of
the event loop by hand.
"""

import asyncio
from functools import partial
from typing import Final

from custom_components.tapo_kasa.retry import TapoKasaRetry
import pytest

from homeassistant.core import CALLBACK_TYPE

from .loop_clock import stopped_clock

# Delays in seconds of the task under test.
DELAYS: Final = (10, 20, 40)


class Recoveries:
    """Recoveries of a device, which the test announces."""

    def __init__(self) -> None:
        """Begin without any listener."""
        self.listeners: set[CALLBACK_TYPE] = set()

    def listen(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Register a listener; return its removal."""
        self.listeners.add(listener)
        return partial(self.listeners.discard, listener)

    def announce(self) -> None:
        """Tell every listener that the device is back."""
        for listener in tuple(self.listeners):
            listener()


@pytest.fixture(name="recoveries")
def recoveries_fixture() -> Recoveries:
    """Return the recoveries the task under test follows."""
    return Recoveries()


async def _lasts(retry: TapoKasaRetry, delay: float) -> bool:
    """Tell whether a wait ends at its delay, neither sooner nor later."""
    with stopped_clock() as clock:
        wait = asyncio.create_task(retry.async_wait(delay))
        await clock.async_pass(delay - 1)
        early = wait.done()
        await clock.async_pass(1)
        late = not wait.done()
        await clock.async_pass(delay)
        await wait
    return not early and not late


async def test_delays(recoveries: Recoveries) -> None:
    """Test that the delays grow, then start again at a success and a recovery."""
    with TapoKasaRetry(recoveries.listen, DELAYS) as retry:
        assert [retry.async_failed() for _ in range(5)] == [*DELAYS, 40, 40]

        retry.async_succeeded()
        assert [retry.async_failed() for _ in range(2)] == [10, 20]

        recoveries.announce()
        assert retry.async_failed() == 10


async def test_wait_without_recovery(recoveries: Recoveries) -> None:
    """Test that a wait lasts its delay while the device does not recover."""
    with TapoKasaRetry(recoveries.listen, DELAYS) as retry:
        assert await _lasts(retry, 600)


async def test_recovery_ends_the_wait(recoveries: Recoveries) -> None:
    """Test that a recovery ends the wait under way, and that one only."""
    with TapoKasaRetry(recoveries.listen, DELAYS) as retry:
        with stopped_clock() as clock:
            wait = asyncio.create_task(retry.async_wait(600))
            await clock.async_pass(60)
            assert not wait.done()

            recoveries.announce()
            await clock.async_pass(0)
            assert wait.done()
            await wait

        assert await _lasts(retry, 600)


async def test_recovery_during_an_attempt(recoveries: Recoveries) -> None:
    """Test that a recovery met during a failed attempt ends the wait after it."""
    with TapoKasaRetry(recoveries.listen, DELAYS) as retry:
        recoveries.announce()
        delay = retry.async_failed()
        with stopped_clock() as clock:
            wait = asyncio.create_task(retry.async_wait(delay))
            await clock.async_pass(0)
            assert wait.done()
            await wait

        assert await _lasts(retry, delay)


async def test_recovery_before_a_success(recoveries: Recoveries) -> None:
    """Test that a recovery a successful attempt followed ends no wait."""
    with TapoKasaRetry(recoveries.listen, DELAYS) as retry:
        recoveries.announce()
        retry.async_succeeded()

        assert await _lasts(retry, 3600)


async def test_recoveries_followed_within_the_context(recoveries: Recoveries) -> None:
    """Test that the recoveries are only followed within the context."""
    retry = TapoKasaRetry(recoveries.listen, DELAYS)
    assert not recoveries.listeners

    with retry:
        assert len(recoveries.listeners) == 1

    assert not recoveries.listeners
