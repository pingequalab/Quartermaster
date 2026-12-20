"""Listen in Radio: the entry, the rule shown once, the screen and its keys, and how it gives way to a scan."""

import signal
import sys
import threading

import pytest

from quartermaster.sdr import listen, runner
from quartermaster.ui import gfx, listen_screens, radio_screens, screens, stick_screens
from quartermaster.ui.gfx import W, font
from tests.fakes import SkyHardware
from tests.test_listen import Tools, broker
from tests.test_stick import stick_app
from tests.test_ui import Installed, press, screen_text, typed, wait_for

pytest.importorskip("numpy")
posix = pytest.mark.skipif(sys.platform == "win32", reason="the sound of rtl_fm is read from a pipe, as Linux has them")
pytestmark = pytest.mark.usefixtures("no_stray_radios")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """The waits of a real stick, cut short."""
    for name, seconds in (("SETTLE", 0.05), ("OPEN_WAIT", 0.3), ("START_WAIT", 1.0), ("SILENT", 1.0)):
        monkeypatch.setattr(listen, name, seconds)


def listen_app(tmp_path, tools=None, told=True, **settings):
    """An app with a stick and stand-ins for rtl_fm and the player."""
    app = stick_app(tmp_path, listen_told=told, country="US", **settings)
    app.radio = tools or Tools()
    app.stick_factory = lambda: broker(tmp_path, app.radio)
    return app


def open_listen(app):
    press(app, "A")
    app.screen.index = [entry[0] for entry in radio_screens.entries(app)].index("listen")
    press(app, "ENTER")
    assert isinstance(app.screen, listen_screens.ListenScreen)
    return app.screen


def playing(app, screen):
    wait_for(lambda: (app.step(0), screen.running() and screen.session.view.state == listen.PLAYING and
                      screen.session.view.hz == screen.hz and screen.session.view.mode == screen.mode)[1])
    app.step(0)


def stopped(app, screen):
    wait_for(lambda: (app.step(0), screen.job is None and app.sticks.holder == "")[1])


def radios(app):
    return [argv for argv in app.radio.started if "/usr/bin/rtl_fm" in argv]


def test_radio_lists_listen_before_the_stick_and_says_whether_it_can_play(tmp_path, drawn):
    app = listen_app(tmp_path)
    assert [entry[0] for entry in radio_screens.entries(app)] == ["aircraft", "lora", "listen", "stick", "spectrum",
                                                              "hackrf"]
    assert listen_screens.value(app) == ("Ready", gfx.GOLD)
    press(app, "A", "DOWN", "DOWN")
    text = screen_text(app, drawn).split("\n")
    assert "Listen" in text and "Ready" in text and radio_screens.HELP["listen"] in text
    assert font("ui", 9).getlength(radio_screens.HELP["listen"]) <= W - 20
    bare = listen_app(tmp_path / "bare", hw=SkyHardware(sdr=False))
    assert listen_screens.value(bare) == ("No stick", gfx.MUTED)
    app.start_wardrive()
    assert listen_screens.value(app) == ("Unavailable", gfx.AMBER)
    app.stop_wardrive()
    app.rtl.close()


def test_the_rule_for_listening_is_shown_once_and_has_to_be_accepted(tmp_path, drawn):
    app = listen_app(tmp_path, told=False)
    press(app, "A", "DOWN", "DOWN", "ENTER")
    assert isinstance(app.screen, screens.Confirm)
    words = " ".join(screen_text(app, drawn).split("\n"))
    assert "Listen never transmits." in words and "differs by country" in words
    press(app, "ESC")
    assert isinstance(app.screen, radio_screens.RadioMenu) and app.cfg["listen_told"] is False
    press(app, "ENTER", "ENTER")
    assert isinstance(app.screen, listen_screens.ListenScreen) and app.cfg["listen_told"] is True
    press(app, "ESC")
    stopped(app, app.screen) if isinstance(app.screen, listen_screens.ListenScreen) else None
    press(app, "ENTER")
    assert isinstance(app.screen, listen_screens.ListenScreen), "the second time it opens at once"
    press(app, "ESC")
    wait_for(lambda: app.sticks is None or app.sticks.holder == "")
    app.shutdown()


def test_without_numpy_listen_says_so_and_does_not_open(tmp_path, monkeypatch):
    app = listen_app(tmp_path)
    monkeypatch.setattr(listen, "_numpy", [False])
    press(app, "A", "DOWN", "DOWN", "ENTER")
    assert isinstance(app.screen, radio_screens.RadioMenu) and app.toast_text == listen.NO_NUMPY
    assert listen_screens.value(app) == ("Unavailable", gfx.AMBER)


def test_every_hint_of_the_listen_screen_fits_in_the_footer(tmp_path):
    app = listen_app(tmp_path, hw=SkyHardware(sdr=False))
    screen = open_listen(app)
    idle = [("OK", "Listen"), ("P", "Presets"), ("O", "More"), ("Esc", "Back")]
    busy = [("Z/C", "Tune"), ("F/X", "Squelch"), ("R", "Rec"), ("O", "More"), ("Esc", "Back")]
    assert screen.hints(app) == idle
    for hints in (idle, busy):
        x = 4
        for key, label in hints:
            x += int(font("monob", 8).getlength(key)) + 6 + 3 + font("ui", 9).getlength(label)
            assert x <= W, "%s %s ends inside the screen" % (key, label)
            x += 8


def test_listen_opens_without_a_stick_and_says_why_it_does_not_play(tmp_path, drawn):
    app = listen_app(tmp_path, hw=SkyHardware(sdr=False))
    screen = open_listen(app)
    text = screen_text(app, drawn).split("\n")
    assert "FM radio" in text and "98.100" in text and "MHz" in text and stick_screens.NO_STICK in text
    assert not screen.running() and app.radio.started == []
    press(app, "ENTER")
    assert app.toast_text == stick_screens.NO_STICK
    press(app, "RIGHT", "RIGHT")
    assert screen.hz == 98500000 and "98.500" in screen_text(app, drawn).split("\n")
    press(app, "ESC")
    assert app.cfg["listen_hz"] == 98500000 and app.cfg["listen_band"] == "fm"


def test_the_presets_and_the_keys_set_what_is_listened_to(tmp_path, drawn):
    app = listen_app(tmp_path, hw=SkyHardware(sdr=False))
    screen = open_listen(app)
    press(app, "P")
    assert isinstance(app.screen, screens.Picker)
    assert [option[1] for option in app.screen.options] == ["FM radio", "Airband", "Air emergency", "Weather radio",
                                                           "Marine VHF", "FRS and GMRS", "2 m ham radio"]
    press(app, "DOWN", "DOWN", "DOWN", "ENTER")
    assert (screen.hz, screen.mode, screen.band.key) == (162550000, listen.NFM, "wx")
    press(app, "RIGHT")
    assert screen.hz == 162400000, "the channels go around"
    press(app, "S")
    assert app.toast_text == "This preset goes by channels"
    press(app, "UP", "UP", "UP", "DOWN")
    assert screen.squelch == 2
    text = " ".join(screen_text(app, drawn).split("\n"))
    assert "Weather radio" in text and "162.400" in text and "Squelch 2" in text and "Clarity" in text
    press(app, "P", "UP", "UP", "UP", "ENTER")
    press(app, "UP")
    assert screen.mode == listen.WFM and app.toast_text == "FM radio has no squelch" and screen.squelch == 2
    press(app, "V")
    assert screen.volume == "high" and app.toast_text == "Volume high"
    press(app, "V", "V")
    assert screen.volume == "medium"
    press(app, "G", "DOWN", "DOWN", "ENTER")
    assert screen.gain == listen.GAINS[2]
    press(app, "P", "DOWN", "ENTER")
    assert screen.band.key == "air" and screen.mode == listen.AM and screen.size == 25000
    press(app, "S", "UP", "ENTER")
    assert screen.size == 12500
    press(app, "M")
    assert screen.mode == listen.NFM
    press(app, "ESC")
    assert {key: app.cfg[key] for key in app.cfg if key.startswith("listen_") and key != "listen_told"} == {
        "listen_hz": 118000000, "listen_mode": "nfm", "listen_band": "air", "listen_step": 12500,
        "listen_squelch": 2, "listen_gain": listen.GAINS[2], "listen_volume": "medium"}
    again = open_listen(app)
    assert (again.hz, again.mode, again.band.key, again.size, again.squelch) == (118000000, "nfm", "air", 12500, 2)


def test_a_frequency_can_be_typed_and_a_wrong_one_is_asked_again(tmp_path, drawn):
    app = listen_app(tmp_path, hw=SkyHardware(sdr=False))
    screen = open_listen(app)
    press(app, "1")
    assert isinstance(app.screen, screens.TextInput) and app.screen.value == "1"
    typed(app, "21.5")
    press(app, "ENTER")
    assert app.screen is screen and (screen.hz, screen.mode, screen.band.key) == (121500000, listen.AM, "air"), \
        "it takes the preset it lies in, and never the one of a single channel"
    text = screen_text(app, drawn).split("\n")
    assert "121.500" in text and "Airband" in text
    press(app, "1")
    typed(app, "01.1")
    press(app, "ENTER")
    assert (screen.hz, screen.mode, screen.band.key, screen.size) == (101100000, listen.WFM, "fm", 200000)
    press(app, "RIGHT")
    assert screen.hz == 101300000, "stepped the way FM radio is spaced here, from where it was typed"
    press(app, "4")
    typed(app, "62.5625")
    press(app, "ENTER", "RIGHT")
    assert screen.band.key == "frs" and screen.hz == 462587500, "a typed channel is a channel of its preset"
    press(app, "1")
    typed(app, "21.5")
    press(app, "ENTER")
    press(app, "9")
    typed(app, "999")
    press(app, "ENTER")
    assert isinstance(app.screen, screens.TextInput) and app.screen.value == "9999"
    assert app.toast_text == listen_screens.RANGE and screen.hz == 121500000
    press(app, "ESC")
    assert app.screen is screen
    press(app, "O")
    assert [option[1] for option in app.screen.options] == [
        "Listen", "Presets", "Type a frequency", "Mode", "Step", "Gain", "Volume", "Record", "Recordings"]
    press(app, "DOWN", "DOWN", "ENTER")
    assert isinstance(app.screen, screens.TextInput)
    typed(app, "446.00625")
    press(app, "ENTER")
    assert screen.hz == 446006250 and "446.00625" in screen_text(app, drawn).split("\n")
    assert screen.band is None and screen.mode == listen.NFM, "no preset holds it here: free tuning"
    press(app, "R")
    assert app.toast_text == "Nothing is playing to record"


@posix
def test_opening_listen_plays_and_the_arrows_move_the_stick_once(tmp_path, drawn):
    app = listen_app(tmp_path)
    screen = open_listen(app)
    playing(app, screen)
    assert radios(app)[0][radios(app)[0].index("-f") + 1] == "98100000"
    text = screen_text(app, drawn).split("\n")
    assert "Playing" in text and "98.100" in text and "Sound" in text
    assert screen.hints(app)[0] == ("Z/C", "Tune")
    press(app, "RIGHT", "RIGHT", "RIGHT")
    assert screen.hz == 98700000 and "98.700" in screen_text(app, drawn).split("\n"), "shown at once"
    playing(app, screen)
    assert [argv[argv.index("-f") + 1] for argv in radios(app)] == ["98100000", "98700000"]
    assert app.cfg["listen_hz"] == 0, "nothing is saved while tuning"
    held = threading.Event()
    real = app.radio.kill
    app.sticks.kill = lambda pid, sig: (held.wait(5), real(pid, sig))
    press(app, "ENTER")
    text = screen_text(app, drawn).split("\n")
    assert screen.running() and not screen.playing(), "asked to stop, and still letting go of the stick"
    assert "Playing" not in text and stick_screens.LETTING_GO in text and screen.hints(app)[0] == ("OK", "Listen")
    press(app, "R")
    assert app.toast_text == "Nothing is playing to record" and not screen.session.recording
    press(app, "ENTER")
    assert len(radios(app)) == 2, "OK again while it lets go starts no second radio"
    assert app.toast_text == stick_screens.LETTING_GO, "and the press is answered"
    held.set()
    app.sticks.kill = real
    stopped(app, screen)
    assert "Stopped" in screen_text(app, drawn).split("\n") and screen.hints(app)[0] == ("OK", "Listen")
    press(app, "ENTER")
    playing(app, screen)
    press(app, "ESC")
    assert isinstance(app.screen, radio_screens.RadioMenu) and app.cfg["listen_hz"] == 98700000
    wait_for(lambda: app.sticks.holder == "")
    assert all(radio.signals == [signal.SIGTERM] for radio in app.radio.radios)
    app.shutdown()


@posix
def test_the_clock_correction_and_the_gain_are_handed_to_the_radio(tmp_path):
    app = listen_app(tmp_path, sdr_ppm=-7, listen_gain=297, listen_hz=162550000, listen_mode="nfm",
                     listen_band="wx")
    screen = open_listen(app)
    playing(app, screen)
    argv = radios(app)[0]
    assert argv[argv.index("/usr/bin/rtl_fm"):] == ["/usr/bin/rtl_fm", "-d", "0", "-f", "162550000", "-M", "fm", "-s",
                                                    "16000", "-g", "29.7", "-p", "-7", "-"]
    press(app, "UP", "UP")
    assert screen.session.squelch == 2
    press(app, "V")
    assert screen.session.volume == "high"
    app.shutdown()
    assert screen.gone and app.radio.radios[0].returncode == 0


@posix
def test_no_listening_starts_or_goes_on_during_a_scan(tmp_path, monkeypatch, drawn):
    app = listen_app(tmp_path)
    monkeypatch.setattr(type(app), "recon_running", property(lambda self: True))
    screen = open_listen(app)
    assert not screen.running() and app.radio.started == []
    assert "Recon comes first. Listen after it" in screen_text(app, drawn).split("\n")
    press(app, "ENTER")
    assert app.toast_text == "Recon comes first. Listen after it" and app.radio.started == []
    monkeypatch.setattr(type(app), "recon_running", property(lambda self: False))
    press(app, "ENTER")
    playing(app, screen)
    monkeypatch.setattr(type(app), "fox_running", property(lambda self: True))
    stopped(app, screen)
    assert app.toast_text == "The fox hunt comes first. Listen stopped"
    assert app.radio.radios[0].signals == [signal.SIGTERM]
    app.shutdown()


@posix
def test_a_wardrive_asked_for_while_listening_starts_once_the_stick_is_free(tmp_path):
    app = listen_app(tmp_path, adsb=True)
    screen = open_listen(app)
    playing(app, screen)
    held = threading.Event()
    real = app.radio.kill
    app.sticks.kill = lambda pid, sig: (held.wait(5), real(pid, sig))
    assert app.start_wardrive() is False and not app.wardriving
    assert app.toast_text == "Letting go of the RTL-SDR stick" and app.rtl.started == []
    held.set()
    wait_for(lambda: app.sticks.holder == "")
    assert not app.wardriving
    wait_for(lambda: (app.step(0), app.wardriving)[1])
    assert isinstance(app.screen, screens.Wardrive) and screen.gone
    assert app.radio.radios[0].signals == [signal.SIGTERM] and app.drive.aircraft is not None
    app.stop_wardrive()
    app.rtl.close()


@posix
def test_leaving_listen_never_waits_and_coming_back_plays_once_the_stick_is_free(tmp_path):
    app = listen_app(tmp_path)
    screen = open_listen(app)
    playing(app, screen)
    held = threading.Event()
    real = app.radio.kill
    app.sticks.kill = lambda pid, sig: (held.wait(5), real(pid, sig))
    press(app, "ESC")
    assert isinstance(app.screen, radio_screens.RadioMenu) and app.sticks.holder == listen.NAME
    assert stick_screens.value(app) == ("Letting go", gfx.AMBER)
    assert listen_screens.value(app) == ("Letting go", gfx.AMBER), "nothing plays any more: it is not said to"
    assert screens.sky_ready(app) == (False, stick_screens.LETTING_GO)
    again = open_listen(app)
    assert not again.running() and len(app.radio.radios) == 1
    held.set()
    playing(app, again)
    assert len(app.radio.radios) == 2 and screen.job.over
    app.shutdown()


@posix
def test_a_recording_is_made_listed_and_deleted(tmp_path, drawn):
    app = listen_app(tmp_path, listen_hz=162550000, listen_mode="nfm", listen_band="wx")
    screen = open_listen(app)
    playing(app, screen)
    press(app, "R")
    wait_for(lambda: screen.session.view.rec is not None)
    assert any(line.startswith("Recording 00:0") for line in screen_text(app, drawn).split("\n"))
    wait_for(lambda: screen.session.recording_path is not None and screen.session.recording_path.exists() and
             screen.session.recording_path.stat().st_size > 44)
    press(app, "L")
    assert "Recording" in screen_text(app, drawn).split("\n"), "the one that is being recorded is marked"
    press(app, "D")
    assert app.toast_text == "Stop the recording first" and isinstance(app.screen, listen_screens.Recordings)
    assert screen.session.recording_path.exists()
    press(app, "ESC")
    press(app, "R")
    wait_for(lambda: (app.compose(), app.toast_text == listen.SAVED)[1])
    press(app, "L")
    assert isinstance(app.screen, listen_screens.Recordings)
    text = screen_text(app, drawn).split("\n")
    assert "1 recording" in text and "162.550 NFM" in text
    assert screen.running(), "looking at the recordings does not stop the radio"
    press(app, "D", "Y")
    assert app.toast_text == "Recording deleted" and listen.recordings(tmp_path / "listen") == []
    assert "No recordings saved yet" in screen_text(app, drawn).split("\n")
    press(app, "ESC", "ESC")
    wait_for(lambda: app.sticks.holder == "")
    app.shutdown()


@posix
def test_a_radio_that_cannot_start_is_said_in_words_and_can_be_tried_again(tmp_path, drawn):
    tools = Tools(fails=OSError(8, "Exec format error"))
    app = listen_app(tmp_path, tools)
    screen = open_listen(app)
    stopped(app, screen)
    assert "Listen could not start: Exec format error" in screen_text(app, drawn).split("\n")
    assert screen.hints(app)[0] == ("OK", "Listen")
    tools.fails = None
    press(app, "ENTER")
    playing(app, screen)
    assert screen.failed == ""
    app.shutdown()


@posix
def test_a_newer_install_waits_while_listening(tmp_path):
    app = listen_app(tmp_path)
    screen = open_listen(app)
    playing(app, screen)
    app.update_watch = Installed("9.9.9")
    app.restart_if_updated()
    assert app.running and app.restart_for is None and "9.9.9 is installed" in app.toast_text
    press(app, "ESC")
    wait_for(lambda: app.sticks.holder == "")
    app.restart_if_updated()
    assert app.restart_for == "9.9.9"
    app.shutdown()


def test_the_recordings_list_is_empty_in_words(tmp_path, drawn):
    app = listen_app(tmp_path, hw=SkyHardware(sdr=False))
    open_listen(app)
    press(app, "L")
    text = screen_text(app, drawn).split("\n")
    assert "No recordings saved yet" in text and app.screen.hints(app) == [("Esc", "Back")]
    assert runner.Stream("x", lambda hold: "").over is False


def test_a_radio_that_cannot_be_handed_the_stick_says_so_and_never_asks_for_ever(tmp_path, drawn):
    """Listen opened while the stick cannot be handed over and nothing has it: there is nothing to wait for, so it
    must not ask again and again, which would keep the screen from ever drawing."""
    app = listen_app(tmp_path)
    shut = broker(tmp_path, app.radio)
    shut.close()
    app.stick_factory = lambda: shut
    screen = open_listen(app)
    for _ in range(3):
        app.step(0)
    assert not screen.running() and app.radio.started == [] and not app._calls
    assert listen_screens.NOT_STARTED in " ".join(screen_text(app, drawn).split("\n"))
    press(app, "ENTER")
    assert app.toast_text == listen_screens.NOT_STARTED and not app._calls, "and not that the stick is being let go"
    assert font("bold", 10).getlength(listen_screens.NOT_STARTED) <= W - 32


def test_the_list_of_commands_does_what_it_said_when_it_was_opened(tmp_path):
    """What plays can change while the list is open. A row that said Listen must then never stop the radio, and one
    that said Stop must never start it."""
    from types import SimpleNamespace
    app = listen_app(tmp_path, hw=SkyHardware(sdr=False))
    screen = open_listen(app)
    press(app, "O")
    assert app.screen.options[0][:2] == ("listen", "Listen") and app.screen.options[7][:2] == ("record_on", "Record")
    stops = []
    screen.stop = lambda app: stops.append(1)
    screen.job = SimpleNamespace(over=False)
    screen.session = SimpleNamespace(told=(0, "", ""), recording=True, record=lambda on: stops.append(on),
                                     view=listen.View(listen.PLAYING, screen.hz, screen.mode, 0.5, True, "", "", 3))
    press(app, "ENTER")
    assert stops == [], "it began to play while the list was open: Listen does not stop it"
    press(app, "O")
    assert app.screen.options[0][:2] == ("stop", "Stop") and app.screen.options[7][:2] == ("record_off",
                                                                                         "Stop recording")
    screen.session.recording = False
    for _ in range(7):
        press(app, "DOWN")
    press(app, "ENTER")
    assert stops == [False], "the recording ended by itself meanwhile: Stop recording starts no new one"
    press(app, "O")
    screen.job = screen.session = None
    press(app, "ENTER")
    assert stops == [False] and app.radio.started == [], "it ended while the list was open: Stop starts nothing"


@pytest.mark.parametrize("size", [128, 240])
def test_on_a_square_hat_listen_shows_all_of_it_inside_the_screen(tmp_path, monkeypatch, size):
    from types import SimpleNamespace
    from tests.fakes import Display
    from tests.test_square_ui import on_hat, words
    monkeypatch.setattr(Display, "profile", {128: "st7735-128", 240: "st7789-240"}[size], raising=False)
    monkeypatch.setattr(Display, "width", size, raising=False)
    monkeypatch.setattr(Display, "height", size, raising=False)
    app = listen_app(tmp_path, hw=SkyHardware(sdr=False), listen_hz=156800000, listen_mode="nfm",
                     listen_band="marine", listen_squelch=4)
    screen = open_listen(app)
    assert app.square is not None
    found = words(on_hat(app, monkeypatch))
    assert "Marine VHF" in found and "156.800 MHz" in found and "Ch 16" in found and "listen" in found
    assert stick_screens.NO_STICK.split()[0] in found, "why it does not play is on the screen, not beside it"
    screen.job = SimpleNamespace(over=False)
    screen.session = SimpleNamespace(told=(0, "", ""), recording=True, view=listen.View(
        listen.PLAYING, screen.hz, screen.mode, 0.62, True, "auto", listen.LOUD, 75))
    found = words(on_hat(app, monkeypatch))
    assert "Rec 01:15" in found and "Playing" in found and "OK stop" in found and "NFM" in found
    screen.session.recording, screen.session.view = False, screen.session.view._replace(rec=None, state=listen.QUIET)
    found = words(on_hat(app, monkeypatch))
    assert " 62 " in " %s " % found and "Quiet" in found
    screen.stopping = True
    assert "OK listen" in words(on_hat(app, monkeypatch))
    screen.job = screen.session = None
