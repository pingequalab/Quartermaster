"""Explicit BlueZ controller choices leave the automatic and node paths alone."""

from types import SimpleNamespace

import pytest

from quartermaster.radio.ble import BleScanner, ScanUnavailable
from quartermaster.modes import engine, recon_engine
from quartermaster.system import config
from tests.fakes import QuietFleet
from tests.test_engine import ADAPTERS, FakeGPS
from tests.test_core import FIX


BUILTIN = "/org/bluez/hci0"
USB = "/org/bluez/hci1"
OBJECTS = {
    BUILTIN: {"org.bluez.Adapter1": {"Powered": True, "Discovering": True}},
    USB: {"org.bluez.Adapter1": {"Powered": True, "Discovering": True}},
    BUILTIN + "/dev_AA": {"org.bluez.Device1": {"Address": "AA:00:00:00:00:01", "RSSI": -61}},
    USB + "/dev_BB": {"org.bluez.Device1": {"Address": "BB:00:00:00:00:02", "RSSI": -58}},
}


def adapters():
    return [{"name": "hci0", "external": False}, {"name": "hci1", "external": True}]


class Interface:
    def __init__(self, calls):
        self.calls = calls

    def Get(self, *args, **kwargs):
        return True

    def SetDiscoveryFilter(self, *args, **kwargs):
        self.calls.append("filter")

    def StartDiscovery(self, **kwargs):
        self.calls.append("start")

    def StopDiscovery(self, **kwargs):
        self.calls.append("stop")


def open_scanner(source, objects=OBJECTS, available=adapters, **options):
    calls = []
    scanner = BleScanner(source=source, adapters=available, **options)
    scanner.dbus = SimpleNamespace(Interface=lambda obj, name: Interface(calls), Boolean=bool, String=str,
                                   exceptions=SimpleNamespace(DBusException=RuntimeError))
    bus = SimpleNamespace(get_object=lambda name, path: path)
    manager = SimpleNamespace(GetManagedObjects=lambda **kwargs: objects)
    scanner._start_discovery(bus, manager, objects, {})
    return scanner, calls


@pytest.mark.parametrize("source,selected,mac", [
    ("auto", BUILTIN, "AA:00:00:00:00:01"),
    ("external", USB, "BB:00:00:00:00:02"),
    ("internal", BUILTIN, "AA:00:00:00:00:01"),
])
def test_the_chosen_controller_is_the_only_one_read(source, selected, mac):
    scanner, calls = open_scanner(source)
    try:
        assert scanner.adapter_path == selected
        assert [item["address"] for item in scanner.scan()] == [mac]
        assert calls == ["filter", "start"]
    finally:
        scanner.close()


def test_auto_does_not_consult_sysfs_or_change_the_existing_choice():
    scanner, _ = open_scanner("auto", available=lambda: pytest.fail("Auto must not inspect USB topology"))
    assert scanner.adapter_path == BUILTIN


def test_cardputer_preference_uses_builtin_even_when_usb_is_listed_first():
    objects = dict(reversed(list(OBJECTS.items())))
    scanner, _ = open_scanner("auto", objects=objects, prefer_internal=True)
    assert scanner.adapter_path == BUILTIN
    assert [item["address"] for item in scanner.scan()] == ["AA:00:00:00:00:01"]
    scanner.close()


def test_builtin_preference_preserves_usb_fallback_and_explicit_assignment():
    available = lambda: [{"name": "hci1", "external": True, "radio_id": "bt:usb"}]
    scanner, _ = open_scanner("auto", available=available, prefer_internal=True)
    assert scanner.adapter_path == USB
    scanner.close()
    available = lambda: [{"name": "hci0", "external": False, "radio_id": "bt:internal"},
                         {"name": "hci1", "external": True, "radio_id": "bt:usb"}]
    scanner, _ = open_scanner("auto", available=available, prefer_internal=True,
                              assignments={"bt:usb": "selected"})
    assert scanner.adapter_path == USB
    scanner.close()


def test_builtin_preference_respects_disabled_builtin_radio():
    available = lambda: [{"name": "hci0", "external": False, "radio_id": "bt:internal"},
                         {"name": "hci1", "external": True, "radio_id": "bt:usb"}]
    scanner, _ = open_scanner("auto", available=available, prefer_internal=True,
                              assignments={"bt:internal": "off"})
    assert scanner.adapter_path == USB
    scanner.close()


def test_builtin_preference_closes_its_private_bus_with_bounded_stop():
    scanner, _ = open_scanner("auto", prefer_internal=True)
    seen = []
    scanner.bus = SimpleNamespace(close=lambda: seen.append("closed"))
    scanner.adapter = SimpleNamespace(StopDiscovery=lambda **kwargs: seen.append(kwargs))
    scanner.close()
    assert seen == [{"timeout": 3}, "closed"]


def test_usb_only_refuses_the_builtin_and_recovers_after_hotplug():
    state = {"objects": {key: value for key, value in OBJECTS.items() if not key.startswith(USB)},
             "adapters": [adapters()[0]]}
    scanner = BleScanner(source="external", adapters=lambda: state["adapters"])
    calls = []
    scanner.dbus = SimpleNamespace(Interface=lambda obj, name: Interface(calls), Boolean=bool, String=str,
                                   exceptions=SimpleNamespace(DBusException=RuntimeError))
    bus = SimpleNamespace(get_object=lambda name, path: path)
    manager = SimpleNamespace(GetManagedObjects=lambda **kwargs: state["objects"])
    with pytest.raises(ScanUnavailable, match="No USB Bluetooth adapter found"):
        scanner._start_discovery(bus, manager, state["objects"], {})
    assert calls == [] and not scanner.started
    state.update(objects=OBJECTS, adapters=adapters())
    scanner._start_discovery(bus, manager, state["objects"], {})
    assert scanner.adapter_path == USB
    assert [item["address"] for item in scanner.scan()] == ["BB:00:00:00:00:02"]
    scanner.close()


def test_saved_choice_is_valid_and_auto_is_the_default():
    assert config.DEFAULTS["ble_source"] == "auto"
    choices = next(choices for key, label, choices, help_text in config.SETTINGS if key == "ble_source")
    assert [value for value, label in choices] == ["auto", "external", "internal"]


def test_wardrive_and_recon_apply_a_changed_choice_on_the_next_start(tmp_path, monkeypatch):
    made = []

    class FakeScanner:
        def __init__(self, **kwargs):
            self.source = kwargs.get("source", "auto")
            made.append(self)

        def scan(self):
            return []

        def close(self):
            pass

    monkeypatch.setattr(engine, "BleScanner", FakeScanner)
    monkeypatch.setattr(recon_engine, "BleScanner", FakeScanner)
    drive = engine.Wardrive({"ble_source": "external"}, FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS,
                            fleet=QuietFleet)
    drive.start()
    assert drive.ble.source == "external"
    drive.stop()
    drive.cfg["ble_source"] = "internal"
    drive.start()
    assert drive.ble.source == "internal"
    drive.stop()

    recon = recon_engine.Recon({"ble_source": "external"}, FakeGPS(FIX), root=tmp_path,
                               adapters=ADAPTERS, fleet=QuietFleet)
    recon.start()
    assert recon.ble.source == "external"
    recon.stop()
    recon.cfg["ble_source"] = "auto"
    recon.start()
    assert recon.ble.source == "auto"
    recon.stop()
    assert [scanner.source for scanner in made] == ["external", "internal", "external", "auto"]
