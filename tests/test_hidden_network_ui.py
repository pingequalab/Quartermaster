"""Names learned previously are UI hints, never presented as a current SSID."""

import copy
from types import SimpleNamespace

import pytest

from quartermaster.system import language
from quartermaster.ui import gfx, recon_screens, screens
from quartermaster.ui.square import SquareUI
from quartermaster.ui.wifi_text import network_title, radio_details


@pytest.fixture(autouse=True)
def english_again():
    language.set_language("en")
    yield
    language.set_language("en")


def wifi(**extra):
    return dict(transport="wifi", address="02:00:00:33:44:55", name="", previous_name="",
                channel=36, frequency=5180, band="5", security="WPA2", rssi=-67, best_rssi=-60,
                count=3, last_seen=98, first_seen=80, **extra)


def test_unknown_networks_have_distinct_short_ap_identifiers():
    assert network_title("", "", "02:00:00:33:44:55") == "Hidden 33:44:55"
    assert network_title("", "", "02:00:00:33:44:56") == "Hidden 33:44:56"
    assert network_title("", "", "") == "(hidden network)"


def test_current_name_wins_and_history_is_explicit():
    assert network_title("Current SSID", "Old SSID", "02:00:00:33:44:55") == "Current SSID"
    assert network_title("", "Old SSID", "02:00:00:33:44:55") == "Previously: Old SSID"
    assert radio_details("6", 5, "WPA3", -63) == "6G ch5 WPA3 -63 dBm"
    assert radio_details("", None, "", None) == "?G ch? ? ? dBm"


@pytest.mark.parametrize("previous", ("", "Example SSID"))
def test_recon_detail_keeps_unknown_identity_separate_from_history(previous):
    device = wifi()
    device["previous_name"] = previous
    before = copy.deepcopy(device)
    app = SimpleNamespace(recon=SimpleNamespace(device=lambda *key: device, clock=lambda: 100))
    rows = recon_screens.ReconDetail("wifi", device["address"]).rows(app)
    values = {label: value for label, value, *_ in rows if label}
    assert values["Name"] == "(hidden)"
    assert values["BSSID"] == device["address"]
    assert values["Band"] == "5 GHz"
    assert values["Channel"] == "36  ·  5180 MHz"
    assert values["Security"] == "WPA2"
    assert values["Signal"] == "-67 dBm now, best -60 dBm"
    sentences = [str(value) for label, value, *_ in rows if not label]
    if previous:
        assert "Previously seen as: Example SSID" in sentences
        assert "Remembered name; not confirmed now." in sentences
    else:
        assert "No network name is available for this access point." in sentences
    assert device == before


@pytest.mark.parametrize("code", language.CODES)
def test_history_labels_translate_without_translating_the_received_name(code):
    language.set_language(code)
    actual = "Signal"
    assert str(network_title(actual, "Old", "02:00:00:33:44:55")) == actual
    historical = network_title("", actual, "02:00:00:33:44:55")
    assert isinstance(historical, language.Message)
    assert actual in str(historical)
    assert str(historical) != actual
    if code != "en":
        assert str(historical) != "Previously: Signal"


def fake_drive():
    devices = [SimpleNamespace(kind="WIFI", mac="02:00:00:33:44:55", name="", previous_name="",
                               band="5", channel=36, security="WPA2", rssi=-67, ignored=False),
               SimpleNamespace(kind="WIFI", mac="02:00:00:44:55:66", name="", previous_name="Example SSID",
                               band="6", channel=5, security="WPA3", rssi=-63, ignored=False),
               SimpleNamespace(kind="WIFI", mac="02:00:00:55:66:77", name="Current SSID", previous_name="Old",
                               band="2.4", channel=6, security="WPA2", rssi=-70, ignored=False)]
    status = dict(elapsed=60, gps={"valid": True}, wifi=3, ble=0, rows=3, bands={"2.4": 1, "5": 1, "6": 1},
                  error="", gps_weak=False, ble_error="", adapters=[], active_nodes=1, waiting_for_fix=False)
    drive = SimpleNamespace(status=lambda: status, tracker=SimpleNamespace(recent=lambda limit, kinds: devices[:limit]),
                            guard=None, watch=None)
    app = SimpleNamespace(drive=drive, wardriving=True, cfg={}, hw=SimpleNamespace(stalled=[]), square=None,
                          recording_alerts=SimpleNamespace(notice=None), _battery_notice=None,
                          toast_text="", toast_until=0)
    screen = screens.Wardrive(app)
    app.screen = screen
    return app, screen


def test_cardputer_wardrive_retains_radio_details_and_marks_remembered_names(drawn):
    app, screen = fake_drive()
    screen.render(gfx.Canvas(), app)
    assert "Hidden 33:44:55" in drawn
    assert any(text.startswith("Previously:") for text in drawn)
    assert "Current SSID" in drawn
    assert "ch36" in drawn and "ch5" in drawn and "ch6" in drawn
    assert "WPA2" in drawn and "WPA3" in drawn
    assert "-67" in drawn and "-63" in drawn
    assert "Old" not in drawn


@pytest.mark.parametrize("size", (128, 240))
def test_hat_wardrive_keeps_totals_and_hidden_identity_in_pan_details(size, monkeypatch):
    app, screen = fake_drive()
    ui = app.square = SquareUI(size)
    ui.sync(screen)
    canvas = ui.canvas()
    seen, original = [], gfx.Canvas.put

    def record(c, xy, text, face, fill=gfx.TEXT, anchor="la", **options):
        seen.append((str(text), *c.ink(xy, text, face, anchor, **options)))
        return original(c, xy, text, face, fill, anchor, **options)

    monkeypatch.setattr(gfx.Canvas, "put", record)
    ui.wardrive(canvas, app, screen)
    assert all(0 <= left <= right <= size for _, left, right in seen), seen
    words = [text for text, *_ in seen]
    assert "Wi-Fi" in words and "Bluetooth" in words and "Total found" in words
    assert "Rows" not in words and "Hidden 33:44:55" not in words
    main = canvas.image.tobytes()
    seen.clear()
    ui.mode = "pan"
    ui.y = 60
    ui.viewport(canvas, app, screen)
    assert canvas.image.tobytes() != main
    assert all(0 <= left <= right <= gfx.W for _, left, right in seen), seen
    words = [text for text, *_ in seen]
    assert "Hidden 33:44:55" in words and "Current SSID" in words
    assert any(text.startswith("Previously:") for text in words)
    assert {"ch36", "ch5", "ch6", "WPA2", "WPA3", "-67", "-63"} <= set(words)
    assert "Old" not in words


@pytest.mark.parametrize("size", (128, 240))
@pytest.mark.parametrize("code", language.CODES)
def test_hat_detail_rows_wrap_and_remain_scrollable_without_mutating_names(size, code, monkeypatch):
    language.set_language(code)
    device = wifi()
    device["previous_name"] = "Example remembered SSID"
    before = copy.deepcopy(device)
    app = SimpleNamespace(recon=SimpleNamespace(device=lambda *key: device, clock=lambda: 100))
    screen = recon_screens.ReconDetail("wifi", device["address"])
    ui, seen = SquareUI(size), []
    canvas = ui.canvas()
    original = gfx.Canvas.put

    def record(c, xy, text, face, fill=gfx.TEXT, anchor="la", **options):
        assert ui.top <= xy[1] <= ui.bottom - face.size
        seen.append((str(text), *c.ink(xy, text, face, anchor, **options)))
        return original(c, xy, text, face, fill, anchor, **options)

    monkeypatch.setattr(gfx.Canvas, "put", record)
    for top in range(0, 80, 3):
        screen.top = top
        ui.details(canvas, app, screen)
    assert all(0 <= left <= right <= size for _, left, right in seen), (code, seen)
    joined = " ".join(text for text, *_ in seen)
    assert "BSSID" in joined and "WPA2" in joined and "5180" in joined
    assert device == before
