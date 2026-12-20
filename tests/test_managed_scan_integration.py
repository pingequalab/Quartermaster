"""The user lease and privileged helper must agree before ordinary scans resume."""

import errno
import json

import pytest

from quartermaster.radio import autoconnect, managed_scan
from quartermaster.radio.helper_client import HelperError
from tests.test_exclusive_scans import OwnedRadios
from tests.test_managed_scan import Journal, System
from tests.test_radiod import radiod


class ConnectedClient:
    """The actual helper request parser and session, without a live OS socket."""

    def __init__(self, helper, trace):
        self.helper, self.trace = helper, trace
        self.session = helper.open_session(lambda _: None)
        self.features = frozenset(self.request("hello")["features"])
        self.closed = False

    def request(self, command, timeout=None, **args):
        response = self.session.handle(json.dumps(dict(cmd=command, **args)).encode())
        self.trace.append((command, dict(response)))
        if not response["ok"]:
            raise HelperError(response["error"])
        return response

    def close(self):
        if not self.closed:
            self.closed = True
            self.helper.close_session(self.session)


@pytest.fixture
def integrated(tmp_path):
    radios = OwnedRadios(tmp_path)
    journal, order, trace = Journal(), [], []
    system = System(journal, order)
    system.ident = autoconnect.System(net=radios.net).identity("wlan1")
    # The real journal only permits sysfs identities; temporary fixture files
    # supply inode/index values without becoming a real host USB directory.
    system.ident[0] = "/sys/devices/usb1/1-1"
    radios.unmanaged = False
    original_set = system.set_managed

    def set_managed(*args):
        original_set(*args)
        radios.unmanaged = not system.props["Managed"]
        trace.append(("managed", system.props["Managed"]))

    system.set_managed = set_managed
    helper = radiod.Helper(radios.system(), str(tmp_path / "helper-state.json"))
    clients = []

    def connect():
        client = ConnectedClient(helper, trace)
        clients.append(client)
        return client, "ready", ""

    lease = managed_scan.Lease(system, journal, connect=connect, sleep=lambda _: None)
    yield lease, system, journal, radios, helper, trace, connect
    for client in clients:
        client.close()


def test_real_helper_scan_completion_and_release_precede_managed_restore(integrated):
    lease, system, journal, radios, helper, trace, _ = integrated
    assert lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2]) == {"state": "ready"}
    result = lease.scan([5180, 5955])
    assert "Harbor" in result["text"] and not system.props["Managed"]
    assert lease.close(recording=True)
    release = next(i for i, item in enumerate(trace) if item[0] == "exclusive_release" and item[1].get("settled"))
    restored = trace.index(("managed", True))
    assert release < restored
    assert not journal.rows and not helper.exclusive and radios.events.closed
    assert (radios.net / "wlan1" / "flags").read_text() == "0x0"


@pytest.mark.parametrize("error", ["command failed (-95)", "command failed (-105)", "tool unavailable"])
def test_clean_start_refusal_can_restore_before_ordinary_fallback(integrated, error):
    lease, system, journal, radios, helper, trace, _ = integrated
    radios.abort.append((1, error))
    with pytest.raises(HelperError):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    assert not system.props["Managed"] and journal.rows
    assert lease.close(recording=True)
    assert system.props["Managed"] and not journal.rows and not helper.exclusive
    assert not any("trigger" in command for command in radios.calls)
    assert any(command == "exclusive_release" and result.get("settled") for command, result in trace
               if isinstance(result, dict))


def test_lost_completion_and_failed_kernel_drain_keep_managed_false(integrated):
    lease, system, journal, radios, helper, _, connect = integrated
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    radios.events.completed = OSError(errno.ETIMEDOUT, "completion lost")
    with pytest.raises(HelperError):
        lease.scan([5180, 5955])
    # Explicit cleanup and helper EOF both fail to prove the kernel idle.
    radios.abort.extend([(1, "command failed (-105)")] * 2)
    with pytest.raises(HelperError):
        lease.close(recording=True)
    assert not system.props["Managed"] and journal.rows and helper.exclusive
    assert journal.rows[0]["scan_sent"]
    # A later same-boot recovery can finish the old closed owner's barrier.
    recovered = managed_scan.Lease(system, journal, connect=connect, sleep=lambda _: None)
    assert recovered.close(recording=True)
    assert system.props["Managed"] and not journal.rows and not helper.exclusive


def test_new_worker_recovers_persisted_lease_after_old_helper_socket_closes(integrated):
    lease, system, journal, _, helper, trace, connect = integrated
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    lease.scan([5180, 5955])
    # Simulate the ordinary worker dying: socket EOF cleans the helper only.
    lease.client.close()
    assert not system.props["Managed"] and journal.rows and not helper.exclusive
    recovered = managed_scan.Lease(system, journal, connect=connect, sleep=lambda _: None)
    assert recovered.close(recording=True)
    assert system.props["Managed"] and not journal.rows
    assert sum(command == "exclusive_start" for command, _ in trace) == 2


def test_user_reclaim_after_matching_completion_does_not_abort_or_retoggle_radio(integrated):
    lease, system, journal, radios, helper, _, _ = integrated
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    lease.scan([5180, 5955])
    system.props.update(Managed=True, State=30)
    radios.unmanaged = False
    before = len(radios.calls)
    assert lease.close(recording=True)
    assert system.props["Managed"] and not journal.rows and not helper.exclusive
    assert [change[-1] for change in system.changes] == [False]
    assert not any(command[-2:] == ["scan", "abort"] for command in radios.calls[before:])
