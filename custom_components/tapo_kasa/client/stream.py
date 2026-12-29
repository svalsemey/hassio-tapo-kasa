"""Video streams of a device and their RTSP addresses.

A mains powered camera or doorbell serves its video over RTSP, on a port of
its own and under an account of its own: the camera account the user creates
for the device in the Tapo app. That account is neither the TP-Link account
nor the administrator the control channel logs in as, and a device without
it serves no stream at all.

Each lens is served twice, in high and in standard definition, under a path
that is the same on every model. This module is the one place that knows
those paths and how the address of a stream of a device is put together.

A session of the client logs in by itself, and its address names no account.
Another program that opens a stream takes the camera account from the address,
which is then a secret as a whole: it is built on demand, handed to that
program and never logged nor kept.
"""

from enum import StrEnum
from typing import Final
from urllib.parse import quote

from .models import TapoKasaCredentials

# TCP port on which a device serves its video streams.
RTSP_PORT: Final = 554


class TapoKasaStream(StrEnum):
    """Stream a device serves, valued by its path on the RTSP port.

    The second lens is the fixed or telephoto one of a dual-lens camera; a
    camera with a single lens only serves the two streams of the main one.
    """

    HD = "stream1"
    SD = "stream2"
    SECOND_HD = "stream6"
    SECOND_SD = "stream7"


def rtsp_url(
    host: str, account: TapoKasaCredentials | None, stream: str, port: int = RTSP_PORT
) -> str:
    """Return the RTSP address of a stream of a device, by the path of the stream.

    The camera account is included when it is given. Its name and its password
    are percent-encoded in full, so that no character of theirs is read as a
    separator of the address, and an IPv6 host is written between brackets.
    """
    login = (
        f"{quote(account.username, safe='')}:{quote(account.password, safe='')}@"
        if account
        else ""
    )
    return f"rtsp://{login}{f'[{host}]' if ':' in host else host}:{port}/{stream}"
