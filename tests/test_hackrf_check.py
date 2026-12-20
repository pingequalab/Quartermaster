"""HackRF host checks use USB identity/permissions and help text, never receive or transmit."""

from contextlib import contextmanager
import os
from pathlib import Path
import pytest

from quartermaster.aircraft import hackrf
from quartermaster.sdr import hackrf_check


SERIAL = "a" * 32
DEVICE = dict(kind="hackrf", serial=SERIAL, port="1-2", label="HackRF Pro")
TRANSFER_HELP = "\n".join("[%s value]" % option for option in
                          ("-d", "-r", "-f", "-s", "-b", "-a", "-p", "-l", "-g")) + "\n-r - stdout"
DECODER_HELP = ("--ifile path ('-' for stdin)\n--iformat UC8\n--raw Show messages hex values\n"
                "--no-fix\n--version Show version")


def available(name):
    return "/test/bin/" + name if name in ("hackrf_transfer", "dump1090-fa") else None


def compatible_probe(transfer, decoder, *, cancelled=None):
    return hackrf.Tools(transfer, decoder, "dump1090-fa test")


@contextmanager
def unoccupied(serial):
    yield


def check(**overrides):
    args = dict(which=available, inventory=lambda: [DEVICE], access=lambda _: True,
                reserve=unoccupied, probe=compatible_probe)
    args.update(overrides)
    return hackrf_check.inspect(**args)


def by_name(result):
    return {item["name"]: item for item in result["checks"]}


def test_host_check_only_probes_help_and_version_and_releases_its_reservation(monkeypatch):
    calls, leases = [], []

    def capture(argv, launcher, timeout, cancelled=None):
        calls.append(argv)
        return TRANSFER_HELP if argv[-1] == "-h" else DECODER_HELP if argv[-1] == "--help" else "dump1090-fa test"

    @contextmanager
    def reserve(serial):
        leases.append(("acquired", serial))
        try:
            yield
        finally:
            leases.append(("released", serial))

    def refuse(*args, **kwargs):
        pytest.fail("A readiness check must not open a receiver or construct RF commands")

    monkeypatch.setattr(hackrf, "_capture", capture)
    monkeypatch.setattr(hackrf, "Transport", refuse)
    monkeypatch.setattr(hackrf, "commands", refuse)
    result = check(probe=hackrf.probe, reserve=reserve)
    assert calls == [["/test/bin/hackrf_transfer", "-h"], ["/test/bin/dump1090-fa", "--help"],
                     ["/test/bin/dump1090-fa", "--version"]]
    assert leases == [("acquired", SERIAL), ("released", SERIAL)]
    assert result["ready"] and result["rf_tested"] is False
    assert result["sample_rate"] == 2400000 and result["spectrum"] is False


@pytest.mark.parametrize("tools", [(), ("hackrf_transfer",), ("dump1090-fa",)])
def test_missing_tools_do_not_start_a_capability_probe(tools):
    result = check(which=lambda name: name if name in tools else None,
                   probe=lambda *a, **kw: pytest.fail("missing tools were executed"))
    assert not result["ready"] and not by_name(result)["Software"]["ok"]
    assert "Install hackrf and dump1090-fa" in by_name(result)["Software"]["detail"]


def test_decoder_banner_is_reduced_to_a_readable_version():
    result = check(probe=lambda *a, **kw: hackrf.Tools("t", "d",
                   "----- | dump1090 ModeS Receiver dump1090-fa unknown | build options ENABLE_RTLSDR -----"))
    assert by_name(result)["Software"]["detail"] == "dump1090-fa unknown"


@pytest.mark.parametrize("error", [hackrf.Unavailable("Use the FlightAware dump1090-fa 2.4 MS/s decoder"),
                                  OSError("local path must not appear in the UI")])
def test_incompatible_or_failed_probe_is_an_incomplete_check(error):
    def probe(transfer, decoder, *, cancelled=None):
        raise error

    result = check(probe=probe)
    assert not result["ready"] and result["rf_tested"] is False
    detail = by_name(result)["Software"]["detail"]
    assert detail == (str(error) if isinstance(error, hackrf.Unavailable) else "Host check failed")


@pytest.mark.parametrize("permission", [False, None])
def test_unknown_or_denied_usb_permissions_never_report_ready(permission):
    result = check(access=lambda _: permission)
    assert not result["ready"] and not by_name(result)["USB"]["ok"]
    assert by_name(result)["USB"]["detail"] == (
        "HackRF USB permission was denied. Check its udev rules" if permission is False else "Not checked")


def test_busy_receiver_does_not_report_ready_or_take_over_its_session():
    def reserve(serial):
        assert serial == SERIAL
        raise hackrf.Busy("This HackRF is already in use. Close its other session first")

    result = check(reserve=reserve)
    assert not result["ready"]
    assert by_name(result)["Status"]["detail"] == "This HackRF is already in use. Close its other session first"


def test_pinned_serial_selects_only_that_receiver_and_is_used_for_its_reservation():
    other = dict(DEVICE, serial="b" * 32, port="1-3", label="HackRF One")
    selected, reserved = [], []

    @contextmanager
    def reserve(serial):
        reserved.append(serial)
        yield

    def access(device):
        selected.append(device)
        return True

    result = check(serial=SERIAL.upper(), inventory=lambda: [other, DEVICE], access=access, reserve=reserve)
    assert result["ready"] and result["device"] == DEVICE
    assert selected == [DEVICE] and reserved == [SERIAL]


@pytest.mark.parametrize("serial,devices", [(SERIAL, []), (SERIAL, [dict(DEVICE, serial="b" * 32)]),
                                          ("", [DEVICE, dict(DEVICE, serial="b" * 32)]),
                                          ("../invalid", [DEVICE])])
def test_absent_ambiguous_or_invalid_receiver_never_falls_back(serial, devices):
    def refuse(*args):
        pytest.fail("An unresolved receiver must not have permissions or ownership checked")

    result = check(serial=serial, inventory=lambda: devices, access=refuse, reserve=refuse)
    assert result["device"] is None and not result["ready"]
    assert not by_name(result)["Receiver"]["ok"]


def test_cancelled_check_skips_help_commands_and_passes_cancellation_to_probe():
    result = check(cancelled=lambda: True, probe=lambda *a, **kw: pytest.fail("cancelled probe was started"))
    assert not result["ready"] and by_name(result)["Software"]["detail"] == "Check cancelled"
    cancel = lambda: False
    received = []

    def probe(transfer, decoder, *, cancelled=None):
        received.append(cancelled)
        raise hackrf.Unavailable("Check cancelled")

    result = check(cancelled=cancel, probe=probe)
    assert received == [cancel] and not result["ready"]
    assert by_name(result)["Software"]["detail"] == "Check cancelled"


def test_usb_access_reads_sysfs_and_checks_permissions_without_opening_usb(tmp_path, monkeypatch):
    folder = tmp_path / "sysfs" / DEVICE["port"]
    folder.mkdir(parents=True)
    (folder / "busnum").write_text("1")
    (folder / "devnum").write_text("23")
    node = tmp_path / "dev" / "001" / "023"
    node.parent.mkdir(parents=True)
    node.write_bytes(b"not a receiver")
    opened, permitted = [], []
    real_open = Path.open

    def open_path(path, *args, **kwargs):
        assert path != node, "The USB node was opened"
        opened.append(path)
        return real_open(path, *args, **kwargs)

    def access(path, flags):
        permitted.append((path, flags))
        return True

    monkeypatch.setattr(Path, "open", open_path)
    monkeypatch.setattr(hackrf_check.os, "access", access)
    assert hackrf_check.usb_access(DEVICE, tmp_path / "sysfs", tmp_path / "dev") is True
    assert opened == [folder / "busnum", folder / "devnum"]
    assert permitted == [(node, os.R_OK | os.W_OK)]


@pytest.mark.parametrize("bus,number", [("bad", "2"), ("0", "2"), ("1000", "2"), ("1", "1000")])
def test_unknown_usb_device_numbers_are_not_ready(tmp_path, bus, number):
    folder = tmp_path / DEVICE["port"]
    folder.mkdir()
    (folder / "busnum").write_text(bus)
    (folder / "devnum").write_text(number)
    assert hackrf_check.usb_access(DEVICE, tmp_path, tmp_path / "missing") is None


class CheckApp:
    def __init__(self):
        self.cfg = {"adsb_hackrf_serial": SERIAL}
        self.wardriving = self.recon_running = self.fox_running = False
        self.sky = None
        self.dirty = False
        self.callbacks, self.messages = [], []

    def call_soon(self, callback):
        self.callbacks.append(callback)

    def toast(self, text, *args):
        self.messages.append(text)


@pytest.fixture
def ui_check(monkeypatch):
    from quartermaster.ui import hackrf_screens

    workers = []

    class Worker:
        def __init__(self, target, **kwargs):
            self.target = target
            self.started = False
            workers.append(self)

        def start(self):
            self.started = True

    monkeypatch.setattr(hackrf_screens.threading, "Thread", Worker)
    return hackrf_screens, CheckApp(), workers


def test_ui_check_is_explicit_single_worker_and_uses_the_saved_serial(ui_check, monkeypatch):
    screens, app, workers = ui_check
    calls = []
    expected = check()

    def inspect(serial, *, cancelled):
        calls.append((serial, cancelled()))
        return expected

    monkeypatch.setattr(hackrf_check, "inspect", inspect)
    screen = screens.HackRFCheck()
    assert workers == [] and screen.result is None
    assert "Not checked yet" in str(screen.rows(app))
    screen.begin(app)
    screen.begin(app)
    assert len(workers) == 1 and workers[0].started
    workers[0].target()
    assert screen.result is None and screen.worker is workers[0]
    assert calls == [(SERIAL, False)]
    app.callbacks.pop()()
    assert screen.result is expected and screen.worker is None and app.dirty
    assert "Host checks passed; reception not tested." in str(screen.rows(app))
    assert "Check again" in str(screen.hints(app))


@pytest.mark.parametrize("close_before_run", [False, True])
def test_ui_late_completion_cannot_update_a_closed_check(ui_check, monkeypatch, close_before_run):
    screens, app, workers = ui_check
    screen = screens.HackRFCheck()
    monkeypatch.setattr(hackrf_check, "inspect", lambda *a, **kw: check())
    screen.begin(app)
    if close_before_run:
        screen.closed(app)
    workers[0].target()
    screen.closed(app)
    for callback in app.callbacks:
        callback()
    assert screen.cancel.is_set() and screen.result is None and not app.dirty
    screen.begin(app)
    assert len(workers) == 1


@pytest.mark.parametrize("active", ["wardriving", "recon_running", "fox_running", "sky"])
def test_ui_check_cannot_run_during_an_active_radio_session(ui_check, active):
    screens, app, workers = ui_check
    setattr(app, active, object() if active == "sky" else True)
    screen = screens.HackRFCheck()
    screen.begin(app)
    assert not workers and screen.worker is None
    assert app.messages == ["Close the active radio session first"]


def test_ui_worker_start_failure_does_not_leave_checking_forever(ui_check, monkeypatch):
    screens, app, workers = ui_check

    def failed(worker):
        raise RuntimeError("cannot start thread")

    screen = screens.HackRFCheck()
    with monkeypatch.context() as patch:
        patch.setattr(screens.threading.Thread, "start", failed)
        screen.begin(app)
    assert screen.worker is None and screen.error == "Host check failed"
    assert "Checking" not in str(screen.rows(app))
    screen.begin(app)
    assert len(workers) == 2 and screen.worker is workers[-1]


def test_ui_probe_failure_is_reported_on_the_screen_thread_and_can_retry(ui_check, monkeypatch):
    screens, app, workers = ui_check
    noted = []

    def failed(*args, **kwargs):
        raise OSError("private host detail")

    monkeypatch.setattr(hackrf_check, "inspect", failed)
    monkeypatch.setattr(screens.faults, "note", noted.append)
    screen = screens.HackRFCheck()
    screen.begin(app)
    workers[0].target()
    assert screen.error == "" and screen.worker is workers[0]
    app.callbacks.pop()()
    assert screen.error == "Host check failed" and screen.worker is None
    assert "private host detail" not in str(screen.rows(app))
    assert noted == ["Checking HackRF host tools"]
    screen.begin(app)
    assert len(workers) == 2


def test_ui_radio_menu_opens_host_check_without_starting_it(tmp_path, monkeypatch):
    from quartermaster.ui import hackrf_screens, radio_screens
    from tests.test_ui import make_app, press

    monkeypatch.setattr(hackrf_check, "inspect", lambda *a, **kw: pytest.fail("Opening the menu ran a check"))
    app = make_app(tmp_path)
    app.open("Radio")
    app.screen.index = next(index for index, entry in enumerate(radio_screens.entries(app)) if entry[0] == "hackrf")
    press(app, "ENTER")
    assert isinstance(app.screen, hackrf_screens.HackRFCheck)
    assert app.screen.worker is None and app.screen.result is None
    press(app, "ESC")
    assert isinstance(app.screen, radio_screens.RadioMenu)


@pytest.mark.parametrize("size", [128, 240])
def test_ui_hackrf_check_renders_and_scrolls_on_both_diy_displays(tmp_path, monkeypatch, size):
    from quartermaster.ui import hackrf_screens, radio_screens
    from tests.fakes import Display
    from tests.test_square_ui import on_hat, words
    from tests.test_ui import make_app, press

    monkeypatch.setattr(Display, "profile", {128: "st7735-128", 240: "st7789-240"}[size], raising=False)
    monkeypatch.setattr(Display, "width", size, raising=False)
    monkeypatch.setattr(Display, "height", size, raising=False)
    app = make_app(tmp_path)
    app.open("Radio")
    app.screen.index = next(index for index, entry in enumerate(radio_screens.entries(app)) if entry[0] == "hackrf")
    assert "HackRF" in words(on_hat(app, monkeypatch))
    press(app, "ENTER")
    assert isinstance(app.screen, hackrf_screens.HackRFCheck)
    app.screen.result = check()
    text = []
    for _ in range(30):
        assert app.compose().size == (size, size)
        text.append(words(on_hat(app, monkeypatch)))
        press(app, "DOWN")
    visible = " ".join(text)
    assert "Serial" in visible and "Spectrum" in visible and "reception" in visible
    assert "USB" in visible and "Not installed" in visible
    press(app, "ESC")
    assert isinstance(app.screen, radio_screens.RadioMenu)
