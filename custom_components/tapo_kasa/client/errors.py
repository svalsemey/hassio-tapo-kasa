"""Exceptions raised by the Tapo / Kasa client.

Every failure the client reports derives from TapoKasaError, so a caller can
catch the whole family at once or react to one branch: the device cannot be
reached, its answer cannot be used, it refused a request with an error code,
or it belongs to a family the client does not handle.

The text of an exception is fixed by its class and never contains anything
received from a device or typed by the user. What a caller needs to react is
carried by attributes instead: the error code and the method of a refused
request, the remaining seconds of a lockout, the name of an encryption scheme.

A device refusing one method does so with a code whose meaning depends on
where it appears: refusal() turns the code of a method answered by the
device itself, or relayed by its hub, into the error of its class. A method
the device does not have, parameters it does not accept, a failure of that
request only and a request sent again too soon each have their own class,
so that none of them is taken for a lost session or for a device the client
cannot handle.

Three failures tell that a request ran nothing on the device, which makes it
safe to send again, a write included: a connection the device refused to
open, a request it turned down for a session it no longer knows, in a way
that leaves no doubt about it, and a login another one crossed, before the
request was sent. Each has its own class, beneath the failures of the
connection for the first and the lost sessions for the others.
"""

from typing import ClassVar, Final, override

from .const import (
    FAILURE_CODES,
    INVALID_PARAMS_CODES,
    METHOD_CODES,
    RATE_CODES,
    RELAY_INVALID_PARAMS_CODES,
    RELAY_METHOD_CODES,
)


class TapoKasaError(Exception):
    """Report a failure of the client; base of the whole hierarchy."""

    # Text rendered by str() for the class, free of any device data.
    _text: ClassVar[str] = "Request to the device failed"

    @override
    def __str__(self) -> str:
        """Return the fixed text of the class."""
        return self._text


class TapoKasaConnectionError(TapoKasaError):
    """Report a device that is unreachable, refuses or resets the connection."""

    _text = "Connection to the device failed"


class TapoKasaRefusedError(TapoKasaConnectionError):
    """Report a device that refused to open a connection.

    Nothing reached the device: it turned the connection down before any
    byte of the request was written, so sending the request again cannot
    run it twice. A device that resets its connections refuses new ones for
    a few seconds afterwards.
    """

    _text = "Connection refused by the device"


class TapoKasaOtherDeviceError(TapoKasaConnectionError):
    """Report an address at which another device answers than the one expected.

    The network gave the address of the device to another one, which takes
    the same credentials when both belong to one account. The device itself
    is out of reach, and nothing the other one answers is about it.
    """

    _text = "Another device answers at the address of the device"


class TapoKasaTimeoutError(TapoKasaConnectionError, TimeoutError):
    """Report a device that did not answer within the time limit.

    The class also derives from the built-in TimeoutError, so handlers written
    for generic timeouts catch it.
    """

    _text = "No answer from the device within the time limit"


class TapoKasaStreamBusyError(TapoKasaConnectionError):
    """Report a video stream the device does not serve to one more viewer.

    A device plays a stream to a few viewers at once. It closes the
    connection of the next one, or refuses it with a status, once the login
    is accepted and the stream is described. A place is free again as soon
    as another viewer leaves.
    """

    _text = "The device serves no more viewers"


class TapoKasaStreamLockedError(TapoKasaConnectionError):
    """Report a device that serves its video to nobody after refused logins.

    Too many wrong logins in a row lock the service of the streams: it turns
    every request down for a while, whatever the account, and tells so in its
    answer. Nobody knows how long it lasts, requests made meanwhile may make
    it longer, and a restart of the device ends it.
    """

    _text = "The device locked its video after refused logins"


class TapoKasaNoPictureError(TapoKasaConnectionError):
    """Report a video stream that opened but brings no picture.

    The session holds, and sound may even come through, yet the device has
    sent no picture for several seconds. A new session may bring them back.
    """

    _text = "The device sends no picture"


class TapoKasaResponseError(TapoKasaError):
    """Report an unexpected HTTP status or an answer that cannot be decoded."""

    _text = "Unexpected answer from the device"


class TapoKasaDeviceError(TapoKasaError):
    """Report a request the device refused with an error code.

    The code is 0 when the failure comes without one, which happens for the
    subclasses raised on a lost session, a failed handshake proof or a
    request the client refuses to send.
    """

    _text = "Request refused by the device"

    def __init__(self, *, code: int = 0, method: str | None = None) -> None:
        """Store the error code and the name of the method that failed."""
        super().__init__()
        self.code = code
        self.method = method

    @override
    def __str__(self) -> str:
        """Name the method and the code, or return the fixed text without a code."""
        return (
            f"{self.method or 'Request'} failed with code {self.code}"
            if self.code
            else self._text
        )


class TapoKasaRetryableError(TapoKasaDeviceError):
    """Report a failure that a new session and another attempt can clear."""

    _text = "Session lost or refused by the device"


class TapoKasaSessionLostError(TapoKasaRetryableError):
    """Report a request the device turned down, before running it, for its session.

    The device no longer knows the session the request came in, and tells
    it in a way that leaves no doubt that it ran nothing of the request, so
    that even a write can be sent again on a new session.
    """

    _text = "Session no longer known by the device"


class TapoKasaCrossedLoginError(TapoKasaSessionLostError):
    """Report a login the device did not let go on, as when another one crosses it.

    The device answered without the proof that it knows the password, or
    refused the digest after a proof that matched, as it does when another
    client logs in meanwhile. Neither tells anything about the password, and
    the request that needed the session was not sent yet, so that even a
    write can be sent again after a new login.
    """

    _text = "Login crossed by another one on the device"


class TapoKasaRateError(TapoKasaRetryableError):
    """Report a request refused because the same one came less than a second before.

    Another attempt after a pause clears it, without a new session.
    """

    _text = "Request repeated too soon"


class TapoKasaMethodError(TapoKasaDeviceError):
    """Report a method the device, or the device its hub relays to, does not have.

    It concerns that method only: the session holds and the device stays
    supported.
    """

    _text = "Method not supported by the device"


class TapoKasaInvalidParamsError(TapoKasaDeviceError):
    """Report parameters the device refused for a method it has."""

    _text = "Parameters refused by the device"


class TapoKasaChildFailureError(TapoKasaDeviceError):
    """Report a method that failed on the device for this request only.

    A hub reports it for a paired device that did not answer in time, as a
    camera does for a request it could not complete; the next poll asks
    again.
    """

    _text = "Request failed on the device"


class TapoKasaAuthError(TapoKasaDeviceError):
    """Report credentials the device refused."""

    _text = "Credentials refused by the device"


class TapoKasaLockoutError(TapoKasaAuthError):
    """Report a device that suspended logins after too many failures.

    The seconds left before the device accepts a login again are 0 when its
    answer does not tell them. The transport never lets such a lockout
    leave the client: it raises one with the seconds left of the suspension
    it remembers instead. Such a lockout says so, since it tells nothing new
    about the device.
    """

    _text = "Logins temporarily suspended by the device"

    def __init__(
        self,
        *,
        seconds: int = 0,
        code: int = 0,
        method: str | None = None,
        remembered: bool = False,
    ) -> None:
        """Store the seconds left of the suspension, and whether they are remembered."""
        super().__init__(code=code, method=method)
        self.seconds = seconds
        self.remembered = remembered


class TapoKasaChildOfflineError(TapoKasaDeviceError):
    """Report a write refused because the hub reports the child offline."""

    _text = "Child device offline"


class TapoKasaDroppedError(TapoKasaError):
    """Report a query dropped without any traffic.

    The turn of a slow read came too late, or the connection was closed
    before the turn of the query. Nothing was asked of the device: the reads
    stay due for the next refresh, and the error tells neither that the
    device answers nor that it fails.
    """

    _text = "Request dropped before it was sent"


class TapoKasaCompatibilityError(TapoKasaError):
    """Report a handshake refused by a device whose third-party access is off.

    The credentials are not known to be wrong: the device turns down the
    handshake itself until the third-party compatibility setting of the
    vendor app lets the client in.
    """

    _text = "Handshake refused by the device"


class TapoKasaUnsupportedError(TapoKasaError):
    """Report a device family or an encryption scheme the client cannot handle."""

    _text = "Device not supported"

    def __init__(self, *, scheme: str | None = None) -> None:
        """Store the encryption scheme the device announced, when that is the cause."""
        super().__init__()
        self.scheme = scheme


# Class of the refusal of a method the device itself answers, by error code.
_DIRECT_REFUSALS: Final = {
    **dict.fromkeys(METHOD_CODES, TapoKasaMethodError),
    **dict.fromkeys(INVALID_PARAMS_CODES, TapoKasaInvalidParamsError),
    **dict.fromkeys(FAILURE_CODES, TapoKasaChildFailureError),
    **dict.fromkeys(RATE_CODES, TapoKasaRateError),
}

# Class of the refusal of a method a hub relays to a paired device, by error
# code.
_RELAYED_REFUSALS: Final = {
    **dict.fromkeys(RELAY_METHOD_CODES, TapoKasaMethodError),
    **dict.fromkeys(RELAY_INVALID_PARAMS_CODES, TapoKasaInvalidParamsError),
    **dict.fromkeys(FAILURE_CODES, TapoKasaChildFailureError),
    **dict.fromkeys(RATE_CODES, TapoKasaRateError),
}


def refusal(
    code: int, method: str | None = None, *, relayed: bool = False
) -> TapoKasaDeviceError:
    """Return the error of a method refused with a code, of the class the code tells.

    The code is read from the answer of that method alone, either from the
    device itself or, with relayed, from the device its hub relays to. A code
    of no known class gives a plain TapoKasaDeviceError.
    """
    return (_RELAYED_REFUSALS if relayed else _DIRECT_REFUSALS).get(
        code, TapoKasaDeviceError
    )(code=code, method=method)
