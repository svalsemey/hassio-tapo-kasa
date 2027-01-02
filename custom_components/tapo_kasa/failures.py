"""Failures of the client as translated errors of Home Assistant.

The client raises errors of its own, which tell what went wrong with a device
without any text for the user. The helpers of this module turn one into the
arguments of a translated exception, for whatever met it: the setup of an
entry, a refresh, a write or an action, a step of the config flow, the media
source or a still of a video stream. They also tell what a failure calls for:
other credentials, a wait until the device takes logins again, or nothing but
another try.

No translated error carries anything a device sent or the user typed, beyond
the code and the name of a refused request. The module imports nothing from
Home Assistant, so it is tested alone.
"""

from math import ceil
from typing import Final, TypedDict

from .client import (
    TapoKasaAuthError,
    TapoKasaChildFailureError,
    TapoKasaChildOfflineError,
    TapoKasaCompatibilityError,
    TapoKasaConnectionError,
    TapoKasaCrossedLoginError,
    TapoKasaDeviceError,
    TapoKasaError,
    TapoKasaInvalidParamsError,
    TapoKasaLockoutError,
    TapoKasaMethodError,
    TapoKasaNoPictureError,
    TapoKasaOtherDeviceError,
    TapoKasaResponseError,
    TapoKasaStreamBusyError,
    TapoKasaStreamLockedError,
    TapoKasaUnsupportedError,
)
from .client.const import LOCKOUT_DELAY, MINUTE
from .const import DOMAIN

# Translation key of the failure of a doorbell asked to play a quick response
# it no longer has, which the select of the quick responses follows.
QUICK_RESPONSE_UNKNOWN: Final = "quick_response_unknown"

# Error code of a refused request -> translation key of the reason the code
# gives, whatever the method: the pan and tilt motor still busy, at its end
# stop or facing a masked area, a preset that no longer exists, no room for
# another preset, a request that privacy mode forbids, a memory card that is
# missing or still loading, and a quick response a doorbell no longer has,
# whose code is positive unlike the others.
_REFUSAL_KEYS: Final = {
    -64303: "motor_busy",
    -64304: "motor_end_stop",
    -64336: "motor_masked_area",
    -64302: "preset_not_found",
    -64321: "preset_not_found",
    -64306: "presets_full",
    -64324: "privacy_mode_on",
    -52409: "sd_card_missing",
    -71114: "sd_card_missing",
    -71115: "sd_card_loading",
    72102: QUICK_RESPONSE_UNKNOWN,
}

# Seconds to leave a device alone after a login another one crossed. Each
# login takes up to two requests, and some cameras suspend their logins after
# ten: the attempts must not add up to a suspension within seconds, and the
# other client gets the time to finish.
_CROSSED_DELAY: Final = 30


class TapoKasaTranslation(TypedDict):
    """Arguments that make a Home Assistant exception translated."""

    translation_domain: str
    translation_key: str
    translation_placeholders: dict[str, str]


def _lockout_seconds(err: TapoKasaLockoutError) -> int:
    """Return the seconds to wait before logins are tried again.

    The client tells them for every lockout it raises. A lockout that tells
    none, which only a caller of the client can build, waits LOCKOUT_DELAY,
    the delay the client assumes for a device that does not tell it.
    """
    return err.seconds or LOCKOUT_DELAY


def lockout_minutes(err: TapoKasaLockoutError) -> str:
    """Return the minutes to wait before logins are tried again, rounded up."""
    return str(ceil(_lockout_seconds(err) / MINUTE))


def lockout_delay(err: TapoKasaError) -> int | None:
    """Return the seconds to wait after a failure, None unless logins are suspended.

    A device that does not tell how long it suspends logins is given the
    usual duration of a suspension.
    """
    return _lockout_seconds(err) if isinstance(err, TapoKasaLockoutError) else None


def retry_delay(err: TapoKasaError, interval: float = 0) -> int | None:
    """Return the seconds to wait before another attempt, None for the usual wait.

    The end of a suspension is waited for. A login another one crossed is
    spaced from the next one, unless the seconds the caller leaves between
    its attempts anyway are more: a battery powered device is not woken up
    sooner for it.
    """
    if isinstance(err, TapoKasaCrossedLoginError):
        return _CROSSED_DELAY if interval <= _CROSSED_DELAY else None
    return lockout_delay(err)


def credentials_refused(err: TapoKasaError) -> bool:
    """Tell whether a failure calls for new credentials.

    Suspended logins do not: the device refuses every login for a while,
    whatever the credentials.
    """
    return isinstance(err, TapoKasaAuthError) and not isinstance(
        err, TapoKasaLockoutError
    )


def transient(err: TapoKasaError) -> bool:
    """Tell whether a failure may clear by itself at the next refresh.

    A device that cannot be reached, answers something unusable or refuses
    a request may do better next time; refused logins, a login scheme the
    client cannot use, a family it does not drive and another device at the
    address of the expected one stay as they are.
    """
    return isinstance(
        err, (TapoKasaConnectionError, TapoKasaResponseError, TapoKasaDeviceError)
    ) and not isinstance(err, (TapoKasaAuthError, TapoKasaOtherDeviceError))


def translation(key: str, **placeholders: str) -> TapoKasaTranslation:
    """Return the arguments of a translated error of the integration."""
    return TapoKasaTranslation(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders,
    )


def error_translation(err: TapoKasaError) -> TapoKasaTranslation:
    """Return the arguments that translate a failure of the client.

    A refusal whose code tells its reason is translated by that reason, and
    a method the device does not have, values it refuses, a request its hub
    could not complete and a video stream that brings no picture by their
    class. The placeholders are limited to the error code and the method name
    of a refused request and to the minutes of a suspension: nothing a device
    sent or the user typed.
    """
    placeholders: dict[str, str] = {}
    match err:
        case TapoKasaLockoutError():
            key = "login_suspended"
            placeholders = {"minutes": lockout_minutes(err)}
        case TapoKasaAuthError():
            key = "invalid_auth"
        case TapoKasaCrossedLoginError():
            key = "login_crossed"
        case TapoKasaChildOfflineError():
            key = "child_offline"
        case TapoKasaDeviceError(code=code) if code in _REFUSAL_KEYS:
            key = _REFUSAL_KEYS[code]
        case TapoKasaMethodError():
            key = "unsupported_setting"
        case TapoKasaInvalidParamsError(method=str() as method):
            key = "invalid_params"
            placeholders = {"method": method}
        case TapoKasaChildFailureError(method=str() as method):
            key = "child_failure"
            placeholders = {"method": method}
        case TapoKasaDeviceError(method=str() as method, code=code):
            key = "method_refused"
            placeholders = {"method": method, "code": str(code)}
        case TapoKasaDeviceError(code=code):
            key = "request_refused"
            placeholders = {"code": str(code)}
        case TapoKasaOtherDeviceError():
            key = "unexpected_device"
        case TapoKasaStreamBusyError():
            key = "stream_busy"
        case TapoKasaStreamLockedError():
            key = "stream_locked"
        case TapoKasaNoPictureError():
            key = "stream_no_picture"
        case TapoKasaConnectionError():
            key = "cannot_connect"
        case TapoKasaResponseError():
            key = "invalid_response"
        case TapoKasaCompatibilityError():
            key = "third_party_compatibility"
        case TapoKasaUnsupportedError():
            key = "unsupported_device"
        case _:
            key = "request_failed"
    return translation(key, **placeholders)
