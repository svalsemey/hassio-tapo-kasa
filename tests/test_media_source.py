"""Tests for the media source of the recordings of the Tapo / Kasa devices."""

from datetime import UTC, datetime
import json
from typing import Any, Final

from custom_components.tapo_kasa.client import JsonObject
from custom_components.tapo_kasa.const import DOMAIN
from custom_components.tapo_kasa.coordinator import entry_key
from custom_components.tapo_kasa.identity import link_identifier
from custom_components.tapo_kasa.media_view import has_recordings
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.media_player import BrowseError
from homeassistant.components.media_source import (
    URI_SCHEME,
    Unresolvable,
    async_browse_media,
    async_resolve_media,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from .conftest import (
    DEFAULT_FIXTURE,
    ENTRY_ID,
    HUB_CAMERA_ID,
    HUB_FIXTURE,
    async_add_own_entry,
    fixtures_to_set_up,
    setup_integration,
)
from .fake_device import LENSED_FIXTURES, FakeDevice
from .wire_media import device_clock

# Instant the tests run at: noon in UTC, 13:00 in Paris, where the simulated
# devices are set, and 05:00 in the time zone of Home Assistant in tests.
NOW: Final = datetime(2026, 3, 10, 12, tzinfo=UTC)

# Device id the simulated camera reached directly reports.
CAMERA_ID: Final = "1d038b0f0aa8b83c000bd14fa192791c66895e3a"

# Fixed id of a config entry of the domain other than the test entry.
OTHER_ENTRY_ID: Final = "01KTAPOKASATESTENTRY000002"

# Stand-ins for the device registry ids of the device reached directly and
# of the camera paired with the hub, in the parts of an identifier and in
# the snapshots, since the registry draws its ids at random.
ROOT: Final = "<root device>"
CHILD: Final = "<paired camera>"


# Unix times of recordings of 10 March 2026 in Paris: a detection from 08:00
# to 08:01, a continuous recording from 09:00 to 09:10, one of unknown type
# from 10:00 to 10:05, and one that ends 30 s before the tests run.
EIGHT: Final = 1773126000
EIGHT_ONE: Final = 1773126060
NINE: Final = 1773129600
NINE_TEN: Final = 1773130200
TEN: Final = 1773133200
TEN_FIVE: Final = 1773133500
FRESH: Final = 1773143940
FRESH_END: Final = 1773143970

# Error code of a device without memory card.
NO_CARD: Final = -71114

# Fixtures of a device with a lens, which records on a memory card.
RECORDING_FIXTURES: Final = fixtures_to_set_up(LENSED_FIXTURES)

# Fixtures of the devices without a lens, which keep no recording.
WITHOUT_RECORDINGS: Final = sorted(
    set(fixtures_to_set_up()).difference(RECORDING_FIXTURES)
)


def video(start: int, end: int, **extra: object) -> JsonObject:
    """Return an entry of a day search, wrapped as the devices do."""
    return {"video_0": {"startTime": str(start), "endTime": str(end), **extra}}


def record(device: FakeDevice) -> None:
    """Give a simulated device two days of recordings and a clock on time."""
    device.set("getClockStatus", device_clock())
    device.set(
        "searchDateWithVideo",
        {
            "playback": {
                "search_results": [
                    {"search_results_0": {"date": "20260309"}},
                    {"search_results_1": {"date": "20260310"}},
                ]
            }
        },
    )
    videos = {
        "playback": {
            "search_video_results": [
                video(EIGHT, EIGHT_ONE, vedio_type=2),
                video(NINE, NINE_TEN, vedio_type=1),
                video(TEN, TEN_FIVE),
            ]
        }
    }
    device.set("searchVideoOfDay", videos)
    device.set("searchVideoWithUTC", videos)


def registered(hass: HomeAssistant) -> dict[str, str]:
    """Return the identifier in the device registry of the device each stand-in names.

    The device reached directly is known by the key of the test entry, and
    the camera paired with the hub by its link to it.
    """
    key = entry_key(hass.config_entries.async_get_known_entry(ENTRY_ID))
    return {ROOT: key, CHILD: link_identifier(key, HUB_CAMERA_ID)}


def registry_ids(hass: HomeAssistant) -> dict[str, str]:
    """Return the device registry id each registered stand-in names."""
    registry = dr.async_get(hass)
    return {
        stand_in: device.id
        for stand_in, identifier in registered(hass).items()
        if (
            device := registry.async_get_device_by_identifier(
                (DOMAIN, identifier), ENTRY_ID
            )
        )
        is not None
    }


def media_id(hass: HomeAssistant, *parts: object) -> str:
    """Return the media source identifier of a node of the integration.

    A stand-in among the parts is replaced by the registry id it names.
    """
    ids = registry_ids(hass)
    return "/".join(
        (f"{URI_SCHEME}{DOMAIN}", *(ids.get(part, part) for part in map(str, parts)))
    )


def stable(hass: HomeAssistant, data: Any) -> Any:
    """Return data with each registry id replaced by its stand-in."""
    text = json.dumps(data)
    for stand_in, registry_id in registry_ids(hass).items():
        text = text.replace(registry_id, stand_in)
    return json.loads(text)


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Set the entry up without any platform: the media source needs none."""
    return []


@pytest.fixture(autouse=True)
async def media_source_fixture(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, fake_device: FakeDevice
) -> None:
    """Set the media source up at a fixed instant, with recordings on the devices."""
    freezer.move_to(NOW)
    for device in (fake_device, *fake_device.children.values()):
        record(device)
    assert await async_setup_component(hass, "media_source", {})


async def browse(hass: HomeAssistant, *parts: object) -> dict[str, Any]:
    """Browse a node of the integration and return it as the frontend gets it.

    The registry ids are replaced by their stand-ins.
    """
    return stable(
        hass, (await async_browse_media(hass, media_id(hass, *parts))).as_dict()
    )


async def browse_error(hass: HomeAssistant, *parts: object) -> BrowseError:
    """Browse a node of the integration that fails and return the error."""
    with pytest.raises(BrowseError) as raised:
        await async_browse_media(hass, media_id(hass, *parts))
    return raised.value


@pytest.mark.usefixtures("init_integration")
async def test_browse_camera(
    hass: HomeAssistant, fake_device: FakeDevice, snapshot: SnapshotAssertion
) -> None:
    """Test that a camera lists its days, the newest first, then the recordings of a day."""
    assert await browse(hass) == snapshot(name="root")
    assert await browse(hass, ENTRY_ID) == snapshot(name="entry")
    assert await browse(hass, ENTRY_ID, ROOT) == await browse(hass, ENTRY_ID)
    assert await browse(hass, ENTRY_ID, ROOT, "20260310") == snapshot(name="day")
    assert await browse(hass, ENTRY_ID, ROOT, "20260310", EIGHT, EIGHT_ONE) == snapshot(
        name="recording"
    )
    assert [call.params for call in fake_device.requests("searchDateWithVideo")] == [
        {
            "playback": {
                "search_year_utility": {
                    "channel": [0],
                    "start_date": "20000101",
                    "end_date": "20260310",
                }
            }
        }
    ] * 3
    assert {
        call.params["playback"]["search_video_utility"]["date"]
        for call in fake_device.requests("searchVideoOfDay")
    } == {"20260310"}


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_browse_hub(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that a hub lists its cameras, by the names the user gave them, then their days."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, registered(hass)[CHILD]), ENTRY_ID
    )
    assert device is not None
    device_registry.async_update_device(device.id, name_by_user="Back gate")
    assert await browse(hass, ENTRY_ID) == snapshot(name="entry")
    assert await browse(hass, ENTRY_ID, CHILD) == snapshot(name="camera")
    assert await browse(hass, ENTRY_ID, CHILD, "20260310") == snapshot(name="day")
    assert fake_device.requests("searchDateWithVideo") == []
    assert fake_device.children[HUB_CAMERA_ID].requests("searchVideoWithUTC")
    assert (await browse_error(hass, ENTRY_ID, ROOT)).translation_key == (
        "recordings_unavailable"
    )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("init_integration")
async def test_browse_older_days_of_a_hub(
    hass: HomeAssistant, fake_device: FakeDevice
) -> None:
    """Test that the days of a paired camera go on from a folder of the older ones.

    The camera has recordings in March 2026 and, before them, on the last day
    of 2022 and on the first one of a camera hub.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    camera.set(
        "searchDateWithVideo",
        {
            "playback": {
                "search_results": [
                    {"search_results_0": {"date": text}}
                    for text in ("20220101", "20221231", "20260310")
                ]
            }
        },
    )

    pages = [await browse(hass, ENTRY_ID, CHILD)]
    for _ in range(2):
        part = pages[-1]["children"][-1]["media_content_id"].rpartition("/")[2]
        pages.append(await browse(hass, ENTRY_ID, CHILD, part))

    assert [
        (page["title"], [child["title"] for child in page["children"]])
        for page in pages
    ] == [
        ("Garden camera", ["2026-03-10", "… - 2025-03-31"]),
        ("… - 2025-03-31", ["2022-12-31", "… - 2022-11-30"]),
        ("… - 2022-11-30", ["2022-01-01"]),
    ]
    assert pages[1]["media_content_id"] == (
        f"{URI_SCHEME}{DOMAIN}/{ENTRY_ID}/{CHILD}/-20250331"
    )
    assert all(child["can_expand"] for page in pages for child in page["children"])


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("init_integration")
async def test_browse_days_to_come(hass: HomeAssistant) -> None:
    """Test that days asked up to one in the future go up to the present one."""
    assert [
        child["title"]
        for child in (await browse(hass, ENTRY_ID, CHILD, "-20991231"))["children"]
    ] == ["2026-03-10", "2026-03-09", "… - 2025-03-31"]


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize(
    ("parts", "translation_key"),
    [
        pytest.param((), "recordings_none_found", id="camera"),
        pytest.param(("-20250331",), "recordings_none_older", id="older_days"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_browse_hub_without_recordings(
    hass: HomeAssistant,
    fake_device: FakeDevice,
    parts: tuple[str, ...],
    translation_key: str,
) -> None:
    """Test that a hub that lists no day is not taken for one that holds nothing."""
    fake_device.children[HUB_CAMERA_ID].set("searchDateWithVideo", {"playback": {}})

    error = await browse_error(hass, ENTRY_ID, CHILD, *parts)

    assert error.translation_domain == DOMAIN
    assert error.translation_key == translation_key


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("init_integration")
async def test_browse_hub_camera_names(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test that a paired camera is titled by its registry name, else by its own name.

    The registry names the camera by the name it reports when it registers.
    """
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, registered(hass)[CHILD]), ENTRY_ID
    )
    assert device is not None
    assert device.name
    for name, title in (("Garden", "Garden"), (None, device.name)):
        device_registry.async_update_device(device.id, name=name)
        assert [
            child["title"] for child in (await browse(hass, ENTRY_ID))["children"]
        ] == [title]
        assert (await browse(hass, ENTRY_ID, CHILD))["title"] == title


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_browse_camera_held_for_its_own_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a camera that has an entry of its own is browsed under that entry only.

    The hub keeps a coordinator of the camera that reads nothing, even
    though the components the hub lists for it tell recordings: the camera
    leaves the folder of the hub, which then holds no recording device and
    is not listed, and the registry id of its device names nothing under
    the hub. That stays so while the device goes back to the hub, as when
    the entry of its own is removed, until the hub replaces that
    coordinator.
    """
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, HUB_CAMERA_ID, reachable=True
    )
    record(own.device)
    await setup_integration(hass, mock_config_entry)
    held = mock_config_entry.runtime_data.coordinators[HUB_CAMERA_ID]
    assert held.held
    assert has_recordings(held.device.info)
    assert held.device_id is not None

    assert [child["title"] for child in (await browse(hass))["children"]] == [
        own.entry.title
    ]
    assert (await browse(hass, ENTRY_ID))["children"] == []
    assert (await browse_error(hass, ENTRY_ID, held.device_id)).translation_key == (
        "recordings_unavailable"
    )
    assert (await browse(hass, own.entry.entry_id))["media_content_id"] == (
        media_id(hass, own.entry.entry_id, held.device_id)
    )

    device_registry.async_update_device(
        held.device_id, new_config_entry_id=mock_config_entry.entry_id
    )

    assert (await browse(hass))["children"] == []
    assert (await browse(hass, ENTRY_ID))["children"] == []
    assert (await browse_error(hass, ENTRY_ID, held.device_id)).translation_key == (
        "recordings_unavailable"
    )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("init_integration")
async def test_browse_camera_of_another_entry(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test that a paired camera whose device another entry holds is left out of its hub.

    This is the state of a device that moves from the hub to another entry
    before the hub lets its coordinator go: the entry that owns the device
    serves its recordings, so the hub neither lists nor browses it.
    """
    other = MockConfigEntry(
        domain=DOMAIN,
        entry_id=OTHER_ENTRY_ID,
    )
    other.add_to_hass(hass)
    device_id = registry_ids(hass)[CHILD]
    device_registry.async_update_device(device_id, new_config_entry_id=other.entry_id)

    assert (await browse(hass))["children"] == []
    assert (await browse(hass, ENTRY_ID))["children"] == []
    assert (await browse_error(hass, ENTRY_ID, device_id)).translation_key == (
        "recordings_unavailable"
    )


@pytest.mark.parametrize("fixture_name", RECORDING_FIXTURES)
async def test_browse_recording_device(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test that a config entry with a recording device is listed under its title."""
    assert [child["title"] for child in (await browse(hass))["children"]] == [
        init_integration.title
    ]


@pytest.mark.parametrize("fixture_name", WITHOUT_RECORDINGS)
@pytest.mark.usefixtures("init_integration")
async def test_browse_without_recording_device(hass: HomeAssistant) -> None:
    """Test that a config entry without any recording device is not listed."""
    assert (await browse(hass))["children"] == []


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    "parts",
    [
        ("not an identifier",),
        (ENTRY_ID, ROOT, "2026031"),
        (ENTRY_ID, ROOT, "20261340"),
        (ENTRY_ID, ROOT, "-20261340"),
        (ENTRY_ID, ROOT, "-20260310", EIGHT, EIGHT_ONE),
        (ENTRY_ID, ROOT, "20260310", EIGHT),
        (ENTRY_ID, ROOT, "20260310", EIGHT_ONE, EIGHT),
    ],
)
async def test_browse_invalid_identifier(
    hass: HomeAssistant, parts: tuple[object, ...]
) -> None:
    """Test that an identifier that does not match the patterns or names no day is refused."""
    assert (await browse_error(hass, *parts)).translation_key == (
        "recordings_invalid_identifier"
    )


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    "parts",
    [("01KUNKNOWNENTRY",), (ENTRY_ID, "0" * 32)],
)
async def test_browse_unavailable(
    hass: HomeAssistant, parts: tuple[object, ...]
) -> None:
    """Test that an entry or a device that is not loaded is refused."""
    assert (await browse_error(hass, *parts)).translation_key == (
        "recordings_unavailable"
    )


async def test_browse_unloaded_entry(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test that an entry that unloaded is neither listed nor browsed."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert (await browse(hass))["children"] == []
    assert (await browse_error(hass, ENTRY_ID)).translation_key == (
        "recordings_unavailable"
    )


@pytest.mark.usefixtures("init_integration")
async def test_browse_unknown_recording(hass: HomeAssistant) -> None:
    """Test that a recording the device does not list for the day is refused."""
    assert (
        await browse_error(hass, ENTRY_ID, ROOT, "20260310", EIGHT, NINE)
    ).translation_key == "recordings_unknown"


@pytest.mark.parametrize(
    ("answer", "translation_key"),
    [
        (NO_CARD, "sd_card_missing"),
        ({}, "recordings_unsupported"),
        ({"playback": {"search_results": []}}, "recordings_none"),
    ],
)
async def test_browse_days_failure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    answer: int | JsonObject,
    translation_key: str,
) -> None:
    """Test that a device without card, playback service or recordings gives a translated error."""
    fake_device.set("searchDateWithVideo", answer)
    error = await browse_error(hass, ENTRY_ID)
    assert error.translation_domain == DOMAIN
    assert error.translation_key == translation_key


async def test_browse_day_failure(
    hass: HomeAssistant, init_integration: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test that a day the device cannot search gives a translated error."""
    fake_device.set("searchVideoOfDay", NO_CARD)
    assert (
        await browse_error(hass, ENTRY_ID, ROOT, "20260310")
    ).translation_key == "sd_card_missing"


async def test_browse_closed_media(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test that a media service closed meanwhile gives its translated error."""
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    await coordinator.media.async_close()
    error = await browse_error(hass, ENTRY_ID)
    assert error.translation_domain == DOMAIN
    assert error.translation_key == "media_closed"


@pytest.mark.usefixtures("init_integration")
async def test_resolve(hass: HomeAssistant) -> None:
    """Test that a recording resolves to the relative URL of the view that serves it."""
    media = await async_resolve_media(
        hass, media_id(hass, ENTRY_ID, ROOT, "20260310", EIGHT, EIGHT_ONE), None
    )
    assert stable(hass, media.url) == (
        f"/api/{DOMAIN}/recordings/{ENTRY_ID}/{ROOT}/20260310/{EIGHT}/{EIGHT_ONE}.mp4"
    )
    assert media.mime_type == "video/mp4"


@pytest.mark.usefixtures("init_integration")
async def test_resolve_signed(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test that the URL handed to the frontend carries the signature of the user."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "media_source/resolve_media",
            "media_content_id": media_id(
                hass, ENTRY_ID, ROOT, "20260310", EIGHT, EIGHT_ONE
            ),
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert stable(hass, response["result"]["url"]).startswith(
        f"/api/{DOMAIN}/recordings/{ENTRY_ID}/{ROOT}/20260310/"
        f"{EIGHT}/{EIGHT_ONE}.mp4?authSig="
    )
    assert response["result"]["mime_type"] == "video/mp4"


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("parts", "translation_key"),
    [
        ((), "recordings_invalid_identifier"),
        ((ENTRY_ID, ROOT, "20260310"), "recordings_invalid_identifier"),
        (
            (ENTRY_ID, ROOT, "20260230", EIGHT, EIGHT_ONE),
            "recordings_invalid_identifier",
        ),
        (
            (ENTRY_ID, ROOT, "20260310", EIGHT_ONE, EIGHT),
            "recordings_invalid_identifier",
        ),
        (
            ("01KUNKNOWNENTRY", ROOT, "20260310", EIGHT, EIGHT_ONE),
            "recordings_unavailable",
        ),
        ((ENTRY_ID, "0" * 32, "20260310", EIGHT, EIGHT_ONE), "recordings_unavailable"),
        (
            (ENTRY_ID, CAMERA_ID, "20260310", EIGHT, EIGHT_ONE),
            "recordings_invalid_identifier",
        ),
        ((ENTRY_ID, ROOT, "20260310", FRESH, FRESH_END), "recordings_in_progress"),
    ],
)
async def test_resolve_refused(
    hass: HomeAssistant, parts: tuple[object, ...], translation_key: str
) -> None:
    """Test that an invalid identifier, an unknown device and a recording being written are refused."""
    with pytest.raises(Unresolvable) as raised:
        await async_resolve_media(hass, media_id(hass, *parts), None)
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == translation_key


@pytest.mark.parametrize("fixture_name", [DEFAULT_FIXTURE, HUB_FIXTURE])
@pytest.mark.parametrize(
    ("shift", "ended", "resolved"),
    [(3600, 120, True), (-3600, 30, False)],
    ids=["ahead", "behind"],
)
@pytest.mark.usefixtures("init_integration")
async def test_resolve_by_the_device_clock(
    hass: HomeAssistant,
    fake_device: FakeDevice,
    fixture_name: str,
    shift: int,
    ended: int,
    resolved: bool,
) -> None:
    """Test that the end of a recording is read on the clock of its device.

    A recording that ended two minutes ago on a clock an hour ahead is
    resolved, and one still written on a clock an hour behind is refused,
    whether the camera is reached directly or through its hub.
    """
    for device in (fake_device, *fake_device.children.values()):
        device.set("getClockStatus", device_clock(shift))
    end = int(NOW.timestamp() + shift) - ended
    media = media_id(
        hass,
        ENTRY_ID,
        ROOT if fixture_name == DEFAULT_FIXTURE else CHILD,
        "20260310",
        end - 60,
        end,
    )

    if resolved:
        assert (await async_resolve_media(hass, media, None)).url.endswith(
            f"/{end - 60}/{end}.mp4"
        )
    else:
        with pytest.raises(Unresolvable) as raised:
            await async_resolve_media(hass, media, None)
        assert raised.value.translation_key == "recordings_in_progress"


@pytest.mark.parametrize(
    ("fixture_name", "parts", "device_id"),
    [
        (DEFAULT_FIXTURE, (ENTRY_ID, ROOT), CAMERA_ID),
        (HUB_FIXTURE, (ENTRY_ID, CHILD), HUB_CAMERA_ID),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_no_device_id(
    hass: HomeAssistant, parts: tuple[object, ...], device_id: str
) -> None:
    """Test that no identifier, thumbnail or URL holds the identifier the device reports.

    A media player that plays a recording shows its identifier and its URL
    in its state, which every user sees.
    """
    day = await async_browse_media(hass, media_id(hass, *parts, "20260310"))
    media = await async_resolve_media(hass, day.children[0].media_content_id, None)
    text = json.dumps([day.as_dict(), media.url]).lower()

    assert registry_ids(hass)[str(parts[1])] in text
    assert device_id.lower() not in text


def unregister(hass: HomeAssistant, stand_in: str) -> None:
    """Remove the device of the test entry a stand-in names from the device registry."""
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier(
        (DOMAIN, registered(hass)[stand_in]), ENTRY_ID
    )
    assert device is not None
    registry.async_remove_device(device.id)


@pytest.mark.usefixtures("init_integration")
async def test_browse_unregistered_camera(hass: HomeAssistant) -> None:
    """Test that a camera missing from the device registry has no identifier to be browsed by."""
    unregister(hass, ROOT)
    assert (await browse_error(hass, ENTRY_ID)).translation_key == (
        "recordings_unavailable"
    )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("init_integration")
async def test_browse_unregistered_hub_camera(hass: HomeAssistant) -> None:
    """Test that a paired camera missing from the device registry is left out of its hub."""
    unregister(hass, CHILD)
    assert (await browse(hass, ENTRY_ID))["children"] == []
