"""Tests for the digest logins of the Tapo / Kasa client.

Known answers of the standards pin the digest: those of RFC 7616 for both
algorithms, the one of RFC 2617, and the one of RFC 2069 for the form without
a counter. Whatever a device writes, the properties then check, with the
parsers of the standard library and a digest computed apart, that an answer
repeats the challenge as it is and proves the password.
"""

import hashlib
import time
from typing import Final
from urllib.request import parse_http_list, parse_keqv_list

from custom_components.tapo_kasa.client import challenge as digests
from custom_components.tapo_kasa.client.challenge import (
    digest_answer,
    digest_challenge,
    header_pairs,
    strongest_challenge,
)
from custom_components.tapo_kasa.client.errors import TapoKasaResponseError
from hypothesis import given, strategies as st
import pytest

# Longest header a device may write.
LONGEST: Final = 2048

# Hash of each algorithm, computed apart from the client.
HASHES: Final = {"MD5": "md5", "SHA-256": "sha256"}

# Challenge of a stream of a device, and number the client draws.
CHALLENGE: Final = 'Digest realm="TP-Link IP-Camera", nonce="0011223344556677"'
CNONCE: Final = "a0a1a2a3a4a5a6a7"
URI: Final = "rtsp://192.0.2.10:554/stream1"

# Printable ASCII texts without the quote that ends a value.
VALUES: Final = st.text(
    st.characters(min_codepoint=0x20, max_codepoint=0x7E, exclude_characters='"'),
    max_size=20,
)


def _hashed(algorithm: str, *parts: str) -> str:
    """Return the hexadecimal digest of parts joined by colons."""
    return hashlib.new(HASHES[algorithm], ":".join(parts).encode()).hexdigest()


@pytest.mark.parametrize(
    ("text", "pairs"),
    [
        ("", {}),
        ("Digest", {}),
        ('Digest realm="a b, c", nonce="d"', {"realm": "a b, c", "nonce": "d"}),
        ("Digest realm=a,nonce=b", {"realm": "a", "nonce": "b"}),
        ("Digest realm=a nonce=b", {"realm": "a", "nonce": "b"}),
        ('Digest realm="", nonce=', {"realm": "", "nonce": ""}),
        ('Digest REALM="A", Encrypt_Type="3"', {"realm": "A", "encrypt_type": "3"}),
        ('nonce="a=b"', {"nonce": "a=b"}),
        ("nonce=a, nonce=b", {"nonce": "b"}),
        ('Digest x-y="1"', {"x-y": "1"}),
    ],
    ids=[
        "empty",
        "scheme_alone",
        "quoted",
        "bare_commas",
        "bare_spaces",
        "empty_values",
        "letter_case",
        "equal_sign_in_a_value",
        "last_one_stands",
        "dash_in_a_name",
    ],
)
def test_header_pairs(text: str, pairs: dict[str, str]) -> None:
    """Test the pairs read in a header, quoted or not, by lower-case name."""
    assert header_pairs(text) == pairs


def test_header_longer_than_any() -> None:
    """Test that a header is read up to its longest size and refused beyond it."""
    text = "Digest nonce=".ljust(LONGEST, "a")

    assert header_pairs(text) == {"nonce": "a" * (LONGEST - 13)}
    for read in (
        header_pairs,
        digest_challenge,
        lambda text: strongest_challenge([text]),
    ):
        with pytest.raises(TapoKasaResponseError):
            read(f"{text}a")


def test_header_pairs_in_linear_time() -> None:
    """Test that a long run of key characters is scanned once.

    A pattern tried again from each character of the run would take minutes
    here, far beyond the time limit of a session.
    """
    start = time.monotonic()
    assert digests._PAIR.findall("a" * 200_000 + "=b") == [("a" * 200_000, "", "b")]
    assert time.monotonic() - start < 1


@pytest.mark.parametrize(
    "text",
    [
        "",
        'Basic realm="camera"',
        'Digest realm="camera"',
        'Digest nonce="a"',
        'Digest realm="cam\x01era", nonce="a"',
        'Digest realm="caméra", nonce="a"',
        'Digest realm="camera", nonce="a\r\nX-Header: b"',
        'Digest realm="camera", nonce="a", unused="\x7f"',
    ],
    ids=[
        "empty",
        "other_scheme",
        "no_nonce",
        "no_realm",
        "control_character",
        "not_ascii",
        "line_break",
        "unused_value",
    ],
)
def test_challenge_without_answer(text: str) -> None:
    """Test the headers that are no challenge the client can answer."""
    assert digest_challenge(text) is None
    assert strongest_challenge([text]) is None


@pytest.mark.parametrize(
    "text", [CHALLENGE, f'Basic realm="other", {CHALLENGE}'], ids=["alone", "second"]
)
def test_challenge(text: str) -> None:
    """Test a challenge, alone in its header and after the one of another scheme."""
    assert digest_challenge(text) == {
        "realm": "TP-Link IP-Camera",
        "nonce": "0011223344556677",
    }


@pytest.mark.parametrize(
    ("offers", "chosen"),
    [
        ([], None),
        (["none"], "none"),
        (["none", "MD5", "SHA-256"], "SHA-256"),
        (["SHA-256", "MD5"], "SHA-256"),
        (["sha-256", "MD5"], "sha-256"),
        (["SHA-512-256", "MD5"], "MD5"),
        (["MD5-sess"], None),
        (["MD5", "none", "md5"], "MD5"),
        (["none", "MD5"], "none"),
    ],
    ids=[
        "no_header",
        "algorithm_left_out",
        "last_one",
        "first_one",
        "letter_case",
        "unknown_left_out",
        "only_unknown",
        "first_of_equals",
        "first_of_equals_left_out",
    ],
)
def test_strongest_challenge(offers: list[str], chosen: str | None) -> None:
    """Test that SHA-256 goes before MD5, and the first one among equals.

    A header of another scheme among them changes nothing.
    """
    challenges = {
        offer: CHALLENGE + ("" if offer == "none" else f", algorithm={offer}")
        for offer in offers
    }

    assert strongest_challenge(
        iter(['Basic realm="camera"', *(challenges[offer] for offer in offers)])
    ) == (None if chosen is None else digest_challenge(challenges[chosen]))


@pytest.mark.parametrize(
    ("challenge", "secret", "cnonce", "response"),
    [
        (
            'Digest realm="http-auth@example.org", qop="auth, auth-int", '
            'algorithm=MD5, nonce="7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v", '
            'opaque="FQhe/qaU925kfnzjCev0ciny7QMkPqMAFRtzCUYo5tdS"',
            "Circle of Life",
            "f2/wE4q74E6zIJEtWaHKaf5wv/H5QzzpXusqGemxURZJ",
            "8ca523f5e9506fed4657c9700eebdbec",
        ),
        (
            'Digest realm="http-auth@example.org", qop="auth, auth-int", '
            'algorithm=SHA-256, nonce="7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v", '
            'opaque="FQhe/qaU925kfnzjCev0ciny7QMkPqMAFRtzCUYo5tdS"',
            "Circle of Life",
            "f2/wE4q74E6zIJEtWaHKaf5wv/H5QzzpXusqGemxURZJ",
            "753927fa0e85d155564e2e272a28d1802ca10daf4496794697cf8db5856cb6c1",
        ),
        (
            'Digest realm="testrealm@host.com", qop="auth,auth-int", '
            'nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", '
            'opaque="5ccc069c403ebaf9f0171e9517f40e41"',
            "Circle Of Life",
            "0a4f113b",
            "6629fae49393a05397450978507c4ef1",
        ),
        (
            'Digest realm="testrealm@host.com", '
            'nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093"',
            "CircleOfLife",
            "unused",
            "1949323746fe6a43ef61f9606e7febea",
        ),
    ],
    ids=["rfc7616_md5", "rfc7616_sha256", "rfc2617", "rfc2069"],
)
def test_known_answers(challenge: str, secret: str, cnonce: str, response: str) -> None:
    """Test the examples of the standards."""
    pairs = digest_challenge(challenge)
    assert pairs is not None

    assert f'response="{response}"' in digest_answer(
        pairs, "Mufasa", secret, "GET", "/dir/index.html", cnonce
    ).split(", ")


def test_answer_with_everything() -> None:
    """Test an answer to the letter, with all a challenge can ask for."""
    assert digest_answer(
        {
            "realm": "TP-Link IP-Camera",
            "nonce": "0011223344556677",
            "algorithm": "sha-256",
            "qop": "auth",
            "opaque": "5566",
            "stale": "FALSE",
        },
        "viewer",
        "synthetic-secret",
        "DESCRIBE",
        URI,
        CNONCE,
    ) == (
        'Digest username="viewer", realm="TP-Link IP-Camera", '
        f'uri="{URI}", algorithm=sha-256, nonce="0011223344556677", '
        f'nc=00000001, cnonce="{CNONCE}", qop=auth, response="'
        + _hashed(
            "SHA-256",
            _hashed("SHA-256", "viewer", "TP-Link IP-Camera", "synthetic-secret"),
            "0011223344556677",
            "00000001",
            CNONCE,
            "auth",
            _hashed("SHA-256", "DESCRIBE", URI),
        )
        + '", opaque="5566"'
    )


@pytest.mark.parametrize("qop", [None, "", "auth-int"])
def test_answer_of_the_oldest_form(qop: str | None) -> None:
    """Test an answer to the letter, without algorithm, counter nor opaque value.

    The number the client drew is then left out, since the digest does not
    cover it.
    """
    assert digest_answer(
        {
            "realm": "TP-Link IP-Camera",
            "nonce": "0011223344556677",
            **({} if qop is None else {"qop": qop}),
        },
        "viewer",
        "synthetic-secret",
        "PLAY",
        URI,
        CNONCE,
        separator=",",
    ) == (
        'Digest username="viewer",realm="TP-Link IP-Camera",'
        f'uri="{URI}",nonce="0011223344556677",response="'
        + _hashed(
            "MD5",
            _hashed("MD5", "viewer", "TP-Link IP-Camera", "synthetic-secret"),
            "0011223344556677",
            _hashed("MD5", "PLAY", URI),
        )
        + '"'
    )


@pytest.mark.parametrize("qop", ["auth", "AUTH", "auth-int,auth", "auth-int auth"])
def test_protection_among_others(qop: str) -> None:
    """Test that the protection is found in a list, whatever its letter case."""
    assert ", qop=auth, " in digest_answer(
        {"realm": "", "nonce": "", "qop": qop}, "", "", "PLAY", URI, CNONCE
    )


def test_user_name_is_escaped() -> None:
    """Test that no character of a user name ends its value.

    The digest covers the name as it is, and other letters as UTF-8.
    """
    username = 'a"b\\c é'
    answer = digest_answer(
        {"realm": "r", "nonce": "n"}, username, "sécret", "PLAY", URI, CNONCE
    )

    assert answer.startswith(r'Digest username="a\"b\\c é", realm="r", ')
    assert parse_keqv_list(parse_http_list(answer.removeprefix("Digest ")))[
        "response"
    ] == _hashed(
        "MD5",
        _hashed("MD5", username, "r", "sécret"),
        "n",
        _hashed("MD5", "PLAY", URI),
    )


def test_unknown_algorithm() -> None:
    """Test that a challenge with an unknown algorithm is not answered."""
    with pytest.raises(TapoKasaResponseError):
        digest_answer(
            {"realm": "r", "nonce": "n", "algorithm": "MD5-sess"},
            "viewer",
            "synthetic-secret",
            "PLAY",
            URI,
            CNONCE,
        )


@given(st.lists(st.text(max_size=80), max_size=3))
def test_challenges_are_total(texts: list[str]) -> None:
    """Test that any headers give a challenge with an answer, or none."""
    if chosen := strongest_challenge(texts):
        assert digest_answer(chosen, "a", "b", "PLAY", URI, CNONCE).isprintable()


@given(
    realm=VALUES,
    nonce=VALUES,
    opaque=st.none() | VALUES,
    algorithm=st.none() | st.sampled_from(sorted(HASHES)),
    counted=st.booleans(),
)
def test_answer_repeats_the_challenge(
    realm: str, nonce: str, opaque: str | None, algorithm: str | None, counted: bool
) -> None:
    """Test that an answer holds the values of the challenge as the device wrote them."""
    given_pairs = {"realm": realm, "nonce": nonce} | {
        name: value
        for name, value in (
            ("opaque", opaque),
            ("algorithm", algorithm),
            ("qop", "auth" if counted else None),
        )
        if value is not None
    }
    challenge = strongest_challenge(
        ["Digest " + ", ".join(f'{name}="{given_pairs[name]}"' for name in given_pairs)]
    )
    assert challenge == given_pairs

    pairs = header_pairs(
        digest_answer(challenge, "viewer", "secret", "PLAY", URI, CNONCE)
    )
    used = algorithm or "MD5"
    assert pairs == given_pairs | {
        "username": "viewer",
        "uri": URI,
        "response": _hashed(
            used,
            _hashed(used, "viewer", realm, "secret"),
            nonce,
            *(("00000001", CNONCE, "auth") if counted else ()),
            _hashed(used, "PLAY", URI),
        ),
    } | ({"nc": "00000001", "cnonce": CNONCE} if counted else {})
