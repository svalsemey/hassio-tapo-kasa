"""Device side of the UDP discovery for the Tapo / Kasa tests.

DiscoveryWire stands in for the datagram endpoints of the event loop: used
as a context manager, it replaces loop.create_datagram_endpoint, so that the
client under test opens its sockets on the fake and no datagram leaves the
machine. Each endpoint the client opens is logged with the options it asked
for, and whatever it sends reaches the simulated device.

The device listens on one UDP port of one host for the current discovery, and
on the port of the first Kasa generation for the legacy one. A probe sent to
either is checked the way a device depends on it: header fields, payload
length, checksum and an RSA public key the device can load for the current
one, the obfuscated request of the system information for the legacy one. A
probe that fails a check fails the test at once, since a real device would
only stay silent and hide the mistake. The device then answers from that port
with its description, framed like a real answer, or with its obfuscated
system information. When the device has a secret document, it encrypts it for
the key of the probe as cameras do, which proves the key usable.

The attributes describe the device and can be changed at any time:

- result: the description announced, None for a device that stays silent;
- host, port: where the device listens; probes sent elsewhere are lost;
- secret: the document cameras encrypt next to their description;
- legacy: the answer to the legacy probe, None for a device that ignores it;
- lost: number of probes that never reach the device, counted down;
- noise: datagrams the device sends before each answer, as they are;
- errors: by port, the error raised instead of opening an endpoint there.

probes holds every datagram sent, with its destination, and endpoints every
endpoint opened; closed tells whether the client closed all of them, and
sealed counts the answers that carried an encrypted document. announcing()
builds the device a fixture describes. The framing and obfuscation helpers
and the descriptions of a few typical devices are exported for the tests
that need them apart from the fake.

The fake also serves the unconnected endpoint of a search of the network,
which sends one datagram to each broadcast address and host it reaches. Only
the devices of neighbours answer a search, never the device above, so that
a search no test asks about stays silent; local_network is the network of
the adapter the network integration of the tests reports, by default:

- neighbours: the devices on the networks around, each with its host, its
  network, the description it answers with, the ports it answers on, the
  datagrams it sends after its answer, such as a second answer from another
  host or a forged or malformed one, and the other description a host that
  poses as two devices answers the probe of its host with;
- search_errors: by destination host, the error a sending to that host
  reports to the client, as the event loop reports the failure of a send;
- search_error: the error raised instead of opening the endpoint of a search.

A datagram to the limited broadcast address reaches the neighbours on
local_network, one to a directed broadcast address the neighbours of the
network it belongs to, one to a host the neighbour at that host, each on the
port it was sent to and from the address of the neighbour. A neighbour also
answers the probe of its host with its description, as a real device does.
searches holds every datagram of a search, with its destination, and
search_endpoints every endpoint of a search, apart from probes, endpoints and
closed, which tell about the probe of a host alone. pause() stands for the
waits of a search, recorded in pauses, and answers() tells whether the probe
of a host gets an answer.
"""

import asyncio
from base64 import b64encode
from binascii import crc32
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from ipaddress import IPv4Network
from json import dumps, loads
from secrets import token_bytes
from socket import AF_INET
from types import TracebackType
from typing import Any, Final, NamedTuple, Self, override
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.padding import MGF1, OAEP
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.hashes import SHA1
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from custom_components.tapo_kasa.client.crypto import aes_cbc_encrypt
from custom_components.tapo_kasa.client.models import JsonObject

# Synthetic address of the simulated device, its MAC address as devices
# announce it, and the UDP port it listens on.
HOST: Final = "192.0.2.30"
MAC: Final = "02-00-00-AB-CD-30"
PORT: Final = 20002

# UDP ports on which devices answer the current discovery: most on the first
# one, a battery camera or doorbell asleep on the second one alone.
DISCOVERY_PORTS: Final = (20002, 20004)

# Local address the endpoint of a search is bound to: every interface, on a
# port the system chooses.
SEARCH_ADDRESS: Final = ("0.0.0.0", 0)

# Network of the one adapter the network integration of the tests reports,
# whose broadcast address is the limited one alone.
LOCAL_NETWORK: Final = IPv4Network("10.10.10.0/24")

# Destination of a datagram to every device of the segment of the sender.
LIMITED_BROADCAST: Final = "255.255.255.255"

# Size of the header of a datagram, and value the checksum field holds while
# the checksum is computed.
HEADER_BYTES: Final = 16
CHECKSUM_SEED: Final = bytes.fromhex("5a6b7c8d")

# Flags of a probe that carries a key.
PROBE_FLAGS: Final = 0x11

# UDP port of the legacy discovery of the first Kasa generation, the request
# its probe carries in clear, and the first key of the obfuscation.
LEGACY_PORT: Final = 9999
LEGACY_QUERY: Final = b'{"system":{"get_sysinfo":{}}}'
LEGACY_KEY: Final = 0xAB


def description(family: str, model: str, **members: object) -> JsonObject:
    """Return the description a device of a family and a model announces."""
    return {
        "device_id": "00112233445566778899aabbccddeeff",
        "device_type": family,
        "device_model": model,
        "ip": HOST,
        "mac": MAC,
        "factory_default": False,
        **members,
    }


# Camera with the challenge and digest login.
CAMERA: Final = description(
    "SMART.IPCAMERA",
    "C210",
    device_name="Synthetic camera",
    firmware_version="1.4.7 Build 250625 Rel.58841n",
    hardware_version="1.0",
    encrypt_type=["3"],
    mgt_encrypt_schm={"is_support_https": True},
)

# Camera whose firmware offers the SPAKE2+ login.
CAMERA_SPAKE: Final = CAMERA | {
    "encrypt_type": ["4"],
    "sv": 1,
    "tpap": {"noc": 1, "pake": [2], "port": 443, "tls": 1},
}

# Camera hub, announced under the family of the sensor hubs.
CAMERA_HUB: Final = description(
    "SMART.TAPOHUB",
    "H200",
    device_name="Synthetic hub",
    encrypt_type=["3"],
    mgt_encrypt_schm={"is_support_https": True},
)

# Doorbell chime, a KLAP device.
CHIME: Final = description(
    "SMART.TAPOCHIME",
    "D100C(US)",
    owner="ffeeddccbbaa99887766554433221100",
    mgt_encrypt_schm={
        "is_support_https": False,
        "encrypt_type": "KLAP",
        "http_port": 80,
        "lv": 2,
    },
)

# Doorbell chime whose firmware expects the SPAKE2+ login over plain HTTP.
CHIME_SPAKE: Final = CHIME | {
    "mgt_encrypt_schm": CHIME["mgt_encrypt_schm"] | {"encrypt_type": "TPAP"},
    "protocol_version": 1,
    "tpap": {"dac": 0, "noc": 0, "pake": [2], "port": 80, "tls": 0},
    "tpap_preferred": True,
}

# Doorbell chime on the RSA key exchange of older firmware.
CHIME_KEY_EXCHANGE: Final = CHIME | {
    "mgt_encrypt_schm": CHIME["mgt_encrypt_schm"] | {"encrypt_type": "AES"}
}

# Sensor hub on the RSA key exchange of older firmware.
HUB: Final = description(
    "SMART.TAPOHUB",
    "H100(EU)",
    owner="ffeeddccbbaa99887766554433221100",
    mgt_encrypt_schm={
        "encrypt_type": "AES",
        "http_port": 80,
        "is_support_https": False,
        "lv": 2,
    },
)

# Sensor hub on KLAP.
HUB_KLAP: Final = HUB | {
    "mgt_encrypt_schm": HUB["mgt_encrypt_schm"] | {"encrypt_type": "KLAP"},
    "protocol_version": 1,
}

# Sensor hub whose firmware expects the SPAKE2+ login over plain HTTP.
HUB_SPAKE: Final = HUB_KLAP | {
    "mgt_encrypt_schm": HUB["mgt_encrypt_schm"] | {"encrypt_type": "TPAP"},
    "tpap": {"dac": 0, "noc": 0, "pake": [2], "port": 80, "tls": 0},
    "tpap_preferred": True,
}

# Sensor hub of the Kasa line on KLAP, whose firmware knows the SPAKE2+ login
# but keeps KLAP.
KASA_HUB: Final = HUB_KLAP | {
    "device_type": "SMART.KASAHUB",
    "device_model": "KH100(UK)",
    "tpap_preferred": False,
}

# Sensor hub of the Kasa line whose firmware expects the SPAKE2+ login over
# plain HTTP, and holds attestation and network certificates.
KASA_HUB_SPAKE: Final = HUB_SPAKE | {
    "device_type": "SMART.KASAHUB",
    "device_model": "KH100(UK)",
    "tpap": HUB_SPAKE["tpap"] | {"dac": 1, "noc": 1},
}

# Sensor hub with an infrared transmitter, on KLAP.
IR_HUB: Final = HUB_KLAP | {"device_model": "H110(EU)"}

# Camera hub of the generation that records on its own storage.
STORAGE_HUB: Final = CAMERA_HUB | {"device_model": "H500"}

# Document cameras encrypt next to their description.
SECRET: Final = {
    "device_id": "00112233445566778899aabbccddeeff00112233",
    "http_port": 443,
    "connect_type": "wireless",
    "connect_ssid": "Synthetic network",
}


def frame(payload: bytes, *, flags: int = 0, serial: int = 0) -> bytes:
    """Return a discovery datagram of the device side around a payload."""
    draft = (
        bytes((2, 0, 0, 1))
        + len(payload).to_bytes(2)
        + bytes((flags, 0))
        + serial.to_bytes(4)
        + CHECKSUM_SEED
        + payload
    )
    return draft[:12] + crc32(draft).to_bytes(4) + draft[HEADER_BYTES:]


def answer(document: JsonObject) -> bytes:
    """Return the datagram that carries a JSON document as a device frames it."""
    return frame(dumps(document, separators=(",", ":")).encode())


def obfuscate(plain: bytes) -> bytes:
    """Return bytes obfuscated as the first Kasa generation does.

    Each byte is combined with the previous obfuscated byte, the first one
    with a fixed key.
    """
    key, out = LEGACY_KEY, bytearray()
    for byte in plain:
        key ^= byte
        out.append(key)
    return bytes(out)


def clarify(data: bytes) -> bytes:
    """Return the plain text of bytes obfuscated as the first Kasa generation does."""
    key, out = LEGACY_KEY, bytearray()
    for byte in data:
        out.append(byte ^ key)
        key = byte
    return bytes(out)


def sysinfo(**members: object) -> JsonObject:
    """Return the answer of a device of the first Kasa generation to the legacy probe."""
    return {"system": {"get_sysinfo": {"err_code": 0, **members}}}


def read_probe(datagram: bytes) -> RSAPublicKey:
    """Check a probe as a device does and return the public key it carries."""
    assert datagram[:4] == bytes((2, 0, 0, 1))
    assert int.from_bytes(datagram[4:6]) == len(datagram) - HEADER_BYTES
    assert datagram[6:8] == bytes((PROBE_FLAGS, 0))
    assert (
        crc32(datagram[:12] + CHECKSUM_SEED + datagram[HEADER_BYTES:]).to_bytes(4)
        == datagram[12:HEADER_BYTES]
    )
    assert list(payload := loads(datagram[HEADER_BYTES:])) == ["params"]
    assert list(payload["params"]) == ["rsa_key"]
    key = load_pem_public_key(payload["params"]["rsa_key"].encode())
    assert isinstance(key, RSAPublicKey)
    assert key.key_size == 2048
    assert key.public_numbers().e == 65537
    return key


def document_of(datagram: bytes) -> JsonObject | None:
    """Return the JSON object a framed datagram carries, None for any other content."""
    with suppress(ValueError):
        if isinstance(document := loads(datagram[HEADER_BYTES:]), dict):
            return document
    return None


class DiscoveryProbe(NamedTuple):
    """One datagram the client sent, with the address it was sent to."""

    host: str
    port: int
    datagram: bytes


@dataclass(kw_only=True)
class DiscoveryNeighbour:
    """Device of the networks around that answers a search and the probe of its host.

    Its network defaults to the local network of the wire, and its port to the
    first one, the only one most devices answer on. Its extra datagrams, each
    with the host it comes from, follow every answer. The probe of its host
    gets the description it answers a search with, unless it has another one.
    """

    host: str
    description: JsonObject
    network: IPv4Network | None = None
    ports: tuple[int, ...] = DISCOVERY_PORTS[:1]
    extra: tuple[tuple[str, bytes], ...] = ()
    probed: JsonObject | None = None

    def datagrams(self, description: JsonObject) -> list[tuple[str, bytes]]:
        """Return what the device sends to describe itself, each with the host it comes from."""
        return [
            (self.host, answer({"error_code": 0, "result": description})),
            *self.extra,
        ]


class DiscoveryEndpoint(asyncio.DatagramTransport):
    """Datagram endpoint the client opened towards one port of one host."""

    def __init__(
        self,
        wire: DiscoveryWire,
        protocol: asyncio.DatagramProtocol,
        remote: tuple[str, int],
        options: dict[str, Any],
    ) -> None:
        """Keep the protocol to answer to and the options the client asked for."""
        super().__init__()
        self.remote = remote
        self.options = options
        self.closed = False
        self._wire = wire
        self._protocol = protocol

    @override
    def sendto(self, data: Any, addr: Any = None) -> None:
        """Send a datagram to the address the endpoint is connected to."""
        assert not self.closed
        assert addr is None
        self._wire.receive(self, bytes(data))

    @override
    def close(self) -> None:
        """Close the endpoint, which then delivers nothing any more."""
        self.closed = True

    @override
    def is_closing(self) -> bool:
        """Tell whether the endpoint was closed."""
        return self.closed

    def deliver(self, datagram: bytes) -> None:
        """Hand a datagram of the device to the client, unless it left."""
        if not self.closed:
            self._protocol.datagram_received(datagram, self.remote)


class SearchEndpoint(asyncio.DatagramTransport):
    """Unconnected datagram endpoint the client opened for a search of the network."""

    def __init__(
        self,
        wire: DiscoveryWire,
        protocol: asyncio.DatagramProtocol,
        local: tuple[str, int],
        options: dict[str, Any],
    ) -> None:
        """Keep the protocol to answer to and the options the client asked for."""
        super().__init__()
        self.local = local
        self.options = options
        self.closed = False
        self._wire = wire
        self._protocol = protocol

    @override
    def sendto(self, data: Any, addr: Any = None) -> None:
        """Send a datagram to an address, as an unconnected socket does.

        A sending that fails reports its error to the protocol, as the
        event loop does.
        """
        assert not self.closed
        assert isinstance(addr, tuple)
        self._wire.search(self, bytes(data), addr)

    @override
    def close(self) -> None:
        """Close the endpoint, which then delivers nothing any more."""
        self.closed = True

    @override
    def is_closing(self) -> bool:
        """Tell whether the endpoint was closed."""
        return self.closed

    def deliver(self, datagram: bytes, source: tuple[str, int]) -> None:
        """Hand a datagram of a device to the client, unless it left."""
        if not self.closed:
            self._protocol.datagram_received(datagram, source)

    def fail(self, error: OSError) -> None:
        """Report the failure of a sending to the client, as the event loop does."""
        self._protocol.error_received(error)


class DiscoveryWire:
    """Device that answers discovery, in place of the UDP sockets of the loop."""

    def __init__(
        self,
        result: JsonObject | None = None,
        *,
        host: str = HOST,
        port: int = PORT,
        secret: JsonObject | None = None,
        legacy: JsonObject | None = None,
        local_network: IPv4Network = LOCAL_NETWORK,
    ) -> None:
        """Describe the device; without a description it stays silent."""
        self.result = result
        self.host = host
        self.port = port
        self.secret = secret
        self.legacy = legacy
        self.local_network = local_network
        self.lost = 0
        self.noise: list[bytes] = []
        self.errors: dict[int, OSError] = {}
        self.probes: list[DiscoveryProbe] = []
        self.sealed = 0
        self.endpoints: list[DiscoveryEndpoint] = []
        self.neighbours: list[DiscoveryNeighbour] = []
        self.search_error: OSError | None = None
        self.search_errors: dict[str, OSError] = {}
        self.searches: list[DiscoveryProbe] = []
        self.search_endpoints: list[SearchEndpoint] = []
        self.pauses: list[float] = []
        self._patch = patch.object(
            asyncio.BaseEventLoop, "create_datagram_endpoint", self._create
        )

    @classmethod
    def announcing(cls, discovery: JsonObject | None, *, host: str = HOST) -> Self:
        """Return the device a fixture describes, silent when it announces nothing.

        The discovery member of a fixture holds the announced result and, for
        a device that encrypts one, the secret document.
        """
        return (
            cls(host=host)
            if discovery is None
            else cls(discovery["result"], host=host, secret=discovery.get("secret"))
        )

    def __enter__(self) -> Self:
        """Take the place of the datagram endpoints of the event loop."""
        self._patch.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Give the datagram endpoints of the event loop back."""
        self._patch.stop()

    @property
    def closed(self) -> bool:
        """Tell whether every endpoint the client opened to a host is closed again."""
        return all(endpoint.closed for endpoint in self.endpoints)

    def answers(self, host: str) -> bool:
        """Tell whether the probe of a host gets an answer.

        The device answers with its description or its system information,
        and a neighbour with its description.
        """
        return (
            host == self.host and (self.result is not None or self.legacy is not None)
        ) or any(neighbour.host == host for neighbour in self.neighbours)

    async def pause(self, delay: float) -> None:
        """Stand for a wait of a search: record its delay and give the control back once.

        The answers the fake scheduled arrive meanwhile, since they were
        scheduled first.
        """
        self.pauses.append(delay)
        await asyncio.sleep(0)

    def _reached(self, host: str) -> list[DiscoveryNeighbour]:
        """Return the neighbours a datagram to an address reaches.

        The limited broadcast address reaches the neighbours of the local
        network, a directed broadcast address those of the network it
        belongs to, and any other address the neighbour at it.
        """
        return [
            neighbour
            for neighbour in self.neighbours
            if host
            in (
                neighbour.host,
                str(
                    (
                        network := neighbour.network or self.local_network
                    ).broadcast_address
                ),
            )
            or (host == LIMITED_BROADCAST and network == self.local_network)
        ]

    def search(
        self, endpoint: SearchEndpoint, datagram: bytes, destination: tuple[str, int]
    ) -> None:
        """Log a datagram of a search and let the neighbours it reaches answer it.

        The datagram is checked as a probe whether or not a device answers.
        Each neighbour answers on the port the datagram was sent to, from its
        own address, when it answers on that port. The answers are delivered
        by the event loop, after the sender gave the control back.
        """
        host, port = destination
        self.searches.append(DiscoveryProbe(host, port, datagram))
        if (error := self.search_errors.get(host)) is not None:
            endpoint.fail(error)
            return
        read_probe(datagram)
        loop = asyncio.get_running_loop()
        for neighbour in self._reached(host):
            if port in neighbour.ports:
                for source, sent in neighbour.datagrams(neighbour.description):
                    loop.call_soon(endpoint.deliver, sent, (source, port))

    def receive(self, endpoint: DiscoveryEndpoint, datagram: bytes) -> None:
        """Log a datagram of the client and let the device answer it.

        A probe that reaches a port of the device is checked even when the
        device stays silent. A neighbour answers a probe sent to its host on
        one of its ports with its description. The answers are delivered by
        the event loop, after the sender gave the control back, as those of a
        real socket are.
        """
        self.probes.append(DiscoveryProbe(*endpoint.remote, datagram))
        match endpoint.remote:
            case (self.host, self.port):
                key = read_probe(datagram)
                reply = None if self.result is None else answer(self._document(key))
            case (self.host, port) if port == LEGACY_PORT:
                assert clarify(datagram) == LEGACY_QUERY
                reply = (
                    None
                    if self.legacy is None
                    else obfuscate(dumps(self.legacy, separators=(",", ":")).encode())
                )
            case (host, port) if port != LEGACY_PORT and (
                neighbour := next(
                    (
                        neighbour
                        for neighbour in self.neighbours
                        if neighbour.host == host and port in neighbour.ports
                    ),
                    None,
                )
            ):
                # A connected socket receives nothing from another host.
                read_probe(datagram)
                loop = asyncio.get_running_loop()
                for source, sent in neighbour.datagrams(
                    neighbour.probed or neighbour.description
                ):
                    if source == host:
                        loop.call_soon(endpoint.deliver, sent)
                return
            case _:
                return
        if reply is None:
            return
        if self.lost:
            self.lost -= 1
            return
        loop = asyncio.get_running_loop()
        for sent in (*self.noise, reply):
            loop.call_soon(endpoint.deliver, sent)

    def _document(self, key: RSAPublicKey) -> JsonObject:
        """Return the answer of the device, with its secret encrypted for a key."""
        assert self.result is not None
        result = dict(self.result)
        if self.secret is not None:
            self.sealed += 1
            aes_key, vector = token_bytes(16), token_bytes(16)
            result["encrypt_info"] = {
                "sym_schm": "AES",
                "key": b64encode(
                    key.encrypt(
                        aes_key + vector,
                        # The algorithm is the one devices use for this block.
                        OAEP(mgf=MGF1(SHA1()), algorithm=SHA1(), label=None),
                    )
                ).decode(),
                "data": b64encode(
                    aes_cbc_encrypt(
                        aes_key,
                        vector,
                        dumps(self.secret, separators=(",", ":")).encode(),
                    )
                ).decode(),
            }
        return {"error_code": 0, "result": result}

    async def _create(
        self,
        protocol_factory: Callable[[], asyncio.DatagramProtocol],
        local_addr: tuple[str, int] | None = None,
        remote_addr: tuple[str, int] | None = None,
        **options: Any,
    ) -> tuple[DiscoveryEndpoint | SearchEndpoint, asyncio.DatagramProtocol]:
        """Open an endpoint, as the loop does.

        An endpoint connected to a remote address is the one of a probe of a
        host, and one bound to every local interface the one of a search,
        which can send to the broadcast addresses.
        """
        if remote_addr is None:
            assert local_addr == SEARCH_ADDRESS
            assert options == {"family": AF_INET, "allow_broadcast": True}
            await asyncio.sleep(0)
            if self.search_error is not None:
                raise self.search_error
            self.search_endpoints.append(
                search := SearchEndpoint(
                    self, protocol := protocol_factory(), local_addr, options
                )
            )
            return search, protocol
        assert local_addr is None
        await asyncio.sleep(0)
        if (error := self.errors.get(remote_addr[1])) is not None:
            raise error
        self.endpoints.append(
            endpoint := DiscoveryEndpoint(
                self, protocol := protocol_factory(), remote_addr, options
            )
        )
        return endpoint, protocol
