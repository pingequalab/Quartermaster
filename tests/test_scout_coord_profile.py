"""A new coordination image does not invalidate the installed Scout host setup."""

from dataclasses import replace
import json
import os

import pytest

from quartermaster.nodes import esp32, scout_managed, scout_profile
from tests.test_nodes import TWO, node_cfg
from tests import test_scout_managed as managed

shared = managed.shared
OLD = scout_profile.PROFILE["firmware"]
NEW = scout_profile.COORD_FIRMWARE
CAPS = scout_managed.FirmwareProfile(OLD).capabilities


def approved(tmp_path):
    path = tmp_path / scout_profile.MARKER
    path.parent.mkdir(parents=True)
    (tmp_path / "etc").chmod(0o755)
    path.parent.chmod(0o755)
    path.write_text(json.dumps(scout_profile.PROFILE))
    path.chmod(0o644)
    before = path.read_bytes()
    profile = scout_profile.approved(cardputer=True, root=tmp_path, owner=os.getuid())
    assert path.read_bytes() == before
    assert scout_profile.approved(cardputer=False, root=tmp_path, owner=os.getuid()) is None
    return profile


@pytest.mark.parametrize("firmware,caps", ((OLD, CAPS), (NEW, scout_profile.COORD_CAPABILITIES)))
def test_existing_marker_accepts_only_exact_known_image_pairs(tmp_path, firmware, caps):
    profile = approved(tmp_path)
    assert profile.firmware == OLD and profile.baudrate == 38400
    hello = dict(protocol="1", id=TWO, firmware=firmware, chip="1.2", flash_mb=4, psram_mb=0,
                 board="scout-c5", capabilities=caps, country="US", state="idle")
    assert profile.matches(hello)
    for changed in (dict(firmware="1.3.3-scout-gpio-exp.99"), dict(board="c5"), dict(chip="1.0"),
                    dict(capabilities=caps | {"unreviewed"}), dict(capabilities=caps - {"gpio-flow2"})):
        assert not profile.matches(dict(hello, **changed))
    other_caps = CAPS if firmware == NEW else scout_profile.COORD_CAPABILITIES
    assert not profile.matches(dict(hello, capabilities=other_caps))


@pytest.mark.parametrize("firmware,caps", ((OLD, CAPS), (NEW, scout_profile.COORD_CAPABILITIES)))
def test_gpio_connection_is_pinned_to_the_image_it_verified(shared, tmp_path, firmware, caps):
    device, env, leases, connector = managed.connection(shared)
    connector.profile = approved(tmp_path)
    device.node.firmware, device.node.caps = firmware, "+".join(sorted(caps))
    port = connector.open()
    try:
        assert port.profile.firmware == firmware and port.profile.capabilities == caps
        assert port.profile.compatible_firmware == ()
        hello = esp32.hello_record(port.verified_hello)
        assert port.verify_hello(hello)
        other = NEW if firmware == OLD else OLD
        assert not port.verify_hello(dict(hello, firmware=other,
            capabilities=scout_profile.COORD_CAPABILITIES if other == NEW else CAPS))
        assert all(state == managed.snapshot() for state in env.snapshots)
    finally:
        port.close()
    assert env.closed and leases.owner is None


def test_switching_between_known_images_during_a_connection_still_closes_it(shared, tmp_path):
    device, env, leases, connector = managed.connection(shared)
    connector.profile = approved(tmp_path)
    device.node.firmware, device.node.caps = NEW, "+".join(sorted(scout_profile.COORD_CAPABILITIES))
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    device.node.firmware, device.node.caps = OLD, "+".join(sorted(CAPS))
    device.node._hello()
    device.flush()
    for _ in range(4):
        manager.pump()
    assert TWO not in manager.links and manager.node(TWO)["error"] == esp32.IDENTITY_REVIEW
    assert env.closed and leases.owner is None


@pytest.mark.parametrize("variants", ([], ((OLD, CAPS),), ((NEW, ()),), ((NEW, CAPS - {"gpio-flow2"}),),
                                     ((NEW, CAPS),) * 3, ((True, CAPS),), ((NEW,),)))
def test_malformed_or_ambiguous_profile_variants_are_unavailable(variants):
    profile = replace(scout_managed.FirmwareProfile(OLD, accepted=True), compatible_firmware=variants)
    assert profile.image_capabilities(OLD) is None
    connector = scout_managed.ScoutConnector(cardputer=True, enabled=True, profile=profile)
    assert not connector.available()
