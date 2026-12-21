import pytest

from quartermaster.alerts import drive_watch, recon
from quartermaster.online import accounts, uploads
from quartermaster.system import language, powerguard
from quartermaster.ui import gfx, recon_screens, screens
from quartermaster.ui.keys import Key
from tests.fakes import Display, NO_FIX
from tests.test_core import NOW
from tests.test_ui import make_app, press, screen_text, settle, typed
from tests.test_uploads import KEYS, make_log
from tools import render_screens


@pytest.fixture(params=[128, 240])
def app(request, monkeypatch, tmp_path):
    monkeypatch.setattr(Display, "profile", {128: "st7735-128", 240: "st7789-240"}[request.param], raising=False)
    monkeypatch.setattr(Display, "width", request.param, raising=False)
    monkeypatch.setattr(Display, "height", request.param, raising=False)
    return make_app(tmp_path)


def on_hat(app, monkeypatch):
    """Each text the HAT draws now, as (text, left edge, right edge, color). The wider panel that a HAT crops
    is left out."""
    found, put = [], gfx.Canvas.put

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la", *, direction=None):
        if canvas.image.size == (app.display.width, app.display.width):
            found.append((text,) + canvas.ink(xy, text, f, anchor, direction=direction) + (fill,))
        return put(canvas, xy, text, f, fill, anchor, direction=direction)
    with monkeypatch.context() as patch:
        patch.setattr(gfx.Canvas, "put", record)
        app.compose()
    overflow = [entry for entry in found if entry[1] < 0 or entry[2] > app.display.width]
    assert not overflow, overflow
    return found


def words(found):
    return " ".join(text for text, *_ in found)


def test_r36max_menu_uses_gamepad_labels_and_quits_to_launcher(monkeypatch, tmp_path):
    monkeypatch.setattr(Display, "profile", "r36max", raising=False)
    monkeypatch.setattr(Display, "width", 240, raising=False)
    monkeypatch.setattr(Display, "height", 240, raising=False)
    app = make_app(tmp_path, updates=None)

    assert app.compose().size == (240, 240)
    assert "A select · B quit · X actions" in words(on_hat(app, monkeypatch))
    app.push(screens.About())
    assert "dag nazty" in {text for text, *_ in on_hat(app, monkeypatch)}
    app.open("Settings")
    assert "check_updates" not in {key for key, *_ in app.screen.items}
    press(app, "ESC", "ESC")
    assert app.screen.title == "Quit Quartermaster?"
    press(app, "RIGHT", "ENTER")
    assert not app.running


@pytest.fixture
def handheld(monkeypatch, tmp_path):
    monkeypatch.setattr(Display, "profile", "r36max", raising=False)
    monkeypatch.setattr(Display, "width", 240, raising=False)
    monkeypatch.setattr(Display, "height", 240, raising=False)
    return make_app(tmp_path, updates=None)


def test_r36max_settings_list_uses_handheld_help_and_controls(handheld, monkeypatch):
    handheld.open("Settings")
    screen = handheld.screen
    screen.index = next(index for index, (key, *_rest) in enumerate(screen.items) if key == "auto_upload")
    text = words(on_hat(handheld, monkeypatch))
    assert "Automatic sends finished logs whenever the R36MAX is online." in text
    assert "↕ move · A change" in text


def test_r36max_recon_fits_and_uses_gamepad_actions(handheld, monkeypatch):
    app = handheld
    app.open("Recon")
    text = words(on_hat(app, monkeypatch))
    assert "A  Start Recon" in text and "B back · X watch list" in text
    assert "Flagged devices" in text and "quartermaster/recon" in text

    press(app, "TAB")
    assert isinstance(app.screen, recon_screens.Categories)
    text = words(on_hat(app, monkeypatch))
    assert "On" in text and "A toggle · B back · X actions" in text
    before = app.cfg["recon_categories"]
    press(app, "ENTER")
    assert len(app.cfg["recon_categories"]) == len(before) - 1
    assert "Off" in words(on_hat(app, monkeypatch))
    press(app, "TAB", "ENTER", "ESC", "ENTER")
    assert app.recon_running
    assert "Nothing flagged nearby" in words(on_hat(app, monkeypatch))

    render_screens.flagged(app)
    drawn = {text for text, *_ in on_hat(app, monkeypatch)}
    assert {"Flagged", "Strong", "Wi-Fi", "Bluetooth", "34", "19", "-52 dBm", "2s"} <= drawn
    assert "Flagged only · Threat" in drawn and "A details · B back · X actions" in drawn
    press(app, "TAB")
    assert app.square.actions == [("Stop Recon", "SPACE"), ("Show all devices", "A"), ("Sort by signal", "S")]
    press(app, "DOWN", "ENTER")
    assert "All devices · Threat" in words(on_hat(app, monkeypatch))
    press(app, "TAB", "DOWN", "DOWN", "ENTER")
    assert "All devices · Signal" in words(on_hat(app, monkeypatch))
    press(app, "ENTER")
    assert isinstance(app.screen, recon_screens.ReconDetail)
    assert "↕ scroll · A find · B back" in words(on_hat(app, monkeypatch))
    press(app, "ENTER")
    assert isinstance(app.screen, recon_screens.Finder)
    assert "Last 30 s" in words(on_hat(app, monkeypatch))
    press(app, "TAB")
    assert app.square.actions == [("Reset peak", "R")]
    press(app, "ESC", "ESC", "ESC", "TAB", "ENTER")
    assert not app.recon_running


def test_r36max_recon_explains_stale_and_missing_devices(handheld, monkeypatch):
    app = handheld
    finder = heard_closer(app, monkeypatch)
    device = app.recon.device(*finder.key)
    device["last_seen"] -= 20
    monkeypatch.setattr(app.recon, "device", lambda *_: device)
    app.push(finder)
    text = words(on_hat(app, monkeypatch))
    assert "Signal stale" in text and "WARMER" not in text

    detail = recon_screens.ReconDetail(*finder.key)
    app.push(detail)
    monkeypatch.setattr(app.recon, "device", lambda *_: None)
    text = words(on_hat(app, monkeypatch))
    assert "no longer in the live list." in text and "A find" not in text
    press(app, "ENTER")
    assert app.screen is detail
    app.stop_recon()


def test_hat_menu_and_native_frames(app):
    for index, (_, label, _) in enumerate(screens.Home.TILES):
        assert app.screen.index == index
        img = app.compose()
        assert img.size == (app.display.width, app.display.height)
        if label == "Settings":
            press(app, "ENTER")
            assert isinstance(app.screen, screens.Settings)
            press(app, "DOWN", "ENTER")
            assert isinstance(app.screen, screens.Picker)
            press(app, "ESC", "ESC")
        press(app, "DOWN")
    assert app.screen.index == len(screens.Home.TILES) - 1
    press(app, "LEFT", "LEFT")
    assert app.screen.index == 0
    app.busy("Starting wardrive…")
    assert app.display.last.size == img.size


def test_hat_home_is_a_bounded_list_with_page_navigation(app, monkeypatch):
    labels = [label for _, label, _ in app.screen.TILES]
    for idx in range(len(labels)):
        app.screen.index = idx
        shown = {text for text, *_ in on_hat(app, monkeypatch)}
        visible = [index for index, label in enumerate(labels) if label in shown]
        assert idx in visible
        assert len(visible) == (6 if app.display.width == 240 else 4), (
            shown, language.current(), app.toast_text, app.square.home_visible)
        assert visible == list(range(visible[0], visible[-1] + 1))
        if idx == len(labels) - 1:
            assert visible[-1] == idx and len(visible) > 1
        page = app.square.home_visible
        press(app, "RIGHT")
        assert app.screen.index == min(len(labels) - 1, idx + page)
        app.screen.index = idx
        press(app, "LEFT")
        assert app.screen.index == max(0, idx - page)
        app.screen.index = idx
        press(app, "UP")
        assert app.screen.index == max(0, idx - 1)
        app.screen.index = idx
        press(app, "DOWN")
        assert app.screen.index == min(len(labels) - 1, idx + 1)


def test_hat_list_retains_every_action_and_keyboard_shortcut(app, monkeypatch):
    opened = []
    monkeypatch.setattr(app, "open", opened.append)
    for index, (key, label, _) in enumerate(screens.Home.TILES):
        app.screen.index = index
        press(app, "ENTER")
        assert opened[-1] == label
        app.screen.index = 0
        press(app, key)
        assert app.screen.index == index and opened[-1] == label
    assert len(opened) == 2 * len(screens.Home.TILES)


def test_hat_list_only_reads_the_focused_subtitle(app, monkeypatch):
    queried = []
    monkeypatch.setattr(app.screen, "subtitle", lambda label, _: (queried.append(label) or "Ready", gfx.GREEN))
    for index, (_, label, _) in enumerate(app.screen.TILES):
        app.screen.index = index
        app.compose()
        assert queried[-1] == label
    assert len(queried) == len(app.screen.TILES)


def test_hat_keyboard_never_changes_columns_on_vertical_wrap(app):
    app.push(screens.TextInput("Device name", lambda _: None))
    press(app, "TAB")
    for i in range(len(app.square.characters())):
        app.square.cell = i
        press(app, "UP")
        assert app.square.cell % 8 == i % 8
        press(app, "DOWN")
        assert app.square.cell == i
        press(app, "LEFT")
        assert app.square.cell // 8 == i // 8
        press(app, "RIGHT")
        assert app.square.cell == i


def test_hat_home_from_modal_and_actions_never_confirms_or_stops_a_drive(app):
    press(app, "ENTER", "ENTER")
    assert isinstance(app.screen, screens.Confirm) and app.wardriving
    press(app, "HAT_HOME")
    assert isinstance(app.screen, screens.Home) and app.wardriving
    press(app, "RIGHT", "DOWN", "ENTER", "TAB")
    assert app.square.mode == "actions"
    press(app, "HAT_HOME")
    assert isinstance(app.screen, screens.Home) and app.wardriving and app.square.mode == ""
    saved = []
    app.push(screens.TextInput("Test", saved.append))
    press(app, "TAB", "HAT_HOME")
    assert isinstance(app.screen, screens.Home) and not saved and app.wardriving
    app.stop_wardrive()


def test_hat_controls_test_cannot_start_an_action(app, monkeypatch):
    for back in ("ESC", "TAB"):
        press(app, "TAB", "RIGHT", "ENTER")
        assert app.square.mode == "controls" and not app.square.checked
        for name in ("UP", "DOWN", "LEFT", "RIGHT", "ENTER"):
            press(app, name)
            assert app.square.last_key == name
            assert "Check controls" in words(on_hat(app, monkeypatch))
        assert len(app.square.checked) == 5
        press(app, back)
        assert app.square.mode == "" and isinstance(app.screen, screens.Home)
        assert app.screen.index == 0 and not app.wardriving


def test_hat_sideways_moves_in_hardware_and_choices_do_not_confirm(app):
    app.open("Hardware")
    press(app, "RIGHT")
    assert app.screen.top == 1
    press(app, "LEFT")
    assert app.screen.top == 0
    selected = []
    options = [(i, str(i), "") for i in range(10)]
    picker = screens.Picker("Pick", options, 0, selected.append)
    app.push(picker)
    press(app, "RIGHT")
    assert picker.index == picker.VISIBLE
    press(app, "LEFT")
    assert picker.index == 0 and not selected


@pytest.mark.parametrize("place", ["top", "bottom"])
def test_hat_menu_notice_never_hides_the_selected_tile(app, monkeypatch, place):
    monkeypatch.setattr(app.square, "notice_text", lambda *_: ("First\nSecond\nThird", gfx.AMBER, place == "top"))
    height = (app.square.small.size + 3) * 3 + 4
    for index in range(len(screens.Home.TILES)):
        app.screen.index = index
        frame = app.compose()
        y0, y1 = (height, app.square.bottom) if place == "top" else (app.square.top, app.square.bottom - height)
        tile = frame.crop((0, y0, frame.width, y1))
        assert dict((rgb, count) for count, rgb in tile.getcolors(100000)).get(gfx.GOLD, 0) > 400
        assert screens.Home.TILES[index][1] in words(on_hat(app, monkeypatch))


def test_hat_wardrive_actions_and_confirm(app):
    press(app, "ENTER")
    assert app.wardriving
    press(app, "LEFT")
    assert app.screen.filter == "ble"
    press(app, "RIGHT")
    assert app.screen.filter == "all"
    press(app, "TAB", "ENTER")
    assert app.screen.filter == "wifi"
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Confirm)
    assert app.screen.choice == 1 and app.screen.labels == ("Cancel", "Stop + save", "Stop, don't save")
    press(app, "DOWN")
    assert app.screen.choice == 1
    press(app, "RIGHT")
    assert app.screen.choice == 2
    press(app, "RIGHT")
    assert app.screen.choice == 0
    press(app, "RIGHT", "ENTER")
    assert isinstance(app.screen, screens.Summary)
    assert not app.wardriving


@pytest.mark.parametrize("place", ["top", "bottom"])
def test_hat_multiline_notice_leaves_counters_visible(app, monkeypatch, place):
    press(app, "ENTER")
    app.cfg["alert_place"] = place
    app.square.sync(app.screen)
    monkeypatch.setattr(app.square, "notice_text", lambda *_: ("First\nSecond\nThird", gfx.GOLD, place == "top"))
    calls = {}
    put = gfx.Canvas.put

    def record(canvas, xy, text, face, fill=gfx.TEXT, anchor="la"):
        calls[text] = face.getbbox(text, anchor=anchor)[1::2]
        calls[text] = tuple(y + xy[1] for y in calls[text])
        return put(canvas, xy, text, face, fill, anchor)

    monkeypatch.setattr(gfx.Canvas, "put", record)
    app.compose()
    names = ["Wi-Fi", "Bluetooth", "Total found"]
    notes = ["First", "Second", "Third"]
    order = notes + names if place == "top" else names + notes
    assert all(calls[a][1] <= calls[b][0] for a, b in zip(order, order[1:]))
    assert calls[order[-1]][1] <= app.square.bottom
    app.stop_wardrive()


@pytest.mark.parametrize("wifi,ble", [(0, 0), (23, 11), (1_234_567, 7_654_321)])
def test_hat_totals_use_unique_counters_not_rows_or_receivers_and_never_query_ticker(app, monkeypatch, wifi, ble):
    press(app, "ENTER")
    status = app.drive.status()
    status.update(wifi=wifi, ble=ble, rows=987_654_321, aircraft=5, mesh=7, active_nodes=0)
    monkeypatch.setattr(app.drive, "status", lambda: status)
    monkeypatch.setattr(app.drive.tracker, "recent", lambda *_: pytest.fail("DIY totals must not read the ticker"))
    try:
        for filtered in ("all", "wifi", "ble"):
            app.screen.filter = filtered
            found = {text for text, *_ in on_hat(app, monkeypatch)}
            assert {"Wi-Fi", "Bluetooth", "Total found"} <= found
            assert {format(wifi, ","), format(ble, ","), format(wifi + ble, ",")} <= found
            assert "Rows" not in found and "987,654,321" not in found
            assert not any("GHz" in text for text in found)
            assert "Aircraft 5" in words(on_hat(app, monkeypatch))
            assert "7 mesh" in words(on_hat(app, monkeypatch))
    finally:
        app.stop_wardrive()


@pytest.mark.parametrize("place", ["top", "bottom"])
@pytest.mark.parametrize("code", language.CODES)
def test_hat_large_totals_fit_with_three_line_alert_in_every_language(app, monkeypatch, place, code):
    press(app, "ENTER")
    status = app.drive.status()
    status.update(wifi=123_456, ble=654_321, aircraft=5, mesh=7, active_nodes=0)
    monkeypatch.setattr(app.drive, "status", lambda: status)
    monkeypatch.setattr(app.square, "notice_text", lambda *_: ("First\nSecond\nThird", gfx.AMBER, place == "top"))
    language.set_language(code)
    try:
        found = {text for text, *_ in on_hat(app, monkeypatch)}
        assert {"123,456", "654,321", "777,777", "First", "Second", "Third"} <= found
    finally:
        language.set_language("en")
        app.stop_wardrive()


def test_hat_lora_only_keeps_mesh_packet_and_receiver_status(app, monkeypatch):
    press(app, "ENTER")
    status = app.drive.status()
    status.update(lora_only=True, mesh=12, lora={"state": "listening", "packets": 345, "detail": "MeshCore"})
    monkeypatch.setattr(app.drive, "status", lambda: status)
    app.screen.lora_only = True
    try:
        found = {text for text, *_ in on_hat(app, monkeypatch)}
        assert {"Mesh nodes", "Packets heard", "12", "345", "MeshCore"} <= found
        assert not {"Wi-Fi", "Bluetooth", "Total found"} & found
    finally:
        app.stop_wardrive()


def test_r36max_does_not_enter_new_diy_home_or_wardrive_layout(handheld, monkeypatch):
    monkeypatch.setattr(handheld.square, "hat_home", lambda *_: pytest.fail("R36 is not a Waveshare HAT"))
    monkeypatch.setattr(handheld.square, "hat_wardrive", lambda *_: pytest.fail("R36 retains its existing wardrive"))
    handheld.compose()
    press(handheld, "ENTER")
    try:
        found = {text for text, *_ in on_hat(handheld, monkeypatch)}
        assert "Rows" in found and "Total found" not in found
    finally:
        handheld.stop_wardrive()


def test_hat_throws_a_wardrive_away_with_the_stick_after_asking_once(app, drawn):
    press(app, "ENTER")
    assert app.wardriving
    press(app, "ENTER")
    text = screen_text(app, drawn).replace("\n", " ")
    assert "‹ Stop + save ›" in text and "The log is saved and sent to your upload sites." in text
    press(app, "RIGHT")
    text = screen_text(app, drawn).replace("\n", " ")
    assert "‹ Stop, don't save ›" in text and app.screen.choice == 2
    assert "The wardrive stops and is thrown away. You are asked once more first." in text
    assert "saved" not in text and "upload" not in text
    press(app, "RIGHT")
    text = screen_text(app, drawn).replace("\n", " ")
    assert "‹ Cancel ›" in text and "The log is saved and sent to your upload sites." in text
    press(app, "LEFT", "ENTER")
    assert app.screen.title == "Throw away this wardrive?" and app.screen.choice == 0 and app.wardriving
    text = screen_text(app, drawn).replace("\n", " ")
    assert "Throw away this wardrive?" in text and "412 networks will be lost." in text
    press(app, "ENTER")
    assert app.wardriving and isinstance(app.screen, screens.Wardrive)
    assert list(app.logs_dir.glob(".quartermaster_*.part"))
    press(app, "ENTER", "RIGHT", "ENTER", "RIGHT", "ENTER")
    assert not app.wardriving and isinstance(app.screen, screens.Home)
    assert app.toast_text == "Wardrive thrown away. Recording not kept."
    assert [path for path in app.root.rglob("*") if path.is_file()
            and path.name != "config.json" and not (path.parent == app.root and
                 (path.name == "wifi-names.json" or path.name.startswith(".wifi-names-")))] == []


def test_optional_battery_and_receivers_on_wardrive(app, drawn, monkeypatch):
    app.hw.battery = None
    assert "%" not in screen_text(app, drawn)
    app.hw.battery = {"percent": 17, "charging": False}
    assert "17%" in screen_text(app, drawn)
    press(app, "ENTER")
    status = app.drive.status()
    status.update(aircraft=23, active_nodes=1, adapters=status["adapters"] + [{"method": "node"}])
    monkeypatch.setattr(app.drive, "status", lambda: status)
    assert "Aircraft 23 · 1 node" in screen_text(app, drawn)
    press(app, "ENTER", "ENTER")


def test_pi_hardware_choices_and_gps_help(app, drawn):
    app.cfg.update(lora=True, drive_alert_types=["lorawan", "mine"])
    app.hw.gps_ports = []
    app.gps.fix = NO_FIX
    assert "USB GPS" in screens.gps_wait(app, {"gps": NO_FIX, "gps_weak": False})[1]
    app.open("Settings")
    entries = {key: (choices, note) for key, _, choices, note in app.screen.items}
    assert "lora" not in entries and "gps_power" not in entries
    assert "/dev/ttyS0" not in dict(entries["gps_source"][0])
    assert "Cap" not in str(entries["gps_source"])
    assert app.screen.value(app, "drive_alert_types").startswith("1 of ")
    for name in (recon_screens.Categories, recon_screens.AlertTypes):
        screen = name()
        app.push(screen)
        options = drive_watch.TYPES if name is recon_screens.AlertTypes else drive_watch.KINDS
        for i in range(len(options) - 1):
            screen.index = i
            assert "LoRaWAN networks" not in screen_text(app, drawn)
        app.pop()
    app.open("Hardware")
    app.hw.adapters = [dict(app.hw.adapters[0], external=False, bands=["2.4", "5"], band_label="dual-band")]
    cards = app.screen.cards(app)
    assert all(card["tag"] != "LORA" for card in cards)
    assert "gpsd" in next(card["detail"] for card in cards if card["tag"] == "GPS")
    assert "2.4 / 5 GHz" in screen_text(app, drawn)


def test_hat_ok_starts_recon_from_its_start_screen(app):
    app.open("Recon")
    assert isinstance(app.screen, recon_screens.Recon) and not app.recon_running
    press(app, "ENTER")
    assert app.recon_running
    press(app, "ENTER")
    assert app.recon_running
    app.stop_recon()


def test_hat_can_pan_the_entire_detail_view(app):
    press(app, "H", "TAB", "ENTER")
    assert app.square.mode == "pan"
    press(app, *["RIGHT"] * 8, *["DOWN"] * 8)
    assert app.square.x + app.display.width == 320
    assert app.square.y + app.square.bottom - app.square.top >= 155
    press(app, *["LEFT"] * 8, *["UP"] * 8, "ESC")
    assert app.square.x == 0 and not app.square.mode
    assert isinstance(app.screen, screens.Hardware)
    press(app, "ESC")
    assert isinstance(app.screen, screens.Home)


def test_hat_text_entry_without_an_external_keyboard(app):
    saved = []
    app.push(screens.TextInput("Device name", saved.append))
    press(app, "TAB", "RIGHT", "RIGHT", "RIGHT", "ENTER", "RIGHT", "ENTER")
    assert app.screen.value == "ab"
    press(app, "TAB", "ENTER")
    assert saved == ["ab"]


def test_hat_masks_keys_while_typing(app, drawn):
    app.open("Keys")
    press(app, "DOWN", "DOWN", "ENTER")
    assert isinstance(app.screen, screens.TextInput) and app.screen.secret
    typed(app, "secret-token")
    rendered = screen_text(app, drawn)
    assert "secret-token" not in rendered and "••••" in rendered
    assert app.screen.value == "secret-token"


def test_the_picture_of_both_hats_in_the_diy_guide_comes_from_the_screenshot_tool(tmp_path, drawn):
    from PIL import Image
    from tools import render_screens
    picture = render_screens.hats(tmp_path / "hats")
    with Image.open(render_screens.ROOT / "docs" / "screens" / "waveshare-preview.png") as shipped:
        assert picture.size == shipped.size == (1290, 550)
    assert drawn.count("‹ Stop + save ›") == 2 and "Stop the wardrive?" in drawn
    for line, size in enumerate((128, 240)):
        for column, name in enumerate(render_screens.HAT_TILES):
            assert "%s %d" % (name, size) in drawn
            shown = size * (256 // size)
            tile = picture.crop((column * 258, line * 275, column * 258 + shown, line * 275 + shown))
            assert len(tile.getcolors(100000)) > 8 and tile.getpixel((2, 2)) != render_screens.HAT_GROUND
            assert picture.getpixel((column * 258 + 257, line * 275 + 100)) == render_screens.HAT_GROUND


def test_k3_quiet_and_dismiss_work_after_the_banner_has_gone_and_never_reach_the_screen(app, monkeypatch):
    from quartermaster.ui import app as app_module
    monkeypatch.setattr(app_module, "BANNER_GRACE", 0.0)
    press(app, "ENTER", "ESC")
    assert app.wardriving and isinstance(app.screen, screens.Home)
    watch, clock = app.drive.watch, app.drive.watch.monotonic
    render_screens.flock(app)
    press(app, "TAB")
    labels = [label for label, _ in app.square.actions]
    assert labels[-2:] == ["Dismiss alert", "Quiet 10 min"]
    monkeypatch.setattr(watch, "monotonic", lambda: clock() + 30)
    app.compose()
    assert not app.banners()
    press(app, *["DOWN"] * labels.index("Quiet 10 min"), "ENTER")
    assert isinstance(app.screen, screens.Home) and watch.quiet_left() > 0
    assert app.toast_text == "Quiet for 10 min. Alerts are still listed."
    watch.quiet()
    render_screens.flock(app)
    press(app, "TAB")
    labels = [label for label, _ in app.square.actions]
    press(app, *["DOWN"] * labels.index("Dismiss alert"), "ENTER")
    assert isinstance(app.screen, screens.Home) and recon_screens.drive_alert(app) is None
    assert watch.quiet_left() == 0 and app.running
    press(app, "TAB")
    assert "Dismiss alert" not in [label for label, _ in app.square.actions]


def test_the_hat_wardrive_says_once_what_the_power_guard_did_and_that_no_speaker_was_found(app, drawn):
    press(app, "ENTER")
    app.drive.guard.notice = {"id": 1, "kind": "over", "text": powerguard.WORDS["over"]}
    assert powerguard.WORDS["over"] in screen_text(app, drawn).replace("\n", " ")
    app.toast_until = 0
    app.drive.watch.no_speaker = True
    assert "No speaker found: alerts show on screen only" in screen_text(app, drawn).replace("\n", " ")
    app.toast_until = 0
    text = screen_text(app, drawn).replace("\n", " ")
    assert "No speaker" not in text and "Too many adapters" not in text


def test_hat_keys_say_which_are_saved_and_what_the_last_test_said(app, monkeypatch):
    app.open("Keys")
    assert "Scan a QR code, then paste all your keys in a web page." in words(on_hat(app, monkeypatch))
    press(app, "DOWN")
    assert ("Not set", gfx.MUTED) in [(text, fill) for text, _, _, fill in on_hat(app, monkeypatch)]
    assert "Hold K3 and choose Test to check it." in words(on_hat(app, monkeypatch))
    app.save_key("wigle_name", "AID0f1e2d3c4b5a6978")
    app.save_key("wigle_token", "5a4b3c2d1e0f")
    press(app, "TAB")
    labels = [label for label, _ in app.square.actions]
    press(app, *["DOWN"] * labels.index("Test"), "ENTER")
    settle(app)
    app.toast_until = 0
    found = [(text, fill) for text, _, _, fill in on_hat(app, monkeypatch)]
    assert (accounts.masked("AID0f1e2d3c4b5a6978"), gfx.GREEN) in found
    assert "Signed in to wigle" in " ".join(text for text, fill in found if fill == gfx.GREEN)


def test_hat_details_wrap_to_the_screen_in_the_colors_of_their_rows(tmp_path, app, monkeypatch, drawn):
    render_screens.old_logs(tmp_path / "logs app")
    app = make_app(tmp_path / "logs app", keys=KEYS)
    app.open("Logs")
    press(app, "DOWN", "ENTER")
    assert isinstance(app.screen, screens.LogDetail)
    found = []
    for _ in range(12):
        found += on_hat(app, monkeypatch)
        press(app, "DOWN")
    refused = " ".join(text for text, _, _, fill in found if fill == gfx.RED)
    assert "WDGWars refused the file (400): bad header" in refused
    assert "quartermaster_" in words(found) and "↕ scroll · Hold K3" in words(found)
    app.push(screens.Tips())
    assert "↕ scroll · K2 back" in words(on_hat(app, monkeypatch))
    app.start_wardrive()
    render_screens.flock(app)
    app.push(recon_screens.DriveAlertDetail(app.drive.watch.alert_list()[0]))
    found = on_hat(app, monkeypatch)
    assert ("Kind: Flock camera", gfx.RED) in [(text, fill) for text, _, _, fill in found]
    assert "↕ scroll · Hold K3" in words(found)
    app.stop_wardrive()


def heard_closer(app, monkeypatch, beacon=None):
    """A camera heard twelve times in 24 seconds, each time a little stronger."""
    app.start_recon()
    r, now = app.recon, app.recon.clock()
    for step in range(12):
        r.observe("wifi", {"bssid": "B4:1E:52:3A:10:07", "ssid": "Flock-3A1007", "rssi": -74 + step * 2, "channel": 6,
                           "frequency": 2437, "security": "WPA2", "band": "2.4"}, now=now - 24 + step * 2)
    if beacon:
        device = r.device
        monkeypatch.setattr(r, "device", lambda *key: dict(device(*key), beacon=beacon))
    return recon_screens.Finder("wifi", "B4:1E:52:3A:10:07")


def test_the_hat_finder_shows_the_trend_the_peak_and_a_rough_distance(app, monkeypatch):
    app.push(heard_closer(app, monkeypatch, beacon={"measured_power": -59}))
    found = on_hat(app, monkeypatch)
    shown = {text: fill for text, _, _, fill in found}
    assert shown["WARMER"] == gfx.GREEN and shown["-52"] == gfx.GREEN and "peak -52 dBm" in shown
    assert any(text.startswith("≈ ") and text.endswith(" (rough)") for text in shown)
    assert "Flock-3A1007" in shown and "K2 back · Hold K3" in shown
    monkeypatch.setattr(app.recon, "device", lambda *key: None)
    assert "Device lost It has not been heard for a while." in words(on_hat(app, monkeypatch))


def test_the_cardputer_finder_still_draws_what_it_drew_before(tmp_path, monkeypatch):
    app = make_app(tmp_path / "cardputer")
    assert app.square is None
    app.push(heard_closer(app, monkeypatch, beacon={"measured_power": -59}))
    texts = {}
    put = gfx.Canvas.put

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        texts[text] = (xy, fill, anchor)
        return put(canvas, xy, text, f, fill, anchor)
    monkeypatch.setattr(gfx.Canvas, "put", record)
    app.compose()
    y = screens.TOP + 18
    assert texts["WARMER"] == ((gfx.W - 10, y + 4), gfx.GREEN, "ra")
    assert texts["peak -52 dBm"] == ((gfx.W - 10, y + 24), gfx.MUTED, "ra")
    rough = "≈ %s (rough)" % gfx.human_distance(recon.distance_from_rssi(-52, -59))
    assert texts[rough] == ((gfx.W - 10, y + 36), gfx.FAINT, "ra")


def test_the_hat_summary_shows_every_number_and_where_the_log_goes(app, monkeypatch):
    press(app, "ENTER", "ENTER", "ENTER")
    assert isinstance(app.screen, screens.Summary)
    app.screen.s.update(aircraft=23, files=3)
    found = []
    for _ in range(12):
        found += on_hat(app, monkeypatch)
        press(app, "DOWN")
    text = words(found)
    for label, value in app.screen.rows():
        assert label in text and value.replace("  ", " ") in text.replace("  ", " "), (label, value)
    assert app.screen.sentence(app)[0] in text and "OK menu · Hold K3" in text
    press(app, *["UP"] * 12)
    assert app.square.detail_line == 0


@pytest.mark.parametrize("make", [screens.IgnoreList, recon_screens.MyAlerts, recon_screens.SkipList])
def test_an_empty_list_on_a_hat_says_all_of_what_it_says_on_the_cardputer(app, monkeypatch, make):
    app.cfg.update(ignore=[], drive_watch=[], drive_alert_skip=[])
    app.push(make())
    plain = gfx.Canvas()
    app.screen.render(plain, app)
    title, detail = plain.empty
    assert "%s %s K2 back" % (title, detail) in words(on_hat(app, monkeypatch))


def test_every_pi_setting_says_all_of_its_help_on_a_hat(app, drawn):
    app.open("Settings")
    for index, (key, _, _, help_text) in enumerate(app.screen.items):
        if key is not None:
            app.screen.index = index
            assert help_text in screen_text(app, drawn).replace("\n", " "), key


def test_the_hat_logs_tell_an_aircraft_log_from_a_wardrive_and_say_when_an_upload_was_refused(tmp_path, app,
                                                                                              monkeypatch):
    app = make_app(tmp_path / "logs app", keys=KEYS)
    app.logs_dir.mkdir(parents=True, exist_ok=True)
    for name in ("quartermaster_20261118-110640.wigle.csv", "quartermaster_20261118-110640.aircraft.json.gz"):
        (app.logs_dir / name).write_bytes(b"x" * 4096)
    app.uploader.ledger.record("quartermaster_20261118-110640.wigle.csv", "wdgwars",
                               uploads.Outcome(uploads.REJECTED, "WDGWars refused the file: bad header"), NOW)
    app.open("Logs")
    found = [(text, fill) for text, _, _, fill in on_hat(app, monkeypatch)]
    assert ("refused", gfx.RED) in found and ("AIR", gfx.GOLD) not in found
    press(app, "DOWN")
    found = [(text, fill) for text, _, _, fill in on_hat(app, monkeypatch)]
    assert ("AIR", gfx.GOLD) in found and ("waiting", gfx.AMBER) in found and ("refused", gfx.RED) not in found


@pytest.mark.parametrize("suffix", ["summary.csv", "nofix.csv"])
def test_the_hat_local_only_list_never_uploads_but_mixed_all_offers_batch_scope(app, monkeypatch, suffix):
    app.logs_dir.mkdir(parents=True, exist_ok=True)
    local = app.logs_dir / ("quartermaster_20261118-110640." + suffix)
    local.write_text("MAC\n")
    requested = []
    monkeypatch.setattr(app, "upload_now", lambda name=None: requested.append(name))
    app.open("Logs")
    found = [(text, fill) for text, _, _, fill in on_hat(app, monkeypatch)]
    assert ("LOCAL", gfx.AMBER) in found
    assert "U" not in {key for key, _ in app.screen.hints(app)}
    assert app.compose().size == (app.display.width, app.display.height)
    press(app, "U")
    assert requested == []
    make_log(app.logs_dir, name="quartermaster_20261118-120640.wigle.csv")
    app.stale()
    app.screen.index = next(index for index, entry in enumerate(app.screen.files(app)) if entry.get("local"))
    assert ("U", "Upload all saved") in app.screen.hints(app)
    press(app, "TAB")
    labels = [label for label, _ in app.square.actions]
    assert "Upload all saved" in labels
    press(app, *["DOWN"] * labels.index("Upload all saved"), "ENTER")
    assert requested == [None]  # The All action is a batch, not this highlighted LOCAL file.
    assert local not in app.uploader.logs() and uploads.sites(local.name) == ()
    press(app, "ENTER")
    assert isinstance(app.screen, screens.LogDetail) and app.screen.entry["local"]
    assert "U" not in {key for key, _ in app.screen.hints(app)}
    press(app, "U")
    assert requested == [None]
    assert app.toast_text == "Local records without GPS are never uploaded"
    press(app, "ESC")
    monkeypatch.setattr(app, "is_active_log", lambda path: True)
    app.stale()
    found = [(text, fill) for text, _, _, fill in on_hat(app, monkeypatch)]
    assert ("REC", gfx.RED) in found and ("LOCAL", gfx.AMBER) not in found


def test_up_scrolls_a_long_question_back_at_once_however_far_down_was_pressed(app, drawn):
    app.confirm("Delete this log?", "The file is removed from this device. Sites that already have it keep their "
                "copy. " * 6, "Delete", lambda: None, danger=True)
    first = screen_text(app, drawn)
    press(app, *["DOWN"] * 30)
    bottom = screen_text(app, drawn)
    press(app, "UP")
    assert screen_text(app, drawn) not in (first, bottom)
    press(app, *["UP"] * 30)
    assert screen_text(app, drawn) == first


def test_holding_the_stick_moves_on_but_a_held_key_never_opens_the_k3_choice(app):
    app.keyboard.queue.extend([Key("DOWN"), Key("DOWN", repeat=True), Key("DOWN", repeat=True)])
    press(app)
    assert app.screen.index == 3 and isinstance(app.screen, screens.Home)
    press(app, "TAB")
    app.keyboard.queue.extend([Key("ENTER", repeat=True)])
    press(app)
    assert app.square.mode == "actions"


def test_the_lists_settings_open_are_lists_on_a_hat(app, monkeypatch):
    app.cfg.update(ignore=["Home Base", "AA:BB:CC:DD:EE:FF"], drive_watch=["veh*"], drive_alert_skip=["Neighbor"])
    large = app.display.width == 240
    for make, shown, kinds in ((screens.IgnoreList, ["Home Base", "AA:BB:CC:DD:EE:FF"], ["name", "address"]),
                               (recon_screens.MyAlerts, ["veh*"], ["pattern"]),
                               (recon_screens.SkipList, ["Neighbor"], ["name"])):
        app.push(make())
        found = [text for text, *_ in on_hat(app, monkeypatch)]
        # Every entry whole; the 1.44 inch HAT leaves out what kind it is, so an address fits.
        assert all(word in found for word in shown) and "Hold K3 · K2 back" in found, (make, found)
        assert all(word in found for word in kinds) == large
        app.pop()
    app.cfg.update(drive_alert_types=["flock"], drive_alert_mute=[])
    app.push(recon_screens.AlertTypes())
    text = words(on_hat(app, monkeypatch))
    assert "On Flock cameras Off Axon body cams" in text and "Tone: " in text
    assert "OK on/off · ↔ tone" in text
    press(app, "ENTER")
    assert "flock" not in app.cfg["drive_alert_types"]
    app.pop()
    app.push(recon_screens.Categories())
    text = words(on_hat(app, monkeypatch))
    assert "On Flock cameras" in text and "What Recon lists and alerts about." in text
