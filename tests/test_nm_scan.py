"""Request acceptance is separate from physical scan completion; no real bus is used."""

import threading

import pytest

from quartermaster.radio import nm_scan, wifi


class Message:
    def __init__(self, owner, path, interface, method, signature="", *args):
        self.owner, self.path, self.interface, self.method = owner, path, interface, method
        self.signature, self.args = signature, args


class Reply:
    def __init__(self, *values, error=None):
        self.values, self.error = list(values), error

    def get_type(self):
        return 3 if self.error else 2

    def get_args_list(self):
        return self.values

    def get_error_name(self):
        return self.error


class Bus:
    def __init__(self):
        self.calls, self.closed = [], False
        self.owner, self.path = ":1.42", nm_scan.ROOT + "/Devices/2"
        self.scan_reply = Reply()

    def get_is_connected(self):
        return not self.closed

    def close(self):
        self.closed = True

    def send_message_with_reply_and_block(self, call, timeout, /):
        self.calls.append((call, timeout))
        method = call.method if hasattr(call, "method") else call.get_member()
        if method == "GetNameOwner":
            return Reply(self.owner)
        if method == "GetDeviceByIpIface":
            return Reply(self.path)
        assert method == "RequestScan"
        if isinstance(self.scan_reply, Exception):
            raise self.scan_reply
        return self.scan_reply


def requester(bus, **kwargs):
    return nm_scan.Requester("wlan1", bus_factory=lambda: bus, make_message=Message, **kwargs)


def test_requests_reuse_private_connection_and_send_unrestricted_empty_dictionary():
    bus, opened = Bus(), []
    held = nm_scan.Requester("wlan1", bus_factory=lambda: opened.append(bus) or bus, make_message=Message)
    assert held.request() and held.request()
    assert opened == [bus]
    assert [call.method for call, _ in bus.calls] == ["GetNameOwner", "GetDeviceByIpIface", "RequestScan", "RequestScan"]
    assert all(timeout == 2.0 for _, timeout in bus.calls)
    for call, _ in bus.calls[-2:]:
        assert (call.owner, call.path, call.interface) == (bus.owner, bus.path, nm_scan.WIRELESS)
        assert call.signature == "a{sv}" and call.args == ({},)
    held.close()
    assert bus.closed and not held.request() and len(bus.calls) == 4


def test_actual_binding_encodes_empty_options_without_interactive_auth_or_autostart():
    dbus = pytest.importorskip("dbus")
    bus = Bus()
    held = nm_scan.Requester("wlan1", bus_factory=lambda: bus)
    assert held.request()
    request = bus.calls[-1][0]
    assert request.get_destination() == bus.owner
    assert request.get_path() == bus.path
    assert request.get_interface() == nm_scan.WIRELESS
    assert request.get_signature() == "a{sv}"
    assert request.get_args_list() == [dbus.Dictionary({}, signature="sv")]
    assert not request.get_auto_start()
    if hasattr(request, "get_allow_interactive_authorization"):
        assert not request.get_allow_interactive_authorization()
    held.close()


@pytest.mark.parametrize("bad", [None, "org.freedesktop.NetworkManager", ":1.invalid", "/unrelated"])
def test_bad_setup_owner_never_sends_scan_and_permits_cli_fallback(bad):
    bus = Bus()
    bus.owner = bad
    held = requester(bus)
    assert not held.request() and bus.closed
    assert [call.method for call, _ in bus.calls] == ["GetNameOwner"]


@pytest.mark.parametrize("bad", [None, "/", "/org/freedesktop/NetworkManager/Devices/not-a-number"])
def test_bad_device_path_never_sends_scan(bad):
    bus = Bus()
    bus.path = bad
    assert not requester(bus).request()
    assert all(call.method != "RequestScan" for call, _ in bus.calls)


def test_unavailable_setup_falls_back_without_repeated_bus_setup_until_retry():
    now, opened = [50.0], []

    def unavailable():
        opened.append(now[0])
        raise OSError("bus unavailable")
    held = nm_scan.Requester("wlan1", bus_factory=unavailable, make_message=Message, clock=lambda: now[0])
    assert not held.request() and not held.request() and opened == [50.0]
    now[0] = 80.0
    assert not held.request() and opened == [50.0, 80.0]


@pytest.mark.parametrize("error", sorted(nm_scan.STALE))
def test_stale_owner_or_device_is_resolved_again_only_on_next_scheduled_request(error):
    bus = Bus()
    bus.scan_reply = Reply(error=error)
    held = requester(bus)
    assert held.request() and len(bus.calls) == 3
    bus.owner, bus.path, bus.scan_reply = ":1.64", nm_scan.ROOT + "/Devices/8", Reply()
    assert held.request()
    assert [call.method for call, _ in bus.calls] == ["GetNameOwner", "GetDeviceByIpIface", "RequestScan"] * 2
    assert bus.calls[-1][0].owner == ":1.64" and bus.calls[-1][0].path.endswith("/8")


@pytest.mark.parametrize("error", sorted(nm_scan.UNSUPPORTED))
def test_explicit_unsupported_method_permits_cli_fallback(error):
    bus = Bus()
    bus.scan_reply = Reply(error=error)
    assert requester(bus).request() is False and bus.closed


@pytest.mark.parametrize("error", sorted(nm_scan.UNSUPPORTED | nm_scan.STALE))
def test_binding_that_raises_explicit_dbus_rejection_uses_same_recovery(error):
    class DBusError(Exception):
        def get_dbus_name(self):
            return error
    bus = Bus()
    bus.scan_reply = DBusError("explicit rejection")
    held = requester(bus)
    assert held.request() is (error not in nm_scan.UNSUPPORTED)
    assert held.owner is None and held.path is None


@pytest.mark.parametrize("response", [TimeoutError("reply lost"), OSError("connection broke"),
                                      Reply(error=nm_scan.BUS + ".Error.NoReply"),
                                      Reply(error=nm_scan.NM + ".Device.NotAllowed")])
def test_uncertain_reply_and_known_rejection_do_not_issue_immediate_cli_duplicate(response):
    bus, commands = Bus(), []
    bus.scan_reply = response
    held = wifi.AdapterScanner({"interface": "wlan1"}, requester=requester(bus),
                               runner=lambda args, **kwargs: commands.append(args))
    held._ask()
    assert commands == []
    assert [call.method for call, _ in bus.calls].count("RequestScan") == 1
    held.close()


def test_setup_failure_preserves_existing_nmcli_request_and_timeout(monkeypatch):
    commands = []

    def unavailable():
        raise OSError("no bus")
    held = wifi.AdapterScanner({"interface": "wlan1"},
                               requester=nm_scan.Requester("wlan1", bus_factory=unavailable),
                               runner=lambda args, **kwargs: commands.append((args, kwargs)))
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    held._ask()
    assert commands[0][0] == ["nmcli", "device", "wifi", "rescan", "ifname", "wlan1"]
    assert commands[0][1]["timeout"] == 10


def test_a_lost_bus_is_replaced_without_reusing_its_owner_and_device_names():
    first, second = Bus(), Bus()
    second.owner, second.path = ":2.4", nm_scan.ROOT + "/Devices/9"
    buses = iter((first, second))
    held = nm_scan.Requester("wlan1", bus_factory=lambda: next(buses), make_message=Message)
    assert held.request()
    first.closed = True
    assert held.request()
    assert [call.method for call, _ in second.calls] == ["GetNameOwner", "GetDeviceByIpIface", "RequestScan"]
    assert second.calls[-1][0].owner == ":2.4"


def test_one_adapters_slow_request_does_not_serialize_another_adapter():
    entered, release = threading.Event(), threading.Event()

    class SlowBus(Bus):
        def send_message_with_reply_and_block(self, call, timeout, /):
            if call.method == "RequestScan":
                entered.set()
                assert release.wait(3)
            return super().send_message_with_reply_and_block(call, timeout)
    slow, fast = requester(SlowBus()), requester(Bus())
    thread = threading.Thread(target=slow.request)
    thread.start()
    try:
        assert entered.wait(2)
        assert fast.request()
        assert thread.is_alive()
    finally:
        release.set()
        thread.join(3)
        slow.close()
        fast.close()
    assert not thread.is_alive()


def test_automatic_restricted_failure_cannot_fall_through_to_direct_or_networkmanager(monkeypatch):
    from quartermaster.radio.helper_client import HelperError
    commands, requested = [], []

    class Helper:
        features = {"scan_freqs"}

        def request(self, *args, **kwargs):
            raise HelperError("adapter unavailable")

    class Requester:
        def request(self):
            requested.append(True)
            return True

    held = wifi.AdapterScanner({"interface": "wlan1", "scan_policy": "auto-highband", "scan_freqs": [5180],
                                "helper": Helper()}, requester=Requester(),
                               runner=lambda args, **kwargs: commands.append(args))
    with pytest.raises(wifi.ScanUnavailable, match="adapter unavailable"):
        held.scan()
    assert commands == requested == [] and held.scan_policy_failed


@pytest.mark.parametrize("busy", [False, True])
def test_exclusive_helper_completion_does_not_wait_on_stale_app_events_or_retry_busy(busy):
    from quartermaster.radio.helper_client import HelperError
    calls = []

    class Helper:
        features = {"scan_freqs"}

        def request(self, command, **args):
            calls.append((command, args))
            if busy:
                raise HelperError("radio busy (-16)")
            return {"text": ""}

    class StaleEvents:
        def start(self):
            pytest.fail("exclusive helper owns its own completion tracking")
    held = wifi.AdapterScanner({"interface": "wlan1", "scan_policy": "auto-highband", "scan_freqs": [5180, 5955],
                                "helper": Helper()}, runner=lambda *a, **k: pytest.fail("no fallback command"))
    held.events = StaleEvents()
    held.sleep = lambda _: pytest.fail("no legacy busy retry or event wait")
    if busy:
        with pytest.raises(wifi.ScanUnavailable, match="busy"):
            held.scan()
    else:
        assert held.scan() == [] and held.method == "helper"
    assert calls == [("scan", {"iface": "wlan1", "freqs": [5180, 5955]})]


def test_plan_pins_effective_adapter_until_scan_ends_and_failure_precedes_next_prepare(monkeypatch):
    events = []

    class Plan:
        def prepare(self, adapter, halt):
            events.append("prepare")
            return dict(adapter, scan_error="waiting for restoration")

        def failed(self, adapter, exc):
            assert adapter["scan_error"] == "waiting for restoration"
            events.append("failed")

        def release(self, interface):
            assert interface == "wlan1"
            events.append("release")
    source = {"interface": "wlan1", "scan_plan": Plan()}
    held = wifi.AdapterScanner(source)
    for _ in range(2):
        with pytest.raises(wifi.ScanUnavailable, match="waiting for restoration"):
            held.scan()
        assert held.adapter is source and held._scan_adapter is None
    held.close()
    assert events == ["prepare", "failed", "prepare", "failed", "release"]


def test_hotplug_reusing_interface_closes_old_requester_before_new_scanner_runs():
    sequence, started = [], [threading.Event(), threading.Event()]
    made = []

    class Request:
        def __init__(self, index):
            self.index = index

        def close(self):
            sequence.append((self.index, "closed"))

    class Scanner(wifi.AdapterScanner):
        def __init__(self, adapter):
            self.index = len(made)
            super().__init__(adapter, requester=Request(self.index))
            made.append(self)

        def scan(self):
            sequence.append((self.index, "started"))
            started[self.index].set()
            self.halt.wait(3)
            return []
    fleet = wifi.WifiFleet([{"interface": "wlan1", "phy": "phy1"}], lambda *args: None, scanner=Scanner)
    fleet.start()
    try:
        assert started[0].wait(1)
        fleet.refresh([{"interface": "wlan1", "phy": "phy2"}])
        assert started[1].wait(1)
        assert sequence[:3] == [(0, "started"), (0, "closed"), (1, "started")]
    finally:
        fleet.stop()
    assert sequence[-1] == (1, "closed")
