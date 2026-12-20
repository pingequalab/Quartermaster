"""Bounded passive signatures from the reviewed public SquachWatch source.

Synthetic observations prove classifier behavior, not physical detection accuracy.
"""

import pytest

from quartermaster.alerts import recon


PREFIXES = (
    (0x0009bc, "axon", "BodyWorn"), (0x0016ed, "axon", "BodyWorn"),
    (0xfc019e, "axon", "VIEVU"), (0x9c83bf, "axon", "PRO-VISION"),
    (0x48468d, "axon", "Zepcam"), (0x002439, "axon", "Digital Barriers"),
    (0x001d4d, "alpr", "Carmen"), (0x00307e, "alpr", "Redflex"),
    (0x401233, "camera", "Dahua"), (0x0853b1, "camera", "EZVIZ"),
    (0xf05582, "camera", "Insta360"), (0x98a40e, "glasses", "Snap"),
    (0xb030c8, "drone", "Teal"), (0x14dd48, "drone", "Shield AI"),
)
SERVICES = ((0xfd3a, "Verkada"), (0xfd3b, "Verkada"), (0xfc2c, "Verkada"),
            (0xfea6, "GoPro"), (0xfea5, "GoPro"), (0xfc2d, "Insta360"),
            (0xfc2e, "Insta360"), (0xfc2f, "Insta360"), (0xfc30, "Insta360"))
COMPANIES = ((0x0d5b, "Axis"), (0x10d7, "Insta360"))


def address(prefix):
    raw = prefix.to_bytes(3, "big") + bytes((0x11, 0x22, 0x33))
    return ":".join("%02X" % value for value in raw)


def uuid(short):
    return "0000%04x-0000-1000-8000-00805f9b34fb" % short


def ble(**fields):
    return recon.classify_ble("C1:11:22:33:44:55", 1, recon.advertisement_from_properties(**fields))


@pytest.mark.parametrize("prefix,category,vendor", PREFIXES)
def test_new_prefix_is_medium_vendor_evidence_not_a_model_or_owner(prefix, category, vendor):
    from quartermaster.alerts import drive_watch

    found = recon.classify_wifi(address(prefix), "")
    assert (found["category"], found["confidence"]) == (category, recon.MEDIUM)
    assert vendor in found["vendor"] and "product/activity unverified" in found["evidence"]
    assert drive_watch.wifi_hint(address(prefix), "") == category
    # A randomized or group address cannot become vendor evidence.
    for flags in (0x010000, 0x020000, 0x030000):
        assert recon.classify_wifi(address(prefix | flags), "")["category"] is None
    assert recon.classify_ble(address(prefix), 1, b"\x02\x01\x06")["category"] is None


@pytest.mark.parametrize("short,vendor", SERVICES)
@pytest.mark.parametrize("as_data", (False, True))
def test_camera_member_service_is_bounded_medium_evidence(short, vendor, as_data):
    from quartermaster.alerts import drive_watch

    fields = {"service_data": {uuid(short): b"\x01"}} if as_data else {"uuids": [uuid(short)]}
    found = ble(**fields)
    assert (found["category"], found["confidence"], found["vendor"]) == ("camera", recon.MEDIUM, vendor)
    assert "model/recording unknown" in found["evidence"]
    assert drive_watch.ble_hint(fields) == "camera"


@pytest.mark.parametrize("cid,vendor", COMPANIES)
def test_camera_member_company_does_not_claim_a_specific_camera(cid, vendor):
    from quartermaster.alerts import drive_watch

    found = ble(manufacturer={cid: b"\x01"})
    assert (found["category"], found["confidence"], found["vendor"]) == ("camera", recon.MEDIUM, vendor)
    assert drive_watch.ble_hint({"manufacturer": {cid: b"\x01"}}) == "camera"


@pytest.mark.parametrize("short", [short for short, _ in SERVICES])
def test_uuid_lookalikes_and_payload_bytes_are_not_assigned_services(short):
    altered = uuid(short).replace("-8000-", "-8001-")
    assert ble(uuids=[altered])["category"] is None
    assert ble(manufacturer={0x0006: short.to_bytes(2, "little")})["category"] is None
    # The assigned value in a service's data is not a second UUID.
    assert ble(service_data={uuid(0x180f): short.to_bytes(2, "little")})["category"] is None
    malformed = bytes((4, 3, short & 0xff, short >> 8))
    found = recon.classify_ble("C1:11:22:33:44:55", 1, malformed)
    assert found["category"] is None and not found["payload_valid"]


@pytest.mark.parametrize("fields,category,confidence", [
    ({"uuids": [uuid(0xfd3a), uuid(0xfd5a)]}, "samsung_tag", recon.STRONG),
    ({"uuids": [uuid(0xfc2d), uuid(0xfc81)]}, "axon", recon.STRONG),
    ({"manufacturer": {0x10d7: b"\x01", 0x02f2: b"\x01"}}, "camera", recon.STRONG),
    ({"uuids": [uuid(0xfea6), uuid(0x3081)]}, "hacker", recon.STRONG),
    ({"manufacturer": {0x03c2: b"\x01"}, "uuids": [uuid(0xfe45), uuid(0xfd3a)]}, "glasses", recon.MEDIUM),
    ({"manufacturer": {0x0d53: b"\x01"}, "uuids": [uuid(0xfd5f), uuid(0xfc2d)]}, "glasses", recon.MEDIUM),
    ({"manufacturer": {0x05a7: b"\x01"}, "uuids": [uuid(0xfc2c)]}, "listener", recon.MEDIUM),
])
def test_broad_camera_members_do_not_replace_existing_specific_evidence(fields, category, confidence):
    found = ble(**fields)
    assert (found["category"], found["confidence"]) == (category, confidence)


@pytest.mark.parametrize("name", ("WardriveESP-A1B2", "iosESP-0123", "wardriveesp-abcd"))
def test_wardriver_bridge_names_are_weak_ble_hints(name, tmp_path):
    from quartermaster.alerts import drive_watch
    from tests.test_drive_watch import watch

    found = ble(name=name)
    assert (found["category"], found["confidence"]) == ("hacker", recon.LOW)
    assert drive_watch.ble_hint({"name": name}) is not None
    assert recon.classify_wifi("10:11:22:33:44:55", name)["category"] is None
    w = watch(tmp_path, drive_alert_types=["hacker"], drive_alert_min="medium")
    try:
        for _ in range(3):
            w.offer_ble({"address": "C1:11:22:33:44:55", "address_type": 1, "name": name, "rssi": -50})
            w.drain()
        assert w.alert_list() == [] and w.player.calls == []
    finally:
        w.stop()


@pytest.mark.parametrize("name", ("WardriveESP", "WardriveESP-A1B2C", "iosESP-12", "my iosESP-0123",
                                   "iosESP-G123", "WardriveESP-1234 cafe"))
def test_arbitrary_lookalike_names_do_not_match(name):
    assert ble(name=name)["category"] is None


def test_deferred_shared_hints_do_not_become_new_alerts():
    for prefix in (0x10746f, 0x9c862b, 0x9c06cf):
        assert recon.classify_wifi(address(prefix), "")["category"] is None
    assert ble(manufacturer={0x0fb2: b"\x01"})["category"] is None
    for mac in ("00:03:7F:50:00:01", "00:03:7F:4F:00:16"):
        assert recon.classify_wifi(mac, "")["confidence"] == recon.LOW
