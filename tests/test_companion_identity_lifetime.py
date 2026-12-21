"""A recording boundary cannot revoke an already verified physical identity."""

from copy import copy, deepcopy
from dataclasses import FrozenInstanceError, replace

import pytest

from quartermaster.nodes import companion_channels, esp32
from tests import test_scout_companion_integration
from tests.test_companion_channel_limits import connected, strict_firmware
from tests.test_nodes import ONE, TWO
from tests.test_scout_companion_integration import pump


companion = test_scout_companion_integration.companion


def verified_runtime(companion):
    manager, clock, device = connected(companion, band="5")
    _, _, _, port, connector = companion
    link = manager.links[TWO]
    # Match the real connector's continuing HELLO verification and the real
    # port's metadata. The fake only replaces the physical GPIO transport.
    port.profile = replace(connector.profile, expected_factory_id=TWO)
    port.verify_hello = port.profile.matches
    original_read = port.read_node_record

    def read():
        line, metadata = original_read()
        if metadata is not None:
            metadata["native_priority_order"] = True
        return line, metadata

    port.read_node_record = read
    pump(manager, clock, 5)
    return manager, clock, device, port, link


@pytest.mark.parametrize("boundary", ("timestamp", "read_generation", "none"))
def test_matching_hello_keeps_handshake_proof_across_recording_boundary(companion, boundary):
    manager, clock, device, port, link = verified_runtime(companion)
    requests = strict_firmware(device)
    before = deepcopy(manager.configured)
    receipt, scope = link.companion_identity, companion_channels.scope(link, "US")
    device.out.clear()
    device._hello()
    owner = object()
    if boundary == "timestamp":
        port.next_started_at = clock() - 1
        manager.attach(owner, lambda *_: None)
    elif boundary == "read_generation":
        port.before_read = lambda: manager.attach(owner, lambda *_: None)
    else:
        manager.attach(owner, lambda *_: None)
    assert link.pump()  # Old I is correctly fenced in both boundary cases.
    assert link.pump()  # H starts in the current recording.
    assert (link.identity is None) == (boundary != "none")
    assert link.companion_identity is receipt
    assert companion_channels.scope(link, "US") == scope
    assert manager.supported(TWO) and not link.closed
    pump(manager, clock)
    assert manager.active_count(owner) == 1 and TWO not in manager.refused
    plan, count = manager.plans[TWO], len(requests)
    manager._key = None
    manager._replan()
    pump(manager, clock, 2)
    assert manager.plans[TWO] is plan and len(requests) == count
    assert manager.configured == before
    manager.detach(owner)
    manager.disconnect_scout()


@pytest.mark.parametrize("field", ("factory", "legacy"))
def test_explicit_conflicting_identity_closes_only_companion_connection(companion, field):
    manager, clock, _, _, link = verified_runtime(companion)
    identity = dict(link.identity, **{field: ONE})
    link._fields(["I", "1", identity["factory"], identity["legacy"], "efuse6"], clock())
    assert link.closed and link.error == esp32.IDENTITY_REVIEW
    assert TWO not in manager.links


@pytest.mark.parametrize("field,index,value", (
    ("id", 2, ONE), ("firmware", 3, "0.4.0"), ("board", 7, "esp32-c5"),
    ("capabilities", 8, "wifi24+compat+noled+espnow+hub"),
))
def test_changed_hello_still_requires_fresh_verified_connection(companion, field, index, value):
    manager, clock, _, port, link = verified_runtime(companion)
    hello = list(port.verified_hello)
    hello[index] = value
    link._fields(hello, clock())
    assert link.closed and link.error == esp32.IDENTITY_REVIEW, field
    assert TWO not in manager.links


def test_receipt_is_immutable_and_cannot_be_reused_by_another_link_or_port(companion):
    manager, _, _, _, link = verified_runtime(companion)
    with pytest.raises(FrozenInstanceError):
        link.companion_identity.factory = ONE
    copied = copy(link)
    assert companion_channels.scope(copied, "US") == frozenset()
    old_port = link.port
    link.port = object()
    assert companion_channels.scope(link, "US") == frozenset()
    link.port = old_port
    del link.companion_identity
    assert companion_channels.scope(link, "US") == frozenset()
    assert not manager.supported(TWO)
    manager.disconnect_scout()


def test_generic_usb_and_air_identity_rules_are_unchanged(companion):
    manager, _, _, _, link = verified_runtime(companion)
    identity = dict(link.identity, factory=ONE)
    ordinary = copy(link)
    ordinary.transport = "usb"
    assert companion_channels.accepts_identity(ordinary, identity)
    assert companion_channels.scope(ordinary, "US") is None
    wireless = copy(link)
    wireless.AIR = True
    assert companion_channels.accepts_identity(wireless, identity)
    assert companion_channels.scope(wireless, "US") is None
    manager.disconnect_scout()
