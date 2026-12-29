"""Digest challenges of the devices, and the headers that answer them.

Two services of a device ask for a login with an HTTP digest: the media
service, in an exchange that looks like HTTP, and the video streams, in RTSP.
Both send a challenge made of name and value pairs, and take back a header
that repeats some of them next to a hash that proves the password. This
module is the one place that reads those pairs and writes that header.

The services differ by what they hash and by how they write it. The media
service takes a hashed form of the password and pairs separated by a bare
comma, the streams the password of the camera account as the user typed it.
The caller therefore hands in the secret, the request the answer is for, the
number the client draws and the separator, and the challenge tells the rest:
the algorithm, and whether the answer covers a count of the requests and the
number of the client, as every firmware but the oldest asks.

A challenge comes from a device that is not trusted, and its values are
written back in a header of the client. A header longer than any device
writes is refused before it is read, and a value that is not printable ASCII
makes the challenge one that cannot be answered, so that no value can end
the header and begin another. No challenge, answer or secret is ever logged.
"""

from collections.abc import Iterable, Mapping
import re
from typing import Final

from .crypto import md5_hex, sha256_hex
from .errors import TapoKasaResponseError

# Longest value of an authentication or key exchange header, far above what
# a device writes there.
_MAX_PAIRS: Final = 2048

# Pairs of an authentication header, quoted or not, separated by commas or
# spaces. A key starts where no other key character precedes it, so that a
# long run of such characters is scanned once instead of from each of them.
_PAIR: Final = re.compile(r'(?<![\w-])([\w-]+)=(?:"([^"]*)"|([^\s,"]*))')

# Algorithm of a challenge that names none.
_DEFAULT_ALGORITHM: Final = "MD5"

# Hash of each algorithm the client answers with, the weakest first.
_HASHES: Final = {_DEFAULT_ALGORITHM: md5_hex, "SHA-256": sha256_hex}

# Counter of the digest, which the client sends once per number it draws.
_NONCE_COUNT: Final = "00000001"

# Protection of a challenge under which the answer covers the counter and the
# number of the client, and what separates the protections a device offers.
_PROTECTION: Final = "auth"
_PROTECTIONS: Final = re.compile(r"[\s,]+")


def header_pairs(text: str) -> dict[str, str]:
    """Return the pairs of an authentication header, by lower-case name.

    The last value of a name written twice stands. A header longer than any
    device writes raises TapoKasaResponseError.
    """
    if len(text) > _MAX_PAIRS:
        raise TapoKasaResponseError
    return {
        match[1].lower(): match[2] if match[3] is None else match[3]
        for match in _PAIR.finditer(text)
    }


def digest_challenge(text: str) -> dict[str, str] | None:
    """Return the pairs of a digest challenge, or None when it cannot be answered.

    A challenge is told by its realm and its nonce, which no other scheme
    gives together, wherever they stand in the header. The values are written
    back in the answer, so a value that is not printable ASCII text is
    refused.
    """
    pairs = header_pairs(text)
    if {"realm", "nonce"} <= pairs.keys() and all(
        value.isascii() and value.isprintable() for value in pairs.values()
    ):
        return pairs
    return None


def _algorithm(challenge: Mapping[str, str]) -> str:
    """Return the name of the algorithm of a challenge, as the table writes it."""
    return challenge.get("algorithm", _DEFAULT_ALGORITHM).upper()


def strongest_challenge(texts: Iterable[str]) -> dict[str, str] | None:
    """Return the strongest of the challenges a device offers, None without any.

    A device that takes several algorithms sends one header for each. Those
    the client cannot answer are left out, and the first one stands among
    challenges of the same strength.
    """
    return max(
        (
            challenge
            for challenge in map(digest_challenge, texts)
            if challenge and _algorithm(challenge) in _HASHES
        ),
        key=lambda challenge: [*_HASHES].index(_algorithm(challenge)),
        default=None,
    )


def digest_answer(
    challenge: Mapping[str, str],
    username: str,
    secret: str,
    method: str,
    uri: str,
    cnonce: str,
    *,
    separator: str = ", ",
) -> str:
    """Return the Authorization header that answers a digest challenge.

    The challenge is one that digest_challenge() returned. The answer names
    an algorithm only when the challenge does, and covers the number the
    client draws only when the challenge offers that protection: the oldest
    form of the digest has neither, and the devices that use it refuse what
    they do not know. The quotes and the backslashes of the user name are
    escaped in the header, and hashed as they are. An algorithm the client
    does not have raises TapoKasaResponseError.
    """
    if (hashed := _HASHES.get(_algorithm(challenge))) is None:
        raise TapoKasaResponseError
    realm, nonce = challenge["realm"], challenge["nonce"]
    counted = _PROTECTION in _PROTECTIONS.split(challenge.get("qop", "").lower())
    response = hashed(
        ":".join(
            (
                hashed(f"{username}:{realm}:{secret}"),
                nonce,
                *((_NONCE_COUNT, cnonce, _PROTECTION) if counted else ()),
                hashed(f"{method}:{uri}"),
            )
        )
    )
    escaped = username.replace("\\", r"\\").replace('"', r"\"")
    return "Digest " + separator.join(
        (
            f'username="{escaped}"',
            f'realm="{realm}"',
            f'uri="{uri}"',
            *(
                (f"algorithm={challenge['algorithm']}",)
                if "algorithm" in challenge
                else ()
            ),
            f'nonce="{nonce}"',
            *(
                (f"nc={_NONCE_COUNT}", f'cnonce="{cnonce}"', f"qop={_PROTECTION}")
                if counted
                else ()
            ),
            f'response="{response}"',
            *((f'opaque="{challenge["opaque"]}"',) if "opaque" in challenge else ()),
        )
    )
