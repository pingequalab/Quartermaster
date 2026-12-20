"""Advanced radio UI translates presentation without changing received data."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.system import language
from quartermaster.system.language import message
from quartermaster.ui.status_text import MAX_TEXT, status_message


@pytest.fixture(autouse=True)
def english_again():
    language.set_language("en")
    yield
    language.set_language("en")


def test_known_status_templates_keep_identifiers_and_english_identity(tmp_path):
    templates = (message("Ready"), message("Receiver %s: %+d ppm after %d readings"))
    raw = "Receiver Settings %s: -4 ppm after 6 readings"
    shown = status_message(raw, templates)
    path = tmp_path / "de.json"
    path.write_text(json.dumps({"schema": 1, "language": "de", "messages": {
        "Ready": "Bereit", "Receiver %s: %+d ppm after %d readings": "Empfänger %s: %+d ppm nach %d Messungen"
    }}), encoding="utf-8")
    language.set_language("de", tmp_path)
    assert str(shown) == "Empfänger Settings %s: -4 ppm nach 6 Messungen"
    assert shown == raw and json.loads(json.dumps(shown)) == raw
    assert str(status_message("Ready", templates)) == "Bereit"
    language.set_language("en")
    assert str(shown) == raw


def test_status_allowlist_does_not_translate_unknown_or_malformed_data():
    templates = (message("Receiver %s: %d readings"), message("Value %.1f dB"))
    for raw in ("Settings", "Receiver raw: 3.5 readings", "Value nan dB", "Value 1.00 dB", "x" * (MAX_TEXT + 1)):
        assert status_message(raw, templates) is raw
    assert status_message("Ready", ("Ready",)) == "Ready"
    assert type(status_message("Ready", ("Ready",))) is str
    already = message("Ready")
    assert status_message(already, templates) is already


def test_selected_band_guidance_translates_but_driver_errors_stay_exact(tmp_path):
    from quartermaster.ui.screens.radio_assignments import scan_error_words
    source = "Selected bands need the updated radio helper"
    (tmp_path / "de.json").write_text(json.dumps({"schema": 1, "language": "de", "messages": {
        source: "Für die gewählten Bänder muss der Funkdienst aktualisiert werden"}}), encoding="utf-8")
    language.set_language("de", tmp_path)
    assert str(scan_error_words(source)) == "Für die gewählten Bänder muss der Funkdienst aktualisiert werden"
    raw = "wlan1 command failed: Device or resource busy (-16)"
    assert scan_error_words(raw) is raw


def test_status_matching_is_bounded_and_uses_literal_separators():
    template = message("%s : %s : %s : %s : %d")
    raw = " : " * 1000 + "not a number"
    assert status_message(raw, (template,)) is raw
    assert status_message("1", (message("%999999999999d"),)) == "1"
    assert status_message("xy", (message("%s%s"),)) == "xy"
    text = "node : named : 2 readings"
    shown = status_message(text, (message("%s : %d readings"),))
    assert isinstance(shown, language.Message) and shown.values == ("node : named", 2)


def test_radio_routes_and_received_message_text_stay_raw(tmp_path):
    from quartermaster.ui import lora_screens, radio_screens, stick_screens
    data = {"schema": 1, "language": "de", "messages": {
        "From": "Von", "Message": "Nachricht", "Packet": "Paket", "Ready": "Bereit", "direct": "direkt"
    }}
    (tmp_path / "de.json").write_text(json.dumps(data), encoding="utf-8")
    language.set_language("de", tmp_path)
    said = SimpleNamespace(mine=False, sender="Message", network="meshtastic", to="", at=100,
                           rssi=-80, hops=0, text="Packet")
    app = SimpleNamespace(lora_feed=SimpleNamespace(clock=lambda: 110))
    rows = lora_screens.MessageDetail(said).rows(app)
    assert str(rows[0][0]) == "Von"
    assert rows[0][1] == "Message" and type(rows[0][1]) is str
    assert rows[-1][1] == "Packet" and type(rows[-1][1]) is str
    assert stick_screens.tuner_words(SimpleNamespace(tuner="Ready", gains=())) == "Ready"
    assert all(type(key) is str and type(icon) is str for key, _label, icon, _detail in radio_screens.ENTRIES)
    assert lora_screens.VIEWS == ("nodes", "chat", "packets")


def test_recognized_status_cache_stays_lazy_across_language_switch(tmp_path):
    templates = (message("Ready"),)
    initial = status_message("Ready", templates)
    (tmp_path / "de.json").write_text(json.dumps({"schema": 1, "language": "de",
                                                 "messages": {"Ready": "Bereit"}}), encoding="utf-8")
    language.set_language("de", tmp_path)
    assert status_message("Ready", templates) is initial
    assert str(initial) == "Bereit" and json.loads(json.dumps(initial)) == "Ready"


@pytest.mark.parametrize("code", language.CODES)
def test_detail_labels_keep_raw_values_in_their_column_in_every_language(code):
    from quartermaster.ui import gfx, screens, textlayout
    if not textlayout.language_available(code):
        pytest.skip("This environment cannot shape the selected language")
    language.set_language(code)
    value = "Settings 12.3 -1216 ft/min"
    expected = gfx.Canvas()
    expected.text((84, screens.TOP), value, gfx.font("mono", 9), gfx.TEXT)
    value_column = (84, screens.TOP, gfx.W - 8, screens.TOP + 13)
    screen = screens.Details("Aircraft")
    for source in ("Altitude baro", "Altitude GNSS", "Ground speed", "Vertical rate", "Airspeed",
                   "First heard", "Last heard", "From you", "Category", "Position"):
        screen.rows = lambda app: [(message(source), value)]
        actual = gfx.Canvas()
        screen.render(actual, None)
        assert actual.image.crop(value_column).tobytes() == expected.image.crop(value_column).tobytes(), (code, source)


def test_fitting_english_detail_labels_preserves_existing_pixels():
    from quartermaster.ui import gfx, screens
    screen = screens.Details("Aircraft")
    for source in ("Altitude baro", "Altitude GNSS", "Ground speed", "Vertical rate", "Airspeed",
                   "First heard", "Last heard", "From you", "Category", "Position"):
        label, value = message(source), "12,000 ft"
        expected = gfx.Canvas()
        assert expected.text_width(label, gfx.font("ui", 9)) <= 72
        expected.text((8, screens.TOP), label, gfx.font("ui", 9), gfx.MUTED)
        expected.text((84, screens.TOP), value, gfx.font("mono", 9), gfx.TEXT)
        screen.rows = lambda app: [(label, value)]
        actual = gfx.Canvas()
        screen.render(actual, None)
        assert actual.image.tobytes() == expected.image.tobytes(), source
