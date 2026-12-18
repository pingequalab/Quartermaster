"""LoRa in Radio: the mesh nodes and packets the cap hears, shown live. It only listens, and during a wardrive it
only looks at the wardrive's own listener."""

import pytest

from quartermaster.lora import mesh, session, sx1262
from quartermaster.ui import gfx, lora_screens, radio_screens
from tests.fakes import FIX, FakeCap, meshcore_advert, meshtastic_packet, nodeinfo
from tests.test_ui import heard_meshtastic, mesh_app, press, screen_text, typed, wait_for

ALICE = 0xA1B2C3D4


def lines(app, drawn):
    return screen_text(app, drawn).split("\n")


def open_lora(app):
    press(app, "A", "DOWN", "ENTER", "DOWN", "ENTER")
    assert isinstance(app.screen, lora_screens.LoraScreen)
    return app.screen


def test_radio_lists_lora_and_it_listens_by_itself_while_its_screen_is_open(tmp_path, drawn):
    pytest.importorskip("cryptography")
    app = mesh_app(tmp_path)
    radio = app.cap.the_radio
    press(app, "A")
    text = lines(app, drawn)
    assert "LoRa" in text and "Ready" in text and radio.opened == [], "nothing listens until the screen opens"
    press(app, "DOWN")
    assert radio_screens.HELP["lora"] in lines(app, drawn)
    press(app, "ENTER")
    assert isinstance(app.screen, lora_screens.LoraMenu) and app.lora is None
    press(app, "DOWN", "ENTER")
    screen = app.screen
    assert isinstance(screen, lora_screens.LoraScreen) and isinstance(app.lora, session.Session)
    wait_for(lambda: app.lora.state == mesh.LISTENING)
    assert radio.opened == [sx1262.plan("US")[0]] and radio_screens.value(app, "lora") == ("Listening", gfx.GREEN)
    text = lines(app, drawn)
    assert "Listening" in text
    assert screen.hints(app) == [("Tab", "Chat"), ("U", "Uploads"), ("L", "Listen"), ("W", "Drive"), ("Esc", "Back")]
    radio.hear(meshtastic_packet(ALICE, 4, nodeinfo(ALICE, "Alice Base", "ALB", role=2), hop_start=3, hop_limit=1))
    wait_for(lambda: len(app.lora.mesh) == 1)
    text = lines(app, drawn)
    assert "Alice Base" in text and "2 hops" in text and "-98 dBm" in text and "MT" in text
    assert "1 node · 1 packet" in text and screen.hints(app)[0] == ("OK", "Details")
    press(app, "TAB")
    assert "No messages yet" in lines(app, drawn)
    assert screen.hints(app) == [("Tab", "Packets"), ("U", "Uploads"), ("L", "Listen"), ("S", "Send"), ("Esc", "Back")]
    press(app, "TAB")
    text = lines(app, drawn)
    assert "Node info" in text and "Alice Base" in text and "1 packet · newest first" in text
    assert screen.hints(app) == [("Tab", "Nodes"), ("U", "Uploads"), ("L", "Listen"), ("Esc", "Back")]
    press(app, "TAB")
    assert screen.hints(app) == [("OK", "Details"), ("Tab", "Chat"), ("U", "Uploads"), ("L", "Listen"), ("W", "Drive"), ("Esc", "Back")]
    assert "Back" in lines(app, drawn), "every hint still fits in the footer"
    press(app, "TAB", "TAB")
    press(app, "TAB", "ENTER")
    assert isinstance(app.screen, lora_screens.NodeDetail)
    text = lines(app, drawn)
    for words in ("Meshtastic", "Alice Base", "ALB", "!a1b2c3d4", "Router", "Through 2 nodes"):
        assert words in text, words
    press(app, "ESC")
    assert app.lora is not None, "the details keep the list's listening"
    press(app, "ESC")
    assert isinstance(app.screen, radio_screens.RadioMenu) and app.lora is None and radio.closed == 1
    assert app.lora_feed.rows() == [] and radio_screens.value(app, "lora") == ("Ready", gfx.GOLD)
    assert not list(tmp_path.rglob("*mesh*")), "the screen's own listening writes nothing"


def test_meshcore_adverts_and_other_packets_show_with_their_kind(tmp_path, drawn):
    pytest.importorskip("cryptography")
    app = mesh_app(tmp_path)
    app.lora_open()
    live, radio = app.lora, app.cap.the_radio
    wait_for(lambda: live.state == mesh.LISTENING)
    live.index = 1                                              # MeshCore's turn
    advert, key = meshcore_advert(name="Hilltop", hops=0)
    radio.hear(advert)
    radio.hear(bytes([0x15, 0x00, 0x11, 0xAA, 0xBB]) + bytes(16))   # a channel message: no node is named
    wait_for(lambda: app.lora_feed.total == 2)
    newest, older = app.lora_feed.rows()
    assert (newest.kind, newest.node, newest.network) == ("Channel message", "", "meshcore")
    assert (older.kind, older.name, older.node, older.hops) == ("Advert", "Hilltop", key[:16], 0)
    app.lora_close()
    assert live.taps == () and app.lora is None


def public_text(words, sender="Ridge", hops=0):
    """A text on MeshCore's Public channel, as a node sends it."""
    import hashlib
    import hmac
    import struct
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from quartermaster.lora import meshpackets
    key = meshpackets.MESHCORE_PUBLIC
    plain = struct.pack("<I", 1795000000) + b"\x00" + ("%s: %s" % (sender, words)).encode()
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    cipher = encryptor.update(plain + bytes(-len(plain) % 16)) + encryptor.finalize()
    return bytes([0x15, hops]) + bytes(range(hops)) + bytes([meshpackets.MESHCORE_PUBLIC_HASH]) + \
        hmac.new(key, cipher, hashlib.sha256).digest()[:2] + cipher


def test_public_chat_is_read_while_the_screen_is_open_and_never_otherwise(tmp_path, drawn):
    pytest.importorskip("cryptography")
    from quartermaster.lora import meshpackets
    hello = meshtastic_packet(ALICE, 1, "Anyone on the hill tonight?".encode())
    ridge = public_text("Copy, 5 by 5 from the ridge")
    assert "text" not in meshpackets.decode(hello, "meshtastic"), "a wardrive never reads messages"
    assert meshpackets.decode(ridge, "meshcore") is None
    tampered = ridge[:-1] + bytes([ridge[-1] ^ 1])
    assert meshpackets.decode(tampered, "meshcore", texts=True) is None, "a wrong check sum is not a message"
    private = meshtastic_packet(ALICE, 1, b"secret", channel_hash=0x55)
    assert "text" not in meshpackets.decode(private, "meshtastic", texts=True), "private channels stay private"
    app = mesh_app(tmp_path)
    screen = open_lora(app)
    live, radio = app.lora, app.cap.the_radio
    wait_for(lambda: live.state == mesh.LISTENING)
    radio.hear(meshtastic_packet(ALICE, 4, nodeinfo(ALICE, "Alice Base", "ALB")))
    radio.hear(hello)
    radio.hear(hello, rssi=-110.0)                              # the same message, passed on by another node
    wait_for(lambda: app.lora_feed.total == 3)
    live.index = 1                                              # MeshCore's turn
    radio.hear(ridge)
    wait_for(lambda: app.lora_feed.total == 4)
    assert app.lora_feed.messages == 2 and len(live.mesh) == 1, "a message makes no node and counts once"
    press(app, "TAB")
    text = lines(app, drawn)
    assert "2 public messages · newest first" in text and screen.hints(app)[0] == ("OK", "Read")
    for words in ("Alice Base", "Anyone on the hill tonight?", "Ridge", "Copy, 5 by 5 from the ridge"):
        assert words in text, words
    press(app, "ENTER")
    assert isinstance(app.screen, lora_screens.MessageDetail)
    text = lines(app, drawn)
    assert "Ridge" in text and "MeshCore, public" in text and "Copy, 5 by 5 from the ridge" in text
    press(app, "ESC", "TAB")
    assert lines(app, drawn).count("Message") == 3, "the packets list shows every packet, repeats too"
    press(app, "ESC")
    assert app.lora_feed.said() == [] and app.lora_feed.messages == 0, "nothing of the chat is kept"
    assert not list(tmp_path.rglob("*mesh*"))


def test_during_a_wardrive_the_screen_only_looks_at_the_wardrives_listener(tmp_path, drawn):
    app = mesh_app(tmp_path)
    radio = app.cap.the_radio
    press(app, "W")
    wait_for(lambda: app.drive.mesh is not None and app.drive.mesh.state == mesh.LISTENING)
    plan = list(app.drive.mesh.plan)
    press(app, "ESC")
    screen = open_lora(app)
    assert app.lora is None and len(radio.opened) == 1 and radio.closed == 0, "the wardrive keeps the radio"
    assert app.drive.mesh.taps == (app.lora_feed,)
    heard_meshtastic(app, 0x11111111, 0x22222222)
    text = lines(app, drawn)
    assert "2 nodes · 2 packets" in text and "!22222222" in text and "!11111111" in text
    assert radio_screens.value(app, "lora") == ("2 heard", gfx.GREEN)
    press(app, "TAB", "TAB")
    assert lines(app, drawn).count("Packet") == 2 and screen.view == "packets"
    press(app, "ESC", "ESC")
    assert app.drive.mesh.taps == () and app.drive.mesh.state == mesh.LISTENING
    assert len(radio.opened) == 1 and radio.closed == 0 and radio.tuned == [] and app.drive.mesh.plan == plan
    assert app.drive.status()["mesh"] == 2
    app.stop_wardrive()


def test_starting_a_wardrive_takes_the_cap_from_the_screen_first(tmp_path, drawn):
    app = mesh_app(tmp_path)
    radio = app.cap.the_radio
    open_lora(app)
    own = app.lora
    wait_for(lambda: own.state == mesh.LISTENING)
    assert app.start_wardrive()
    assert app.lora is None and own.radio is None and radio.closed == 1, "the screen let go before the wardrive began"
    wait_for(lambda: app.drive.mesh is not None and app.drive.mesh.state == mesh.LISTENING)
    assert len(radio.opened) == 2 and radio.closed == 1 and app.drive.mesh.taps == ()
    app.stop_wardrive()


def test_the_screen_says_why_nothing_listens(tmp_path, drawn):
    for name, cap, settings, title, value in (
            ("gone", FakeCap(sx1262.ABSENT), {}, "No LoRa cap", ("No cap", gfx.MUTED)),
            ("off", FakeCap(sx1262.OFF), dict(lora=False), "LoRa is off", ("Off", gfx.MUTED)),
            ("look", FakeCap(sx1262.CHECKING), {}, "Looking for the cap", ("Checking", gfx.MUTED)),
            ("busy", FakeCap(sx1262.BUSY_ELSEWHERE), {}, "The cap cannot listen", ("Unavailable", gfx.AMBER)),
            ("band", FakeCap(), dict(country="ZA"), "No LoRa band", ("No band", gfx.MUTED)),
            ("where", FakeCap(), dict(country_set=False), "Set your country", ("Ready", gfx.GOLD))):
        app = mesh_app(tmp_path / name, cap=cap, **settings)
        assert radio_screens.value(app, "lora") == value, name
        open_lora(app)
        assert title in lines(app, drawn), name
        assert app.lora is None and app.cap.the_radio.opened == [], name
        press(app, "ESC")


def test_set_to_on_the_screen_listens_without_a_look_for_the_cap_and_says_when_it_is_missing(tmp_path, drawn):
    from tests.fakes import FakeRadio
    app = mesh_app(tmp_path / "there", cap=FakeCap(sx1262.ABSENT), lora=True)
    open_lora(app)
    wait_for(lambda: app.lora is not None and app.lora.state == mesh.LISTENING)
    lines(app, drawn)
    assert app.cap.state == sx1262.FOUND, "listening found the cap that was never looked for"
    press(app, "ESC")
    gone = mesh_app(tmp_path / "gone", cap=FakeCap(sx1262.ABSENT, FakeRadio(error=sx1262.ABSENT)), lora=True)
    open_lora(gone)
    wait_for(lambda: gone.lora.state == mesh.FAILED)
    text = lines(gone, drawn)
    assert "Not listening" in text and gone.cap.state == sx1262.ABSENT
    assert radio_screens.value(gone, "lora") == ("Restarting", gfx.AMBER)
    press(gone, "ESC")
    assert gone.lora is None


def test_the_radio_help_lines_fit_under_the_list():
    canvas = gfx.Canvas()
    for key, words in radio_screens.HELP.items():
        assert canvas.text_width(words, gfx.font("ui", 9)) <= gfx.W - 20, key


def test_during_a_wardrive_in_a_country_without_a_band_radio_says_so(tmp_path):
    app = mesh_app(tmp_path, country="ZA")
    press(app, "W")
    assert app.drive.mesh is None and radio_screens.value(app, "lora") == ("No band", gfx.MUTED)
    app.stop_wardrive()


def test_a_square_hat_has_no_lora_entry(tmp_path):
    app = mesh_app(tmp_path)
    assert [entry[0] for entry in radio_screens.entries(app)] == ["aircraft", "lora", "listen", "stick", "spectrum",
                                                              "hackrf"]
    app.cap.cardputer = False
    assert [entry[0] for entry in radio_screens.entries(app)] == ["aircraft", "listen", "stick", "spectrum", "hackrf"]


def test_a_feed_that_fails_never_stops_the_listener_and_the_feed_keeps_only_the_last_packets(tmp_path):
    app = mesh_app(tmp_path)
    live = app.lora_open()
    wait_for(lambda: live.state == mesh.LISTENING)

    def broken(*args):
        raise RuntimeError("feed")
    live.taps = (broken, app.lora_feed)
    for source in range(1, session.FEED_ROWS + 6):
        app.cap.the_radio.hear(meshtastic_packet_plain(source))
    wait_for(lambda: len(live.mesh) == session.FEED_ROWS + 5)
    rows = app.lora_feed.rows()
    assert len(rows) == session.FEED_ROWS and rows[0].node == "%08x" % (session.FEED_ROWS + 5)
    assert live.state == mesh.LISTENING and len(live.mesh) == session.FEED_ROWS + 5
    app.lora_close()


def meshtastic_packet_plain(source):
    """A packet on a private channel: only its sender can be read."""
    import struct
    return struct.pack("<IIIBBBB", 0xFFFFFFFF, source, 7, 0x63, 0x55, 0, 0) + bytes(24)


def test_longturbo_and_the_other_channels_are_where_the_firmware_puts_them():
    def mhz(profile):
        return profile.frequency_hz / 1e6
    fast, turbo = sx1262.meshtastic("US"), sx1262.meshtastic("US", "LongTurbo")
    assert (mhz(fast), fast.bandwidth_hz, fast.spreading_factor, fast.coding_rate) == (906.875, 250000, 11, 5)
    assert (mhz(turbo), turbo.bandwidth_hz, turbo.spreading_factor, turbo.coding_rate) == (908.75, 500000, 11, 8)
    assert turbo.name == "Meshtastic LongTurbo" and turbo.sync_word == fast.sync_word
    assert mhz(sx1262.meshtastic("ANZ", "LongTurbo")) == 921.75 and mhz(sx1262.meshtastic("ANZ")) == 919.875
    assert mhz(sx1262.meshtastic("KR", "LongTurbo")) == 922.75
    assert mhz(sx1262.meshtastic("BR_902", "LongTurbo")) == 906.25
    assert mhz(sx1262.meshtastic("EU_868")) == 869.525
    assert sx1262.meshtastic("EU_868", "LongTurbo") is None, "Europe's band is narrower than LongTurbo"
    assert sx1262.plan("US") == [fast, sx1262.meshcore("US")], "a wardrive listens as it always did"
    assert sx1262.listen("US") == sx1262.plan("US") and sx1262.listen("US", "longfast") == [fast]
    assert sx1262.listen("US", "longturbo") == [turbo] and sx1262.listen("US", "meshcore") == [sx1262.meshcore("US")]
    assert sx1262.listen("DE", "longturbo") == [] and sx1262.listen("XX", "longfast") == []
    assert sx1262.listen("JP", "longfast") == [], "out of the cap's reach"


def test_l_chooses_one_network_to_listen_to_and_keeps_the_choice(tmp_path, drawn):
    pytest.importorskip("cryptography")
    from quartermaster.system import config
    from quartermaster.ui import screens
    app = mesh_app(tmp_path)
    radio = app.cap.the_radio
    screen = open_lora(app)
    wait_for(lambda: app.lora.state == mesh.LISTENING)
    press(app, "L")
    assert isinstance(app.screen, screens.Picker)
    text = lines(app, drawn)
    for words in ("Listen to", "All in turn", "30 s each", "Meshtastic LongFast", "906.875 MHz",
                  "Meshtastic LongTurbo", "908.750 MHz", "MeshCore", "910.525 MHz"):
        assert words in text, words
    press(app, "DOWN", "DOWN", "ENTER")
    turbo = sx1262.meshtastic("US", "LongTurbo")
    assert app.screen is screen and app.cfg["lora_listen"] == "longturbo"
    wait_for(lambda: app.lora.plan == [turbo] and radio.tuned[-1:] == [turbo])
    assert app.lora.status()["detail"] == "Meshtastic LongTurbo 908.750 MHz"
    assert "It listens to one network." in " ".join(lines(app, drawn))
    assert config.load(tmp_path / "config.json")["lora_listen"] == "longturbo"
    press(app, "ESC")
    assert app.lora is None
    press(app, "ENTER", "DOWN", "ENTER")                    # LoRa, then Mesh nodes
    assert isinstance(app.screen, lora_screens.LoraScreen)
    wait_for(lambda: app.lora.state == mesh.LISTENING)
    assert radio.opened[-1] == turbo, "the choice is kept for the next time"
    press(app, "ESC")


def test_the_listen_choice_never_reaches_a_wardrive_and_is_read_back_safely(tmp_path, drawn):
    pytest.importorskip("cryptography")
    from quartermaster.system import config
    app = mesh_app(tmp_path)
    app.cfg["lora_listen"] = "meshcore"
    assert app.start_wardrive()
    wait_for(lambda: app.drive.mesh is not None)
    assert app.drive.mesh.plan == sx1262.plan("US"), "a wardrive listens to each network in turn"
    press(app, "ESC")
    screen = open_lora(app)
    assert ("L", "Listen") not in screen.hints(app)
    press(app, "L")
    assert app.screen is screen and app.toast_text == "A wardrive listens to each network in turn."
    assert app.cfg["lora_listen"] == "meshcore"
    app.shutdown()
    path = tmp_path / "listen.json"
    config.save(dict(config.load(path), lora_listen="longturbo"), path)
    assert config.load(path)["lora_listen"] == "longturbo"
    config.save(dict(config.load(path), lora_listen="everything"), path)
    assert config.load(path)["lora_listen"] == "all"
    app.cfg.update(country="DE", lora_listen="longturbo")
    assert app.lora_plan() == sx1262.plan("DE"), "where the country has no such channel it listens to all in turn"


def lora_drive(app, drawn=None):
    """A LoRa wardrive started from the LoRa screen, with W and the confirm."""
    from quartermaster.ui import screens
    open_lora(app)
    wait_for(lambda: app.lora.state == mesh.LISTENING)
    press(app, "W")
    assert isinstance(app.screen, screens.Confirm)
    if drawn is not None:
        assert "Start a LoRa wardrive?" in lines(app, drawn)
    press(app, "ENTER")
    assert app.wardriving and app.drive.lora_only and isinstance(app.screen, screens.Wardrive)
    wait_for(lambda: app.drive.mesh is not None and app.drive.mesh.state == mesh.LISTENING)
    return app.drive


def test_w_on_the_lora_screen_starts_a_wardrive_of_mesh_nodes_alone(tmp_path, drawn):
    import threading
    from quartermaster.ui import screens
    app = mesh_app(tmp_path, ble=True)
    before = dict(app.cfg)
    radio = app.cap.the_radio
    drive = lora_drive(app, drawn)
    assert app.lora is None and len(radio.opened) == 2 and radio.closed == 1, "the screen let go of the cap first"
    assert app.cfg == before and drive.cfg["ble"] is False and drive.cfg["adsb"] is False
    assert drive.fleet.adapters == []
    assert not any(thread.name == "ble" for thread in threading.enumerate() if thread in drive._threads)
    heard_meshtastic(app, ALICE)
    app.screen._nodes_at = None
    text = lines(app, drawn)
    assert "LORA WARDRIVE" in text and "MESH NODES" in text and "PACKETS" in text and "!a1b2c3d4" in text
    for words in ("WI-FI", "BLUETOOTH", "LOGGED"):
        assert words not in text, words
    assert not any("GHz" in line or " radio" in line for line in text)
    assert app.screen.refresh == 0.25, "an alert banner shows as fast as on any wardrive"
    assert ("Tab", "All") not in app.screen.hints(app)
    press(app, "TAB")
    assert isinstance(app.screen, screens.Wardrive)
    status = drive.status()
    assert status["lora_only"] is True and status["wifi"] == 0 and status["ble"] == 0 and status["rows"] == 0
    assert status["adapters"] == [] and status["power"] is None
    assert "Nothing has been logged yet" not in app.ending("Saved.", "Stops.")
    app.stop_wardrive()
    assert isinstance(app.screen, screens.Summary)
    text = lines(app, drawn)
    assert "Mesh nodes" in text and "Packets heard" in text and "Wi-Fi networks" not in text
    logs = sorted(path.name for path in (tmp_path / "logs").iterdir())
    assert [name for name in logs if name.endswith(".mesh.json.gz")] and not any(".wigle." in n for n in logs)
    assert not any(name.endswith(".summary.csv") for name in logs)
    assert app.screen.hints(app)[-1] == ("W", "New LoRa drive")
    press(app, "W")
    assert app.wardriving and app.drive.lora_only
    wait_for(lambda: not app.drive.status()["waiting_for_fix"])
    app.stop_wardrive()
    text = lines(app, drawn)
    assert "Nothing: no mesh node was heard" in text and "No mesh node was heard, so nothing was saved." in text


def test_a_lora_wardrive_is_refused_with_the_reason_when_the_cap_cannot_listen(tmp_path, drawn):
    from quartermaster.ui import screens
    for cap, settings, words in ((FakeCap(sx1262.ABSENT), {}, "No LoRa cap"),
                                 (FakeCap(sx1262.CHECKING), {}, "Looking for the cap"),
                                 (FakeCap(), dict(lora=False), "LoRa is off"),
                                 (FakeCap(), dict(country="ZA"), "No LoRa band"),
                                 (FakeCap(), dict(country_set=False), "Set your country")):
        app = mesh_app(tmp_path / words.replace(" ", ""), cap=cap, **settings)
        assert app.start_wardrive(lora_only=True) is False and not app.wardriving
        assert not isinstance(app.screen, (screens.Confirm, screens.Picker)) and words in lines(app, drawn)
        open_lora(app)
        press(app, "W")
        assert isinstance(app.screen, lora_screens.LoraScreen) and not app.wardriving
        app.shutdown()


def test_every_other_way_to_start_a_wardrive_starts_a_whole_one(tmp_path, drawn):
    app = mesh_app(tmp_path)
    assert app.start_wardrive() and not app.drive.lora_only and "lora_only" not in app.drive.status()
    assert app.screen.title == "WARDRIVE" and ("Tab", "All") in app.screen.hints(app)
    app.stop_wardrive()
    assert app.screen.hints(app)[-1] == ("W", "New wardrive")
    press(app, "W")
    assert app.wardriving and not app.drive.lora_only
    app.stop_wardrive()


def test_a_lora_wardrive_says_when_the_cap_is_not_there_yet_and_ignores_other_radios(tmp_path, drawn):
    from quartermaster.modes.engine import Wardrive
    from quartermaster.ui import screens
    app = mesh_app(tmp_path, cap=FakeCap(sx1262.CHECKING), lora=True)
    app.drive = Wardrive(app.cfg, app.gps, root=tmp_path, adapters=None, ble=None, cap=app.cap, lora_only=True)
    app.drive.start()
    assert app.drive.mesh is None and app.drive.status()["lora"] is None and app.drive.adapters == []
    app.push(screens.Wardrive(app))
    assert any("Waiting for the LoRa cap" in line for line in lines(app, drawn))
    app.hw.stalled = [{"label": "Some adapter (wlan1)"}]
    assert "not starting" not in (screens.Wardrive.warning(app, app.drive.status()) or ("",))[0]
    app._plugs = app.plugged()
    app._plugs_at = None
    app.hw.sdr = [{"usb_id": "0bda:2838", "label": "RTL2838UHIDIR", "port": "1-1.3"}]
    said = []
    toast, app.toast = app.toast, lambda text, *a, **k: said.append(text)
    app.watch_plugs()
    app.toast = toast
    assert said == [], "an RTL-SDR stick plugged in is nothing to a LoRa wardrive"
    assert app.drive.checkpoint() is False
    app.stop_wardrive()


def test_a_lora_wardrive_says_so_when_its_mesh_log_cannot_be_written(tmp_path, drawn, monkeypatch):
    import errno
    app = mesh_app(tmp_path)
    drive = lora_drive(app)
    assert drive.checkpoint() is False, "nothing heard yet"
    heard_meshtastic(app, ALICE)
    assert drive.checkpoint() is True and drive.error == ""
    save = mesh.save_journal

    def refuse(*args, **kwargs):
        raise OSError(errno.EROFS, "Read-only file system")
    monkeypatch.setattr(mesh, "save_journal", refuse)
    assert drive.checkpoint() is False and drive.error == "Cannot write the mesh log: Read-only file system"
    monkeypatch.setattr(mesh, "save_journal", save)
    assert drive.checkpoint() is True and drive.error == ""
    app.stop_wardrive()


# Sending from the chat: S, a network, the words.

TIMED = dict(FIX, utc="2026-11-18T12:00:00Z")


def chat(app):
    """The LoRa screen on its chat, listening."""
    screen = open_lora(app)
    wait_for(lambda: app.lora.state == mesh.LISTENING)
    press(app, "TAB")
    assert screen.view == "chat"
    return screen


def decoded(app, protocol="meshtastic"):
    from quartermaster.lora import meshpackets
    return [meshpackets.decode(frame, protocol, texts=True) for frame, *_ in app.cap.the_radio.transmitted]


def test_s_in_the_chat_asks_before_sending_is_ever_switched_on(tmp_path, drawn):
    pytest.importorskip("cryptography")
    from quartermaster.lora import identity
    from quartermaster.system import config
    from quartermaster.ui import screens
    app = mesh_app(tmp_path)
    radio = app.cap.the_radio
    screen = chat(app)
    assert app.cfg["lora_tx"] is False and app.lora.permit is None and app.lora_sender is None
    assert "S sends one." in " ".join(lines(app, drawn))
    press(app, "S")
    assert isinstance(app.screen, screens.Confirm)
    text = " ".join(lines(app, drawn))
    assert "Turn on LoRa sending?" in text and "anyone can read" in text and "a wardrive never sends" in text
    press(app, "ENTER")
    assert app.screen is screen and app.cfg["lora_tx"] is False, "Cancel is the choice a hasty OK takes"
    assert identity.load() is None and app.lora.permit is None
    press(app, "S", "RIGHT", "ENTER")
    assert app.cfg["lora_tx"] is True and config.load(tmp_path / "config.json")["lora_tx"] is True
    made = identity.load()
    assert made is not None and app.lora.permit is not None
    assert app.lora.own == frozenset({("meshtastic", made["meshtastic"]["node"])})
    assert isinstance(app.screen, screens.Picker)
    text = lines(app, drawn)
    assert "Send a message" in text and "Meshtastic LongFast" in text and "MeshCore Public" in text
    assert "as " + made["meshtastic"]["long_name"] in text and "as " + made["meshcore"]["name"] in text
    assert "Names and power" in text and "17 dBm" in text and "Meshtastic LongTurbo" not in text
    press(app, "ENTER")
    assert isinstance(app.screen, screens.TextInput) and app.screen.limit == 200
    text = " ".join(lines(app, drawn))
    assert "Meshtastic LongFast" in text and "anyone can read it" in text and "0 of 360 s" in text
    assert app.screen.hints(app)[0] == ("OK", "Send")
    typed(app, "hello mesh")
    assert radio.transmitted == [], "nothing goes out before OK"
    press(app, "ENTER")
    assert app.screen is screen
    wait_for(lambda: len(radio.transmitted) == 2)
    note, message = decoded(app)
    assert note["name"] == made["meshtastic"]["long_name"] and message["text"] == "hello mesh"
    wait_for(lambda: app.lora_feed.status(app.lora_feed.said()[0].id)[0] == session.SENT)
    text = lines(app, drawn)
    assert "You" in text and "hello mesh" in text and "Sent" in text and "MT" in text
    assert screen.hints(app) == [("OK", "Read"), ("Tab", "Packets"), ("U", "Uploads"), ("L", "Listen"),
                                 ("S", "Send"), ("Esc", "Back")]
    assert "Back" in text, "every hint still fits in the footer"
    press(app, "ENTER")
    assert isinstance(app.screen, lora_screens.MessageDetail)
    text = " ".join(lines(app, drawn))
    assert "You, as " + made["meshtastic"]["long_name"] in text and "Meshtastic, public" in text
    assert "Status" in text and "Sent" in text and "hello mesh" in text and "No repeat does not mean" in text
    press(app, "ESC", "S")
    assert isinstance(app.screen, screens.Picker), "once on, S goes straight to the networks"
    press(app, "ESC", "ESC")
    assert app.lora is None and radio.closed == 1


def test_a_message_can_be_sent_on_meshcore_once_the_gps_has_the_time(tmp_path, drawn):
    pytest.importorskip("cryptography")
    from quartermaster.ui import screens
    app = mesh_app(tmp_path / "a", lora_tx=True, lora_listen="meshcore")
    chat(app)
    press(app, "S")
    assert [option[0] for option in app.screen.options] == ["meshcore", "setup"]
    press(app, "ENTER")
    assert not isinstance(app.screen, screens.TextInput)
    assert app.toast_text == "MeshCore needs GPS time or an internet-synchronized clock"
    assert app.cap.the_radio.transmitted == []
    timed = mesh_app(tmp_path / "b", lora_tx=True, lora_listen="meshcore")
    timed.gps.fix = TIMED
    chat(timed)
    press(timed, "S", "ENTER")
    assert isinstance(timed.screen, screens.TextInput) and timed.screen.limit == 140 - 7 - 2
    typed(timed, "hello core")
    press(timed, "ENTER")
    wait_for(lambda: timed.cap.the_radio.transmitted)
    said = decoded(timed, "meshcore")[0]
    assert said["text"] == "hello core" and said["sender"] == timed.lora_sender.identity["meshcore"]["name"]
    text = lines(timed, drawn)
    assert "You" in text and "MC" in text
    app.lora_close()
    timed.lora_close()


def test_a_wardrive_never_sends_and_leaves_this_devices_own_node_out(tmp_path, drawn):
    pytest.importorskip("cryptography")
    from quartermaster.lora import meshsend
    from quartermaster.ui import screens
    app = mesh_app(tmp_path, lora_tx=True)
    radio = app.cap.the_radio
    chat(app)
    press(app, "S", "ENTER")
    typed(app, "before the drive")
    press(app, "ENTER")
    wait_for(lambda: len(radio.transmitted) == 2)
    node = app.lora_sender.node
    press(app, "ESC", "ESC")
    assert app.start_wardrive(ask=False) is not False
    wait_for(lambda: app.drive.mesh is not None and app.drive.mesh.state == mesh.LISTENING)
    assert app.drive.mesh.permit is None and app.drive.mesh.post(b"x", sx1262.plan("US")[0], 17) is False
    assert app.drive.mesh.own == frozenset({("meshtastic", "%08x" % node)})
    radio.hear(meshsend.meshtastic_nodeinfo(node, 77, "Me", "ME")[:15] + b"\x42" +
               meshsend.meshtastic_nodeinfo(node, 77, "Me", "ME")[16:])
    heard_meshtastic(app, ALICE)
    assert list(app.drive.mesh.mesh.nodes) == [("meshtastic", "%08x" % ALICE)]
    screen = lora_screens.LoraScreen(app)
    app.push(screen)
    press(app, "TAB")
    assert screen.view == "chat" and ("S", "Send") not in screen.hints(app)
    press(app, "S")
    assert app.toast_text == "Sending is off during a wardrive" and not isinstance(app.screen, screens.Picker)
    assert len(radio.transmitted) == 2 and app.drive.mesh.permit is None
    app.drive.stop()


def test_a_wardrive_of_someone_who_never_sent_loads_nothing_of_sending(tmp_path):
    app = mesh_app(tmp_path)
    assert app.start_wardrive(ask=False) is not False
    wait_for(lambda: app.drive.mesh is not None)
    assert app.lora_sender is None and app.drive.mesh.own == frozenset() and app.drive.mesh.permit is None
    app.drive.stop()


def test_names_and_power_are_changed_from_the_send_list_and_sending_can_be_switched_off(tmp_path, drawn):
    pytest.importorskip("cryptography")
    from quartermaster.lora import identity
    from quartermaster.system import config
    from quartermaster.ui import screens
    app = mesh_app(tmp_path, lora_tx=True)
    screen = chat(app)
    press(app, "S", "DOWN", "DOWN", "ENTER")
    assert isinstance(app.screen, screens.Picker) and app.screen.title == "Names and power"
    made = identity.load()
    text = lines(app, drawn)
    for words in ("Meshtastic name", made["meshtastic"]["long_name"], "Short name", "MeshCore name",
                  made["meshcore"]["name"], "Power", "Normal, 17 dBm", "Sending", "On"):
        assert words in text, words
    press(app, "ENTER")
    assert isinstance(app.screen, screens.TextInput) and app.screen.value == made["meshtastic"]["long_name"]
    assert "Do not use your own" in " ".join(lines(app, drawn))
    for _ in made["meshtastic"]["long_name"]:
        press(app, "BACKSPACE")
    typed(app, "Black Pearl")
    press(app, "ENTER")
    assert identity.load()["meshtastic"]["long_name"] == "Black Pearl"
    assert identity.load()["meshtastic"]["node"] == made["meshtastic"]["node"], "the node number never changes"
    press(app, "S", "DOWN", "DOWN", "ENTER", "DOWN", "DOWN", "ENTER")
    typed(app, "a:b")
    press(app, "ENTER")
    assert app.toast_text == "A name cannot have a colon" and identity.load()["meshcore"] == made["meshcore"]
    press(app, "S", "DOWN", "DOWN", "ENTER", "DOWN", "DOWN", "DOWN", "ENTER")
    assert app.screen.title == "Power" and [option[0] for option in app.screen.options] == [10, 17, 22]
    press(app, "DOWN", "ENTER")
    assert app.cfg["lora_tx_dbm"] == 22 and config.load(tmp_path / "config.json")["lora_tx_dbm"] == 22
    press(app, "S", "ENTER")
    typed(app, "loud")
    press(app, "ENTER")
    radio = app.cap.the_radio
    wait_for(lambda: len(radio.transmitted) == 2)
    assert {entry[2] for entry in radio.transmitted} == {22}
    assert decoded(app)[0]["name"] == "Black Pearl", "a new name is told before the next message"
    press(app, "S", "DOWN", "DOWN", "ENTER", "UP", "ENTER")
    assert app.cfg["lora_tx"] is False and app.lora.permit is None and app.toast_text == "LoRa sending is off"
    assert app.lora.post(b"x", sx1262.plan("US")[0], 17) is False
    press(app, "S")
    assert isinstance(app.screen, screens.Confirm) and app.screen is not screen
    app.lora_close()


def test_sending_is_not_offered_where_the_rules_are_not_known(tmp_path):
    pytest.importorskip("cryptography")
    from quartermaster.ui import screens
    from quartermaster.lora import identity
    off = mesh_app(tmp_path / "off", country="KR")
    screen = chat(off)
    press(off, "S")
    # Nothing is switched on and no name is made where nothing could ever be sent.
    assert off.toast_text == "Sending is not offered in this country" and off.screen is screen
    assert off.cfg["lora_tx"] is False and identity.load() is None and off.lora.permit is None
    off.lora_close()
    # Switched on in another country before: the way to switch it off is still there, and only that. No name is
    # made there, and a damaged one is left as it is.
    identity.PATH.parent.mkdir(parents=True, exist_ok=True)
    identity.PATH.write_text("{")
    app = mesh_app(tmp_path, lora_tx=True, country="KR")
    chat(app)
    press(app, "S")
    assert app.toast_text == "Sending is not offered in this country" and isinstance(app.screen, screens.Picker)
    assert [option[0] for option in app.screen.options] == ["off"]
    assert identity.PATH.read_text() == "{" and [found.name for found in identity.PATH.parent.iterdir()] == [
        identity.PATH.name]
    press(app, "ESC")
    identity.PATH.unlink()
    made, _ = identity.create()
    press(app, "S")
    assert [option[0] for option in app.screen.options] == ["setup"] and identity.load() == made
    press(app, "ENTER", "UP", "ENTER")
    assert app.cfg["lora_tx"] is False and app.toast_text == "LoRa sending is off"
    assert app.cap.the_radio.transmitted == []
    app.lora_close()


def test_a_name_that_cannot_be_saved_never_leaves_sending_stuck_on(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    from quartermaster.lora import identity
    from quartermaster.ui import screens

    def broken(*args, **more):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(identity, "_written", broken)
    first = mesh_app(tmp_path / "first")
    screen = chat(first)
    press(first, "S", "RIGHT", "ENTER")
    assert first.toast_text == "The LoRa name could not be read or saved" and first.screen is screen
    assert first.cfg["lora_tx"] is False and first.lora.permit is None, "the switch stays off"
    first.lora_close()
    # Switched on before and the name is gone now: nothing is sent, and the switch can still be turned off.
    app = mesh_app(tmp_path, lora_tx=True)
    chat(app)
    press(app, "S")
    assert app.toast_text == "The LoRa name could not be read or saved" and isinstance(app.screen, screens.Picker)
    assert [option[0] for option in app.screen.options] == ["off"]
    press(app, "ENTER")
    assert app.cfg["lora_tx"] is False and app.lora.permit is None and app.toast_text == "LoRa sending is off"
    assert app.cap.the_radio.transmitted == []
    app.lora_close()


def test_what_was_typed_is_kept_when_it_cannot_be_sent_and_a_long_name_never_runs_over_its_row(tmp_path, drawn):
    pytest.importorskip("cryptography")
    from quartermaster.lora import meshsend
    from quartermaster.ui import screens
    app = mesh_app(tmp_path, lora_tx=True)
    screen = chat(app)
    press(app, "S", "ENTER")
    typed(app, "north gate closed")
    app.lora.state = mesh.FAILED
    press(app, "ENTER")
    assert app.toast_text == "LoRa is not listening"
    assert isinstance(app.screen, screens.TextInput) and app.screen.value == "north gate closed"
    app.lora.state = mesh.LISTENING
    press(app, "ENTER")
    assert app.screen is screen
    wait_for(lambda: len(app.cap.the_radio.transmitted) == 2)
    assert "1 public message · newest first" in lines(app, drawn), "the one sent is counted with the ones heard"
    name = "N" * meshsend.LONG_NAME_MAX
    app.lora_sender.rename("long_name", name)
    press(app, "S")
    text = lines(app, drawn)
    shown = [words for words in text if words.startswith("as NNN")]
    assert "Meshtastic LongFast" in text and len(shown) == 1 and shown[0].endswith("…") and len(shown[0]) < 30
    font = gfx.font("mono", 8)
    room = (gfx.W - 68) - 28 - gfx.Canvas().text_width("Meshtastic LongFast", gfx.font("ui", 10))
    assert gfx.Canvas().text_width(shown[0], font) <= room
    app.lora_close()


def test_the_settings_file_cannot_switch_sending_on_by_a_slip(tmp_path):
    import json
    from quartermaster.system import config
    path = tmp_path / "config.json"
    assert config.load(path)["lora_tx"] is False and config.load(path)["lora_tx_dbm"] == 17
    for value in ("yes", 1, "true", None):
        path.write_text(json.dumps({"lora_tx": value, "lora_tx_dbm": 30}))
        loaded = config.load(path)
        assert loaded["lora_tx"] is False and loaded["lora_tx_dbm"] == 17
    path.write_text(json.dumps({"lora_tx": True, "lora_tx_dbm": 10}))
    assert config.load(path)["lora_tx"] is True and config.load(path)["lora_tx_dbm"] == 10
