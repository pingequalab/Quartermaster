#!/usr/bin/env python3
"""Render every screen with sample data: python3 tools/render_screens.py [--out screenshots] [--scale 1] [--gif]
[--hats]

The pictures of the DIY screens, for both Waveshare HATs, with their dates in UTC so that every computer draws the same:
python3 tools/render_screens.py --out docs/screens --diy"""

import argparse
import math
import os
from pathlib import Path
import sys
import tempfile
import time

from PIL import features

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from quartermaster import __version__
from quartermaster.aircraft import adsb, skyview
from quartermaster.alerts import drive_watch, tones
from quartermaster.alerts.recon import STRONG
from quartermaster.logbook import wigle
from quartermaster.lora import mesh, sx1262
from quartermaster.modes.engine import Wardrive
from quartermaster.modes.recon_engine import Recon
from quartermaster.nodes import biscuit, jcmk
from quartermaster.nodes.esp32 import NodeManager
from quartermaster.online import accounts, homewifi, stats, uploads
from quartermaster.radio import deepscan
from quartermaster.system import config, powerguard
from quartermaster.system.clock_health import ClockStatus
from quartermaster.ui import gfx, screens, splash
from quartermaster.ui.app import App, FlashJob
from quartermaster.ui.keys import ScriptedInput
from tests.fakes import (ADAPTERS, FIX, Ble, Clock, Display, FakeAir, FakeBus, FakeCap, FakeHub, FakeNode,  # noqa: E402
                         FakeRtlAdsb, Fleet, Fox, Gps, Hardware, NoBle, QuietFleet, Silent, adsb_frame, frames_for,
                         plane, usb_serial, velocity_me)

NOW = 1795000000
KEYS = {"wigle_name": "AID0f1e2d3c4b5a69788796a5b4c3d2e1f0", "wigle_token": "5a4b3c2d1e0f9a8b7c6d5e4f3a2b1c0d",
        "wdgwars_key": "c7" * 32, "wardrift_key": ""}
BLUETOOTH = [("C4:7C:8D:11:22:01", "Galaxy Buds2 Pro", -58), ("E4:5F:01:77:88:04", "JBL Flip 6", -80)]
MAST, SPARE = "dc5475c8a1b2", "48ca43e91a2b"
HUB, BOW, STERN = "dc5475c8a3c4", "48ca43e93d01", "48ca43e95e02"
# Aircraft in view: address, callsign, km east and north of the GPS fix at the end, feet, knots, track, feet per
# minute, squawk, category, and every how many steps of eight seconds it is heard.
SKY = [("a4f2c1", "QTM412", 7.9, 1.1, 7100, 262.0, 109.0, -1216, "4521", "A3", 1),
       ("c05f11", "QTM9", 3.1, -1.9, 1200, 96.0, 250.0, 0, "0421", "A7", 3),
       ("a6b0d3", "N512QM", -9.0, -21.0, 4500, 118.0, 33.0, 0, "1200", "A1", 3),
       ("4ca7b5", "VTS1023", 62.0, 48.0, 38000, 461.0, 271.0, 0, "2254", "A5", 3),
       ("0d09e2", "", 140.0, -60.0, 24000, 402.0, 180.0, 0, None, None, 5)]
SKY_STEPS, SKY_STEP = 24, 8.0
HATS = (("st7735-128", 128), ("st7789-240", 240))
HAT_TILES = ("menu", "settings", "wardrive", "confirm", "hardware")
HAT_SLOT, HAT_GAP, HAT_LABEL = 256, 2, 19
HAT_GROUND = (24, 32, 40)
DIY = ("menu", "wardrive", "actions", "stop", "stop-no-save", "alert", "hardware", "settings", "logs", "stats",
       "stats-wigle", "stats-wdgwars", "stats-wardrift", "keys", "phone-setup", "home-wifi", "keyboard", "aircraft",
       "aircraft-detail", "aircraft-route", "recon", "about", "node-menu", "biscuit", "biscuit-node", "jcmk",
       "jcmk-pairing", "jcmk-node", "nodes", "node-detail", "flashing", "flashed", "pairing",
       "settings-monitor", "settings-monitor-debug", "settings-no-gps", "settings-no-gps-options",
       "performance", "diagnostics", "diagnostics-audio", "radio-assignments", "radio-bands",
       "settings-coordinated", "coordinated-options", "hardware-coordinated", "coordinated-waiting",
       "performance-coordinated",
       "radio-bluetooth", "logs-aircraft", "logs-mesh-filter")
NODE_SECONDS = 754
# What the three sites answer for the pictures of the Stats screens, and how much each main number grew in a week.
SITES = {
    "wigle": ({"success": True, "user": "blackbeard", "rank": 1520, "monthRank": 88, "statistics": {
        "discoveredWiFiGPS": 48211, "discoveredWiFi": 49002, "discoveredBtGPS": 9120, "discoveredCellGPS": 311,
        "eventMonthCount": 14, "eventPrevMonthCount": 22, "totalWiFiLocations": 402113, "prevRank": 1532,
        "prevMonthRank": 91, "first": "2021-04-02 10:11:12"}}, 2607),
    "wdgwars": ({"username": "blackbeard", "wifi": 30500, "ble": 7400, "aircraft": 1210, "mesh": 64, "total": 39174,
                 "badges": ["first-blood", "night-owl", "sky-watcher"], "rank": 212,
                 "gang": {"name": "Night Owls", "tag": "OWL"}, "new_ap_limit": {"used": 812, "limit": 5000}}, 1840),
    "wardrift": ({"characters": [{"name": "Calico", "level": 17, "currency": 2290, "exp": 1860,
                                  "exp_to_next_level": 640, "faction_id": 3, "class_name": "Ranger"}],
                  "wardrive": {"lifetime": {"access_points_discovered": 41077, "routes_logged": 96,
                                            "threats_flagged": 12}, "streak_days": 5}}, 1312),
}
NO_RAQM = "Pillow lays out text here without raqm, so its letters are spaced differently from the DIY pictures."


class Site:
    """Stands in for the setup page server so the QR code and PIN are the same in every render."""

    pin, port, visits, saves, locked = "482913", 8642, 0, 0, False

    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        return self

    def stop(self):
        pass


class Hat(Display):
    """One of the square Waveshare screens of the Raspberry Pi build."""

    def __init__(self, profile, size):
        super().__init__()
        self.profile, self.width, self.height = profile, size, size


class Aircraft:
    """Stands in for the aircraft side of a wardrive, with the aircraft it has heard."""

    count = 23

    def __init__(self, *args, **kwargs):
        self.log = kwargs["log"]
        self.epoch = NOW

    def start(self, epoch):
        self.epoch = epoch

    def stop(self):
        pass

    def finish(self):
        log = self.log()
        if log is None:
            return None
        sky = adsb.Sky()
        sky.update({"aircraft": [plane("%06x" % (0xa00000 + i), FIX["latitude"] + i * 0.01,
                                             FIX["longitude"] + i * 0.01, flight="QTM%03d" % i,
                                             alt_baro=7100, gs=262, track=109) for i in range(self.count)]}, self.epoch)
        target = adsb.file_for(log)
        adsb.write(target, sky, self.epoch)
        return target

    def status(self):
        return {"state": adsb.RUNNING, "aircraft": self.count, "detail": adsb.WORDS[adsb.RUNNING]}


class MeshNodes(mesh.Listener):
    """Stands in for the mesh side of a wardrive, with the nodes it has heard."""

    HEARD = [({"network": "meshtastic", "node": "1a2b3c4d", "name": "Hilltop Rptr", "short_name": "HTR",
               "role": "ROUTER", "position": (25.0912, -77.3801), "hops": 0}, -92.5, 6.25),
             ({"network": "meshtastic", "node": "0badcafe", "name": "Pocket", "short_name": "PKT", "hops": 1},
              -104.0, -2.5),
             ({"network": "meshcore", "node": "ab" * 8, "public_key": "ab" * 32, "name": "Ridge", "role": "REPEATER",
               "position": (25.1302, -77.4115), "hops": 2}, -111.0, -8.75)]

    def start(self, epoch):
        self.prepare(epoch)
        for i in range(9):
            packet, rssi, snr = self.HEARD[i % 3]
            packet = dict(packet, node=packet["node"][:-1] + str(i))
            self.mesh.hear(packet, rssi, snr, epoch + i * 40, (FIX["latitude"], FIX["longitude"], 4.0))
        self.state, self.packets = mesh.LISTENING, 214

    def stop(self):
        pass


class Listening(deepscan.DeepScan):
    """Stands in for Deep scan with the AC1200 listening and the ALFA keeping 6 GHz."""

    def open(self):
        self.state = "ready"
        return True

    def plan_roles(self, adapters, nodes=()):
        self.roles = deepscan.assign(adapters, nodes, choice="wlan2")
        return [a for a in adapters if a["interface"] != "wlan2"]

    def start(self, *sinks):
        self.listeners = {"qmmon0": {"adapter": self.roles["monitor"], "original": "wlan2", "freqs": None}}
        self.stats = {"frames_per_s": 1240.0, "dropped_share": 0.3}
        self.counts = {"flock": 3, "deauth": 0, "networks": 412}
        self.tuning = {"wlan1": {"power_save": "off", "txpower": 20.0, "limit": 30.0}}
        return True

    def tune(self, adapters):
        pass

    def stop(self):
        self.listeners = {}


def _guard(cfg):
    """Power guard with one USB adapter and a USB GPS plugged in, whatever is plugged into the machine that draws the
    pictures."""
    usb = Path(tempfile.mkdtemp(prefix="quartermaster-shots-usb-"))
    for port, vendor, product, kind in (("1-1.2", "0e8d", "7961", "ef"), ("1-1.3", "10c4", "ea60", "00")):
        (usb / port).mkdir()
        for name, text in (("idVendor", vendor), ("idProduct", product), ("bDeviceClass", kind)):
            (usb / port / name).write_text(text + "\n")
    return powerguard.PowerGuard(cfg, sys_usb=usb, sys_net=usb / "net")


def sample_stats(saved, signed_in=True):
    """Stands in for the three sites: every site has answered a moment ago, signed in to Wardrift unless signed_in
    is False. A question is answered here with the same numbers and never reaches a site."""
    read = {"wigle": stats.read_wigle, "wdgwars": stats.read_wdgwars, "wardrift": stats.read_wardrift}
    answers = {service: stats.Answer(stats.OK, "", read[service](answer)) for service, (answer, _) in SITES.items()}
    held = stats.Stats(clock=lambda: NOW, fetch={
        service: lambda saved, base, session=None, service=service: answers[service] for service in answers})
    if signed_in:
        held.data["wardrift_session"] = {"token": "session", "username": "blackbeard"}
    for service, (_, gain) in SITES.items():
        if not held.ready(service, saved):
            continue
        held.record(service, answers[service], key=stats.mark(service, saved, held.data["wardrift_session"]))
        held.data["history"][service].insert(
            0, [NOW - 7 * 86400 + 3600, answers[service].data[stats.HEADLINE[service]] - gain])
    return held


def spectrum_pages(app, shot):
    """Spectrum controls and sample measurements; no receiver or external program is opened."""
    from quartermaster.sdr import runner
    from quartermaster.ui.spectrum_screens import Spectrum
    screen = Spectrum()
    app.push(screen)
    shot("spectrum")
    screen.device = {"kind": "hackrf", "label": "HackRF Pro", "serial": "0" * 32, "port": "1-1"}
    screen.band = screen._scan_band = "915"
    screen.job = runner.Job("spectrum", [], 8)
    screen.job.state = runner.DONE
    screen.job.out = "2026-12-13,12:00:00,910000000,911000000,250000,20,-72.2,-45.1,-68.4,-70.0\n"
    shot("spectrum-results")
    app.pop()
    from quartermaster.ui.hackrf_screens import HackRFCheck
    check = HackRFCheck()
    app.push(check)
    shot("hackrf-check")
    check.result = {"ready": True, "device": {"serial": "0123456789abcdef" * 2}, "spectrum": True,
                    "checks": [{"name": "Receiver", "ok": True, "detail": "HackRF Pro"},
                               {"name": "USB", "ok": True, "detail": "OK"},
                               {"name": "Status", "ok": True, "detail": "Quartermaster reservation available"},
                               {"name": "Software", "ok": True, "detail": "dump1090-fa 11.1"}]}
    shot("hackrf-check-results")
    app.pop()


def lora_pages(app, shot):
    """LoRa in Radio, with the nodes and packets its own listening has heard: the list, the packets and one node."""
    from types import SimpleNamespace
    if app.square:
        return                                              # the LoRa cap only fits the Cardputer
    absent, app.cap = app.cap, FakeCap()
    press(app, "DOWN", "ENTER")
    shot("lora-menu")
    press(app, "DOWN", "ENTER")
    live, feed = app.lora, app.lora_feed
    assert live is not None, "the LoRa screen did not start listening"
    deadline = time.monotonic() + 5
    while live.state != mesh.LISTENING and time.monotonic() < deadline:
        time.sleep(0.01)
    profiles = {profile.protocol: profile for profile in live.plan}
    now, tick = live.clock(), feed.clock
    for i in range(9):
        packet, rssi, snr = MeshNodes.HEARD[i % 3]
        packet = dict(packet, node=packet["node"][:-1] + str(i))
        if i > 2:
            packet.update(name="%s %d" % (packet["name"], i // 3 + 1), short_name="")
        age = 412 - i * 47
        with live._lock:
            live.mesh.hear(packet, rssi - i, snr, now - age, None)
        feed.clock = lambda age=age: tick() - age
        raw = bytes([0x11]) + bytes(40) if packet["network"] == "meshcore" else bytes(40)
        feed(SimpleNamespace(profile=profiles.get(packet["network"]), mesh=live.mesh), raw, rssi - i, snr, packet)
    for age, network, packet in (
            (95, "meshtastic", {"network": "meshtastic", "node": "1a2b3c40", "id": "a", "hops": 0,
                                "text": "Anyone on the hill tonight?"}),
            (61, "meshcore", {"network": "meshcore", "sender": "Ridge", "id": "b", "hops": 2,
                              "text": "Copy, 5 by 5 from the ridge"}),
            (18, "meshtastic", {"network": "meshtastic", "node": "0badcaf1", "id": "c", "hops": 1,
                                "text": "Net at 8 tonight on LongFast"})):
        feed.clock = lambda age=age: tick() - age
        feed(SimpleNamespace(profile=profiles.get(network), mesh=live.mesh), bytes([0x15]) + bytes(40), -97.0, 5.5,
             packet)
    # A message of our own, sent and repeated by two relays, under a made-up name that no file is written for.
    from quartermaster.lora import sending, session as lora_session
    sender = sending.Sender(lambda: app.cfg, feed)
    sender.identity = {"version": 1, "meshtastic": {"node": "5ca1ab1e", "long_name": "Quartermaster ab1e",
                                                    "short_name": "ab1e"}, "meshcore": {"name": "QM-7c21"}}
    held, app.lora_sender = app.lora_sender, sender
    sending_was, app.cfg["lora_tx"] = app.cfg.get("lora_tx", False), True
    feed.clock = lambda: tick() - 9
    feed.sent(lora_session.Said(feed.clock(), "meshtastic", "Quartermaster ab1e", "On the ridge road, heading north",
                                "", None, None, None, "mine-1", True))
    feed.mark("mine-1", lora_session.SENT, "sent")
    with feed._lock:
        feed._status["mine-1"][2].update({b"B", b"C"})
    feed.clock = tick
    live.packets = 12
    press(app)
    shot("lora")
    press(app, "TAB")
    shot("lora-chat")
    press(app, "S")
    shot("lora-send")
    press(app, "ENTER")
    app.screen.value = "Net check from the car park"
    press(app)
    shot("lora-compose")
    press(app, "ESC")
    app.cfg["lora_tx"], app.lora_sender = sending_was, held
    app.lora_arm()
    press(app, "TAB")
    shot("lora-packets")
    press(app, "TAB", "ENTER")
    shot("lora-node")
    press(app, "ESC", "ESC", "UP")
    app.cap = absent


def stats_pages(app, shot, sign_in=True):
    """The four Stats pages, opened from the menu, and the Wardrift page before anyone has signed in."""
    app.open("Stats")
    press(app)
    shot("stats")
    for service in stats.SERVICES:
        press(app, "RIGHT")
        shot("stats-" + service)
    if sign_in:
        held, app.stats = app.stats, sample_stats(KEYS, signed_in=False)
        press(app)
        shot("stats-sign-in")
        app.stats = held
    app.home()


class ClockPicture:
    """Keep the sample settings independent of the host's time service."""

    def status(self, *, refresh=False):
        return ClockStatus(ntp=True, synced=True, checked=0)


class HomeWifiPicture:
    """Home Wi-Fi for the pictures: made-up networks, read at once, and nothing ever joined or asked of the real
    Wi-Fi."""

    busy, result = "", None
    view = {"status": {"state": "connected", "ssid": "Black Pearl", "address": "192.168.4.27"}, "allowed": True,
            "networks": [{"ssid": "Black Pearl", "signal": 92, "security": homewifi.PERSONAL, "ghz": 5},
                         {"ssid": "Tortuga Tavern", "signal": 71, "security": homewifi.PERSONAL, "ghz": 2},
                         {"ssid": "Port Royal Free", "signal": 58, "security": homewifi.OPEN, "ghz": 2},
                         {"ssid": "Navy Yard", "signal": 40, "security": homewifi.ENTERPRISE, "ghz": 5}],
            "saved": [{"ssid": "Black Pearl", "ours": True, "path": "/1"},
                      {"ssid": "Shipwright Cove", "ours": True, "path": "/2"}]}

    def refresh(self, force=False):
        pass

    def take_result(self):
        return None


def build(root, display=None, theme="dark"):
    cfg = config.load(root / "config.json")
    cfg.update(ble_interval=0.5, country_set=True, theme=theme,
               ignore=["Black Pearl Guest", "My iPhone", "a4:91:b1:20:7c:5e"])
    accounts.save(KEYS, root / "accounts.json")
    gps = Gps(FIX)
    ticks = iter(range(NOW, NOW + 10 ** 7, 3))

    def sender(service, path, saved, endpoints, **extra):
        if service == "wigle":
            return uploads.Outcome(uploads.DONE, "WiGLE has it (20261118-00412)", "20261118-00412")
        return uploads.Outcome(uploads.DONE, "WDGWars has it (job 5731)", "5731")
    uploader = uploads.Uploader(root, cfg, accounts_path=root / "accounts.json", sender=sender, clock=lambda: NOW)
    recon = Recon(cfg, gps, root=root, adapters=ADAPTERS, ble=NoBle(), fleet=QuietFleet, sound=Silent(),
                  clock=lambda: NOW)
    clock = Clock()
    bus = FakeBus(clock)
    sys_tty, dev, by_id = usb_serial(root / "usb", {})
    nodes = NodeManager(cfg, bus.factory, sys_tty, dev, by_id, clock=clock, threads=False)
    app = App(display or Display(), ScriptedInput(), gps, cfg, root=root, splash=False, nodes=nodes,
              wardrive=lambda c, g: Wardrive(c, g, root=root, adapters=ADAPTERS, ble=Ble(BLUETOOTH), fleet=Fleet,
                                             guard=_guard, clock=lambda: next(ticks)),
              recon=recon, uploader=uploader, hw=Hardware(), accounts_path=root / "accounts.json",
              config_path=root / "config.json", setup=Site, cap=FakeCap(sx1262.ABSENT),
              tester=lambda service, saved: uploads.Outcome(uploads.DONE, "Signed in to %s as blackbeard"
                                                            % accounts.SERVICE_NAMES[service]),
              stats=sample_stats(KEYS))
    uploader.active = app.active_log
    app.bus = bus
    app._home_wifi = HomeWifiPicture()
    if app.clock_health is not None:
        app.clock_health = ClockPicture()
    return app


def radio_assignment_screens(app, shot):
    """Radio preference previews with sample identities and no device access."""
    from quartermaster.system import radio_choices
    from quartermaster.ui.screens.radio_assignments import RadioAssignments, choose_radio
    depth = len(app.stack)
    previous = app.cfg.get("radio_assignments", {})
    adapters, bluetooth = app.hw.adapters, app.hw.bluetooth
    try:
        app.hw.adapters = [dict(ADAPTERS[0], radio_id="wifi:" + "1" * 32,
                                freqs=[2412, 2437, 5180, 5745, 5955, 6115]),
                           dict(ADAPTERS[-1], radio_id="wifi:" + "2" * 32, freqs=[2412, 2437, 2462])]
        app.hw.bluetooth = [{"name": "hci0", "external": False, "label": "Built-in Bluetooth",
                             "radio_id": "bt:" + "3" * 32}]
        app.cfg["radio_assignments"] = radio_choices.changed(app.cfg, app.hw.adapters[0], "5+6")
        app.cfg["radio_assignments"] = radio_choices.changed(app.cfg, app.hw.bluetooth[0], "selected")
        app.push(RadioAssignments())
        shot("radio-assignments")
        choose_radio(app, app.hw.adapters[0])
        shot("radio-bands")
        app.pop()
        choose_radio(app, app.hw.bluetooth[0])
        shot("radio-bluetooth")
    finally:
        while len(app.stack) > depth:
            app.pop()
        app.cfg["radio_assignments"] = previous
        app.hw.adapters, app.hw.bluetooth = adapters, bluetooth


def coordinated_screens(app, shot):
    """Synthetic two-USB role states; no scanner, ownership or device is started."""
    from quartermaster.system.language import message as ui_message
    from quartermaster.ui.screens.performance import DrivePerformance
    depth = len(app.stack)
    options = {key: app.cfg.get(key) for key in
               ("wifi_channel_priority", "deep_scan", "direct_scan", "radio_tuning")}
    state, radio_status, priority_status = app.recon.state, app.recon.radio_status, app.recon._channel_priority_status
    adapters = app.hw.adapters
    try:
        app.cfg.update(wifi_channel_priority="coordinated", deep_scan=False, direct_scan=False, radio_tuning=False)
        page = screens.Settings()
        page.index = next(i for i, row in enumerate(page.items) if row[0] == "wifi_channel_priority")
        app.push(page)
        shot("settings-coordinated")
        _, label, choices, _ = page.items[page.index]
        app.push(screens.Picker(label, [(value, text, "") for value, text in choices], "coordinated", lambda _: None))
        shot("coordinated-options")
        app.pop()
        app.pop()
        app.hw.adapters = [dict(ADAPTERS[0]), dict(ADAPTERS[0], interface="wlan2", phy="phy2"), ADAPTERS[-1]]
        current = {"policy": "shared", "visit_mode": "coordinated", "state": "active", "phase": "shared",
                   "generation": 3, "participant_count": 2, "fixed_participant_count": 1,
                   "independent_participant_count": 0, "uncovered_channels": 0,
                   "priority_usb_participant_count": 1, "full_usb_participant_count": 1}
        app.recon.state = "running"
        app.recon.radio_status = lambda: [dict(interface=adapter["interface"], bands=adapter["bands"], sweeps=12,
                active_bands=adapter["bands"], active_policy="selected-bands" if index < 2 else "auto")
                for index, adapter in enumerate(app.hw.adapters)]
        app.recon._channel_priority_status = lambda: current
        page = screens.Hardware()
        app.push(page)
        page.top = next(i for i, row in enumerate(page.cards(app)) if row["title"].startswith("Channel priority"))
        shot("hardware-coordinated")
        current.update(state="pending", phase="expanding", priority_usb_participant_count=0, full_usb_participant_count=0)
        shot("coordinated-waiting")
        app.pop()
        current.update(state="active", phase="shared", priority_usb_participant_count=1, full_usb_participant_count=1)
        app.recon.state = state
        page = DrivePerformance(app.root / "logs" / "sample-coordinated.performance.json")
        page.found = {"seconds": 180, "channel_priority": current}
        app.push(page)
        canvas = gfx.Canvas()
        if app.square:
            lines = []
            for label, value, *_ in page.rows(app):
                line = ui_message("%s: %s") % (label, value) if label else value
                lines += canvas.wrap(line, app.square.size - 10, app.square.small)
            page.top = lines.index(str(ui_message("Channel priority")))
        else:
            page.top = next(i for i, row in enumerate(page.layout(canvas, app))
                            if row[1] == str(ui_message("Channel priority")))
        shot("performance-coordinated")
    finally:
        while len(app.stack) > depth:
            app.pop()
        app.cfg.update(options)
        app.hw.adapters = adapters
        app.recon.state, app.recon.radio_status, app.recon._channel_priority_status = state, radio_status, priority_status


def shared_screens(app, shot):
    """Read-only sample handovers. No scan, helper lease or node command is issued."""
    depth = len(app.stack)
    options = {key: app.cfg.get(key) for key in
               ("wifi_channel_priority", "deep_scan", "direct_scan", "radio_tuning")}
    state, radio_status, priority_status = app.recon.state, app.recon.radio_status, app.recon._channel_priority_status
    adapters = app.hw.adapters
    current = {"policy": "shared", "visit_mode": "auto", "state": "pending", "phase": "preparing", "generation": 3,
               "participant_count": 2, "usb_participant_count": 2, "node_participant_count": 0,
               "fixed_participant_count": 1, "uncovered_channels": 0, "independent_participant_count": 0}
    try:
        app.cfg.update(wifi_channel_priority="auto", deep_scan=False, direct_scan=False, radio_tuning=False)
        app.hw.adapters = [dict(ADAPTERS[0]), dict(ADAPTERS[0], interface="wlan2", phy="phy2"),
                           dict(ADAPTERS[-1])]
        app.recon.state = "running"

        def sample_radios():
            shared = current["state"] == "active" and current["phase"] == "shared"
            pending = current["phase"] in ("preparing", "recovering", "restoring")
            return [dict(interface=adapter["interface"], bands=adapter["bands"], sweeps=12,
                         active_bands=(["5", "6"] if index < 2 else ["2.4"]) if shared else adapter["bands"],
                         active_policy="selected-bands" if shared and index < 2 else
                                       "shared-pending" if pending and index < 2 else "auto")
                    for index, adapter in enumerate(app.hw.adapters)]

        app.recon.radio_status = sample_radios
        app.recon._channel_priority_status = lambda: current
        page = screens.Hardware()
        app.push(page)
        page.top = next(i for i, row in enumerate(page.cards(app)) if row["title"] == "Channel priority")
        shot("shared-preparing")
        current.update(state="active", phase="shared")
        shot("shared-active")
        current.update(state="pending", phase="recovering", recovering_participant_count=1)
        shot("shared-reassigning")
        current.update(state="active", phase="shared", uncovered_channels=12, recovering_participant_count=0)
        shot("shared-degraded")
        current["uncovered_channels"] = 0
        current.update(state="failed", phase="restoring", ordinary_restored=False,
                       failure_phase="scan", failure_category="buffers")
        shot("shared-recovering")
        current.update(phase="ordinary", ordinary_restored=True)
        shot("shared-fallback")
    finally:
        while len(app.stack) > depth:
            app.pop()
        app.cfg.update(options)
        app.hw.adapters = adapters
        app.recon.state, app.recon.radio_status, app.recon._channel_priority_status = state, radio_status, priority_status


def shared_previews(root, out, theme="dark"):
    """Write native-size samples separately; never replace an existing picture."""
    written = []
    for profile, size in (("cardputer", None), *HATS):
        home = root / profile
        home.mkdir(parents=True, exist_ok=True)
        folder = out / "shared" / ("cardputer" if size is None else "diy-%d" % size)
        folder.mkdir(parents=True, exist_ok=True)
        app = build(home, None if size is None else Hat(profile, size), theme=theme)
        if size is not None:
            app.hw.battery = None

        def shot(name):
            picture = steady(app)
            path = folder / (name + ".png")
            with path.open("xb") as stream:
                picture.save(stream, format="PNG")
            written.append(path)

        try:
            shared_screens(app, shot)
        finally:
            app.shutdown()
    return written


def scout_status_pages(app, shot):
    """Sample status only: rendering these pages never calls the GPIO backend."""
    if not app.cardputer:
        return
    from quartermaster.nodes import scout_gpio as scout_backend
    from quartermaster.nodes.scout_gpio import Status
    from quartermaster.ui.node_screen import NodeMenu
    from quartermaster.ui.scout_gpio import LastCheck, ScoutGPIO, ScoutMenu

    def no_probe(**kwargs):
        raise AssertionError("Screen renders must never check physical GPIO")

    original_fix = app.gps.fix
    original_presence = getattr(app, "_scout_gpio_presence", None)
    original_check = getattr(app, "_scout_gpio_last_check", None)
    original_configured = scout_backend.configured
    depth = len(app.stack)
    try:
        # Explicit sample binding only. No sysfs or UART query is needed for these pictures.
        # Slow renders may outlive the UI cache; its refresh must keep the same sample setup.
        scout_backend.configured = lambda *, cardputer: cardputer is True
        app._scout_gpio_presence = (time.monotonic(), True)
        app._scout_gpio_last_check = None
        app.push(ScoutMenu())
        shot("scout-menu")
        app.pop()
        app.push(NodeMenu())
        shot("node-menu-scout")
        app.pop()
        app.push(screens.Nodes())
        shot("nodes-scout")
        page = ScoutGPIO(checker=no_probe, clock=lambda: 100.0)
        app.push(page)
        shot("scout-gpio-ready")
        page.status, page.checked_at = Status("1.1.0"), 100.0
        app._scout_gpio_last_check = LastCheck(page.status, "", 100.0)
        shot("scout-gpio-verified")
        app.gps.fix = dict(original_fix, valid=False, source="Cap / Grove UART")
        shot("scout-gpio-gps-acquiring")
        app.pop()
        app.gps.fix = original_fix
        shot("nodes-scout-verified")
        page = ScoutGPIO(checker=no_probe, clock=lambda: 100.0)
        page.error = "Scout GPIO link is not configured."
        app.push(page)
        shot("scout-gpio-unavailable")
    finally:
        scout_backend.configured = original_configured
        app.gps.fix = original_fix
        app._scout_gpio_presence = original_presence
        app._scout_gpio_last_check = original_check
        while len(app.stack) > depth:
            app.pop()


def scout_managed_pages(app, shot):
    """Rendered examples of the opt-in GPIO UI; never create a transport or radio worker."""
    if not app.cardputer:
        return
    from quartermaster.nodes import scout_gpio as scout_backend
    from quartermaster.nodes.scout_managed import FirmwareProfile
    from quartermaster.ui import scout_gpio
    from quartermaster.ui.scout_link import ScoutLink, ScoutLinkStatus

    manager, depth = app.nodes, len(app.stack)
    saved = {name: getattr(manager, name) for name in ("node", "known", "found", "hub")}
    profile = app._scout_profile
    presence = getattr(app, "_scout_gpio_presence", None)
    configured = scout_backend.configured
    recovery_required = scout_gpio.recovery_required
    sample = manager.node("aabbccddeeff")
    sample.update(name="Scout Cap", board="scout-c5", configured=True, connected=True, ready=True,
                  firmware="1.3.2-scout-gpio-exp.3", state="run", transport="scout-gpio-poll-v2",
                  top_port=True, wifi_band="5", ble=False, capabilities=["wifi24", "wifi5", "espnow", "gpio-flow2"],
                  networks=42, devices=0, sweeps=8, error="", in_use=True,
                  plan_channels=[36, 40, 44, 48], plan_bands=["5"],
                  transport_status={"sampled_at": time.monotonic(), "queued": 0, "capacity_refusals": 0,
                                    "abandoned": 0, "invalid": 0, "unplaced": 0, "rejected": 0, "reset_reason": 1})
    try:
        scout_backend.configured = lambda *, cardputer: cardputer is True
        app._scout_profile = FirmwareProfile("1.3.2-scout-gpio-exp.3", accepted=True, baudrate=38400,
                                            clock_rate_error_ppm=10000, allow_historical_placement=True)
        app._scout_gpio_presence = (time.monotonic(), True)
        app.push(ScoutLink())
        shot("scout-connect")
        app.pop()
        manager.node = lambda _: sample
        manager.known = lambda: [sample]
        manager.found = lambda: []
        manager.hub = lambda: None
        app.push(screens.Nodes())
        shot("scout-managed-nodes")
        app.push(screens.NodeDetail(sample["id"]))
        shot("scout-scanner")
        app.push(ScoutLinkStatus(sample["id"]))
        shot("scout-link")
        sample.update(connected=False, ready=False, state="disconnected")
        sample["transport_status"]["failure_reason"] = "write-timeout"
        scout_gpio.recovery_required = lambda *args, **kwargs: True
        shot("scout-interrupted")
        app.push(ScoutLink())
        shot("scout-recover")
    finally:
        scout_backend.configured = configured
        scout_gpio.recovery_required = recovery_required
        while len(app.stack) > depth:
            app.pop()
        for name, method in saved.items():
            setattr(manager, name, method)
        app._scout_profile, app._scout_gpio_presence = profile, presence


def plug_in_nodes(app, root):
    """One node in the settings that scans, and one just plugged in."""
    bus, nodes = app.bus, app.nodes
    ports = {"ttyACM0": ("303a:1001", "usb-Espressif_USB_JTAG_serial_debug_unit_DC:54:75:C8:A1:B2-if00"),
             "ttyACM1": ("303a:1001", "usb-Espressif_USB_JTAG_serial_debug_unit_48:CA:43:E9:1A:2B-if00")}
    _, dev, _ = usb_serial(root / "usb", ports)
    bus.add(dev / "ttyACM0", FakeNode(MAST, bus.clock, firmware="1.1.0"))
    bus.add(dev / "ttyACM1", FakeNode(SPARE, bus.clock, caps="wifi24+wifi5", board="stamp-c5", flash_mb=4,
                                      psram_mb=0))
    app.change("nodes", [{"id": MAST, "name": "Crow's nest", "ble": False, "led": "gpio,27,1"}])
    nodes.configure(app.cfg)
    nodes.scan()
    nodes.attach(app, lambda found, adapter: None)
    for _ in range(40):
        nodes.pump()
    mast = bus.devices[str(dev / "ttyACM0")]
    mast.networks, mast.sweeps = 1204, 37
    for _ in range(12):
        nodes.pump()


def flashing(app, shot):
    """The board just plugged in being flashed, then done and back as a node to add."""
    job = FlashJob(app.nodes, {"node": SPARE, "path": "/dev/ttyACM1", "native": True, "title": "Stamp-C5 1A2B",
                               "detail": "", "mode": "update", "configured": False}, "update")
    job.state = "writing"
    job.progress(611 * 1024, 1005216 + 8192)
    app.push(screens.Flashing(job))
    shot("flashing")
    job.state = "done"
    shot("flashed")
    app.pop()


def pair_wireless_nodes(app, root):
    """A hub plugged in, one wireless node just added through it and one more asking to join."""
    bus, nodes = app.bus, app.nodes
    _, dev, _ = usb_serial(root / "usb", {"ttyACM2": ("303a:1001", "")})
    airs = [FakeAir(BOW, bus.clock, board="stamp-c5", flash_mb=4, psram_mb=0), FakeAir(STERN, bus.clock)]
    airs[0].rssi, airs[1].rssi = -48, -63
    bus.add(dev / "ttyACM2", FakeHub(HUB, bus.clock, airs=airs))
    app.change("cluster_key", "3d6f0a9c8e7b5d4c2a1f0e9d8c7b6a59")
    app.change("nodes", app.cfg["nodes"] + [{"id": HUB, "name": "Hub", "ble": False, "hub": True}])
    nodes.configure(app.cfg)
    nodes.scan()
    for _ in range(20):
        nodes.pump()
    nodes.pair()
    app.push(screens.Pairing())
    for _ in range(30):
        nodes.pump()
    press(app, "ENTER")
    for _ in range(30):
        nodes.pump()
    press(app)


def old_logs(root):
    """A few earlier wardrives in different upload states."""
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    ledger = uploads.Ledger(root / "uploads.json")
    for days, rows, states in ((1, 1380, ("done", "done")), (2, 5210, ("done", "rejected")),
                               (4, 2903, ("done", "done")), (6, 860, ("done", "done")), (9, 4127, ("done", "done"))):
        epoch = NOW - days * 86400 - days * 1237
        writer = wigle.WigleWriter(wigle.new_log_path(logs, epoch), "13")
        for i in range(rows // 20):
            writer.write("WIFI", {"mac": "AA:BB:CC:%02X:%02X:01" % (i >> 8, i & 255), "name": "net %d" % i}, -60,
                         FIX, epoch + i)
        writer.close()
        for service, state in zip(("wigle", "wdgwars"), states):
            detail = "WDGWars refused the file (400): bad header" if state == "rejected" else "Sent"
            ledger.record(writer.path.name, service, uploads.Outcome(state, detail), epoch + 900)


def press(app, *names):
    app.keyboard.push(*names)
    while app.keyboard.queue:
        app.step(0)
    app.step(0)


def lit(at):
    return not (int(at * 2) % 2 or int(at * 3) % 2)


def steady(app):
    """The screen as a picture: no toast over it, every blinking mark lit, a wardrive 26 minutes old and a node mode
    on for 12 minutes and 34 seconds."""
    if isinstance(app.screen, screens.LogDetail):
        app.screen.load_counts(app)
        if app.screen.worker is not None:
            app.screen.worker.join(5)
            press(app)
    app.toast_until = 0
    while not (lit(time.monotonic()) and lit(time.monotonic() + 0.1)):
        time.sleep(0.005)
    if app.wardriving and not app.drive.waiting:
        app.drive._started = time.monotonic() - 1574
    for link in (app.biscuit, app.jcmk):
        if link.running:
            link.started = time.monotonic() - NODE_SECONDS
    return app.compose()


def heard(app):
    """The counts of the sample wardrive, set once its two Bluetooth devices are in."""
    deadline = time.monotonic() + 5
    while app.drive.tracker.summary()["ble"] < len(BLUETOOTH) and time.monotonic() < deadline:
        time.sleep(0.02)
    app.drive.tracker.counts["BLE"] = 187
    app.drive.rows = 1263


def hats(root):
    """The picture of both Waveshare HATs in docs/diy.md: the menu, a setting, a wardrive, the question that stops
    it and the Hardware screen. The 1.44 inch screen is on top at twice its size, the 1.3 inch one under it at its
    own size."""
    step, row = HAT_SLOT + HAT_GAP, HAT_SLOT + HAT_LABEL
    sheet = gfx.Canvas((len(HAT_TILES) * step, len(HATS) * row))
    sheet.rect((0, 0) + sheet.image.size, fill=HAT_GROUND)
    for line, (profile, size) in enumerate(HATS):
        home = root / profile
        home.mkdir(parents=True)
        app = build(home, Hat(profile, size))
        app.hw.battery = None
        tiles = [steady(app)]
        app.open("Settings")
        tiles.append(steady(app))
        app.home()
        press(app, "ENTER")
        heard(app)
        tiles.append(steady(app))
        press(app, "ENTER")
        tiles.append(steady(app))
        press(app, "ESC")
        app.stop_wardrive()
        app.home()
        app.open("Hardware")
        tiles.append(steady(app))
        app.shutdown()
        zoom = HAT_SLOT // size
        for column, (name, tile) in enumerate(zip(HAT_TILES, tiles)):
            sheet.image.paste(tile.resize((size * zoom, size * zoom), 0), (column * step, line * row))
            sheet.put((column * step + 1, line * row + HAT_SLOT + 1), "%s %d" % (name, size), gfx.font("ui", 9))
    return sheet.image


def diy(root):
    """Every picture of the DIY screens, as {size: {name: picture}}: the 1.44 inch screen at twice its size and the
    1.3 inch one at its own size."""
    pictures = {}
    for profile, size in HATS:
        home = root / profile
        old_logs(home)
        app = build(home, Hat(profile, size))
        app.hw.battery = None
        zoom = HAT_SLOT // size
        shots = pictures[size] = {}

        def shot(name):
            if name in DIY:
                shots[name] = steady(app).resize((size * zoom, size * zoom), 0)
        shot("menu")
        press(app, "ENTER")
        heard(app)
        shot("wardrive")
        press(app, "TAB")
        shot("actions")
        press(app, "ESC", "ENTER")
        shot("stop")
        press(app, "RIGHT")
        shot("stop-no-save")
        press(app, "ESC")
        flock(app)
        shot("alert")
        app.stop_wardrive()
        app.open("Hardware")
        app.screen.top = next(i for i, card in enumerate(app.screen.cards(app)) if card["tag"] == "GPS")
        shot("hardware")
        app.open("Settings")
        shot("settings")
        radio_assignment_screens(app, shot)
        coordinated_screens(app, shot)
        performance_screens(app, shot)
        app.open("Logs")
        shot("logs")
        stats_pages(app, shot, sign_in=False)
        app.open("Keys")
        shot("keys")
        press(app, "ENTER")
        shot("phone-setup")
        app.push(screens.HomeWifi())
        shot("home-wifi")
        app.pop()
        press(app, "ESC", "DOWN", "ENTER")
        app.keyboard.type("AID0f1e2d3c")
        press(app, "TAB", "RIGHT", "RIGHT", "RIGHT")
        shot("keyboard")
        app.open("Recon")
        press(app, "SPACE")
        flagged(app)
        press(app)
        shot("recon")
        app.stop_recon()
        plug_in_stick(app)
        fly(app, home, shot)
        sky(app, home, shot)
        listen(app, home, shot)
        app.home()
        app.push(screens.About())
        shot("about")
        node_modes(app, shot)
        plug_in_nodes(app, home)
        app.open("Node")
        press(app, "ENTER")
        shot("nodes")
        press(app, "DOWN", "ENTER")
        shot("node-detail")
        flashing(app, shot)
        pair_wireless_nodes(app, home)
        shot("pairing")
        app.shutdown()
    return pictures


def themes(root):
    """The same wardrive in every theme, as {theme: picture}."""
    pictures = {}
    try:
        for name in gfx.THEMES:
            home = root / ("theme-" + name)
            old_logs(home)
            app = build(home, theme=name)
            press(app, "W")
            heard(app)
            pictures[name] = steady(app).copy()
            app.shutdown()
    finally:
        gfx.set_theme("dark")
    return pictures


def flock(app):
    """A Flock camera heard on the wardrive, with its alert banner."""
    app.drive.watch._show({"time": NOW, "category": "flock", "label": drive_watch.LABELS["flock"],
                           "name": "Flock-3A1007", "address": "B4:1E:52:3A:10:07", "rssi": -71, "confidence": STRONG,
                           "evidence": "Flock Safety OUI", "transport": "wifi"}, False)


def node_modes(app, shot):
    """The Node menu, then both node modes: off, and running for a while."""
    app.open("Node")
    shot("node-menu")
    press(app, "DOWN", "DOWN", "ENTER")
    shot("biscuit")
    joined(app)
    shot("biscuit-node")
    app.biscuit.state, app.biscuit.live, app.biscuit.adapter = biscuit.OFF, {}, ""
    app.open("Node")
    press(app, "DOWN", "DOWN", "DOWN", "ENTER")
    shot("jcmk")
    link = app.jcmk
    link.state, link.adapter, link.started = jcmk.PAIRING, "wlan1", time.monotonic() - 9
    link.live = {"state": jcmk.PAIRING, "cores": [["30:ED:A0:5C:41:0B", -48], ["30:ED:A0:61:7F:22", -77]]}
    shot("jcmk-pairing")
    link.state, link.core, link.started = jcmk.SCANNING, "30:ed:a0:5c:41:0b", time.monotonic() - NODE_SECONDS
    link.live = {"state": jcmk.SCANNING, "core": "30:ED:A0:5C:41:0B", "heard": 96, "sent": 88, "updates": 263,
                 "queued": 4, "channel": 53}
    shot("jcmk-node")
    link.state, link.live, link.adapter, link.core = biscuit.OFF, {}, "", ""


def joined(app):
    """Biscuit node mode 12 minutes in, scanning 6 GHz for a Biscuit Pro."""
    link = app.biscuit
    link.state, link.adapter, link.started = biscuit.SCANNING, "wlan1", time.monotonic() - NODE_SECONDS
    link.live = {"state": biscuit.SCANNING, "name": "Biscuit Pro 4C1E", "heard": 148, "sent": 131, "updates": 412,
                 "queued": 17, "channel": 37}


def flagged(app):
    """Recon running for 12 minutes, with four devices flagged among the networks and Bluetooth devices heard."""
    r = app.recon
    r.started = time.monotonic() - 754

    def wifi(bssid, ssid, rssi, channel=6):
        return {"bssid": bssid, "ssid": ssid, "rssi": rssi, "channel": channel, "frequency": 2407 + channel * 5,
                "security": "WPA2", "band": "2.4"}
    for step in range(12):
        r.observe("wifi", wifi("B4:1E:52:3A:10:07", "Flock-3A1007", -74 + step * 2), now=NOW - 24 + step * 2)
    r.observe("wifi", wifi("00:25:DF:71:0C:2E", "", -63, 11), now=NOW - 4)
    r.observe("wifi", wifi("00:B4:63:19:AA:40", "Ring Setup 40", -81, 1), now=NOW - 9)
    r.observe("ble", {"address": "D1:22:33:44:55:66", "address_type": 1, "rssi": -69, "name": "", "uuids": [],
                      "manufacturer": {0x004C: bytes([0x12, 0x19]) + bytes(25)}, "service_data": {}}, now=NOW - 2)
    for i in range(31):
        r.observe("wifi", wifi("AA:BB:CC:00:10:%02X" % i, "net %d" % i, -70), now=NOW - 3)
    for i in range(18):
        r.observe("ble", {"address": "11:22:33:00:20:%02X" % i, "address_type": 1, "rssi": -80, "name": "",
                          "uuids": [], "manufacturer": {}, "service_data": {}}, now=NOW - 3)
    r.unseen_alerts = 1


FOX_LEVELS = (-88, -70, -62, -54, -46, -38, -29)
FOX_CLOSE = -15
# A walk that starts off to the south-west, heads north, turns east past the device and comes back to it.
FOX_WALK = (lambda n: 0.0000135 * min(n, 60) - 0.0000045 * max(0, n - 80) - 0.0009,
            lambda n: 0.0000045 * n + 0.0000080 * max(0, n - 60) - 0.0007)


def fox_hunt(app, shot):
    """A fox hunt of the Flock camera from Recon, walked from very cold to holy moly and right up to it, with its
    trail on the map, then lost."""
    if app.square:
        return
    clock = Clock(NOW)
    factory, app.fox_factory = app.fox_factory, lambda cfg, device: Fox(cfg, device, app.gps, clock)
    fix = app.gps.fix
    app.home()
    press(app, "R")
    app.screen.relist(app)
    press(app)
    app.screen.index = next(i for i, d in enumerate(app.screen.devices) if d["address"] == "B4:1E:52:3A:10:07")
    press(app, "H")
    shot("fox-hunt-listening")
    walk = 0
    for level, rssi in enumerate(FOX_LEVELS + (FOX_CLOSE,)):
        for step in range(14):
            walk += 1
            app.gps.fix = dict(fix, latitude=fix["latitude"] + FOX_WALK[0](walk),
                               longitude=fix["longitude"] + FOX_WALK[1](walk))
            app.fox.hear(rssi - 7 + step * 0.6 + step % 3 - 1, 0.25)
        clock.now = math.floor(clock.now) + 0.1
        shot("fox-hunt-%d" % level if level < len(FOX_LEVELS) else "fox-hunt-close")
    app.gps.fix = dict(fix, latitude=fix["latitude"] + FOX_WALK[0](72), longitude=fix["longitude"] + FOX_WALK[1](72))
    press(app, "M")
    shot("fox-hunt-map")
    press(app, "ESC")
    clock.advance(40)
    shot("fox-hunt-lost")
    press(app, "D")
    shot("fox-hunt-radios")
    press(app, "ESC", "ESC")
    app.gps.fix = fix
    app.fox_factory = factory


def listen_page(app, shot):
    """Listen in Radio, playing marine channel 16. No program is started for it: the picture is of the screen, with
    what a radio would tell it filled in by hand. Starts and ends on the Radio list."""
    from quartermaster.sdr import listen as radio
    from quartermaster.sdr import runner
    from quartermaster.ui import radio_screens
    absent = not hasattr(app.hw, "sdr")
    before, factory, told = getattr(app.hw, "sdr", None), app.stick_factory, app.cfg.get("listen_told")
    tool, app.sticks = app.sticks, None
    app.hw.sdr = [{"usb_id": "0bda:2838", "label": "RTLSDRBlog Blog V4", "port": "1-1.3"}]
    app.stick_factory = lambda: runner.Broker(which=lambda name: None, rest=0.0)
    app.cfg["listen_told"] = True
    app.screen.index = [entry[0] for entry in radio_screens.entries(app)].index("listen")
    press(app, "ENTER")
    screen = app.screen
    if isinstance(screen, radio_screens.RadioMenu):
        app.toast_until = 0             # this machine cannot play it: there is no screen to show
    else:
        deadline = time.monotonic() + 10
        while (screen.job is not None or app.sticks is not None and app.sticks.holder) and                 time.monotonic() < deadline:
            app.step(0.01)
        screen.preset(radio.band("marine", screen.country))
        screen.squelch, screen.failed = 3, ""
        screen.session = radio.Session(screen.want(app), screen.squelch, screen.volume)
        screen.session.view = radio.View(radio.PLAYING, screen.hz, screen.mode, 0.78, True, "auto", "", None)
        screen.job = runner.Stream(radio.NAME, lambda hold: "")
        screen.job.state = runner.RUNNING
        steady(app)
        shot("listen")
        screen.job = None
        press(app, "ESC")
    if app.sticks is not None:
        app.sticks.close()
    app.sticks, app.stick_factory = tool, factory
    app.cfg["listen_told"] = told
    app.cfg.update(listen_hz=0, listen_mode="wfm", listen_band="", listen_step=0, listen_squelch=0)
    app.screen.index = 0
    if absent:
        del app.hw.sdr
    else:
        app.hw.sdr = before
    steady(app)


def stick_page(app, shot):
    """Stick in Radio, after a check and a clock measurement of a healthy RTL-SDR Blog V4. Starts and ends on the
    Radio list, and leaves the stick as unplugged as it found it."""
    from quartermaster.sdr import check
    from quartermaster.system import sticks
    from quartermaster.ui import radio_screens
    absent = not hasattr(app.hw, "sdr")
    before = getattr(app.hw, "sdr", None)
    port = "1-1.3"
    app.hw.sdr = [{"usb_id": "0bda:2838", "label": "RTLSDRBlog Blog V4", "port": port}]
    app.screen.index = [entry[0] for entry in radio_screens.entries(app)].index("stick")
    press(app, "ENTER")
    screen = app.screen
    screen.stick(app)
    screen.facts = {port: sticks.Stick(port, "0bda:2838", "RTLSDRBlog", "Blog V4", "00000001", "")}
    screen.checks[port] = (check.OK, "Good. No samples lost in 5 s.", "Rafael Micro R828D, 29 gains to 49.6 dB")
    screen.clocks[port] = (check.OK, "The stick runs +1 ppm off.", 1)
    shot("stick")
    press(app, "ESC")
    app.screen.index = 0
    if absent:
        del app.hw.sdr
    else:
        app.hw.sdr = before
    steady(app)


def plug_in_stick(app):
    """An RTL-SDR stick plugged in, with rtl_adsb installed."""
    app.hw.sdr = [{"usb_id": "0bda:2838", "label": "RTL2838UHIDIR", "port": "1-1.3"}]
    app.hw.decoder = "/usr/bin/rtl_adsb"


def wait(app, root, shot):
    """A wardrive started before the GPS has a fix, and stopped before it gets one."""
    factory = app.wardrive_factory
    app.wardrive_factory = lambda c, g: Wardrive(c, g, root=root, adapters=ADAPTERS, ble=Ble(BLUETOOTH), fleet=Fleet,
                                                 guard=_guard, clock=lambda: NOW)
    app.gps.fix = {"valid": False, "source": "CP210x USB GPS (/dev/ttyUSB0)", "satellites": 3, "status": "no_fix",
                   "age_seconds": 0.4}
    press(app, "W")
    shot("wardrive-waiting")
    app.stop_wardrive()
    shot("summary-no-fix")
    app.gps.fix = FIX
    app.wardrive_factory = factory
    app.home()


def fly(app, root, shot):
    """A wardrive with aircraft on and an RTL-SDR stick plugged in."""
    ticks = iter(range(NOW + 7200, NOW + 10 ** 7, 3))
    app.change("nodes", [])
    app.nodes.configure(app.cfg)
    app.cfg["adsb"] = True
    plug_in_stick(app)
    app.wardrive_factory = lambda c, g: Wardrive(c, g, root=root, adapters=ADAPTERS, ble=Ble(BLUETOOTH), fleet=Fleet,
                                                 guard=_guard, clock=lambda: next(ticks), receiver=Aircraft)
    app.home()
    press(app, "W")
    app.drive.tracker.counts["BLE"] = 187
    app.drive.rows = 1263
    shot("wardrive-aircraft")
    app.open("Hardware")
    cards = app.screen.cards(app)
    app.screen.top = next(i for i, card in enumerate(cards) if card["tag"] == "SDR")
    app.screen.offset = max(0, app.screen.top - 2)
    shot("hardware-aircraft")
    app.stop_wardrive()
    app.screen.s.update(ble=187, elapsed=1574)
    shot("summary-aircraft")


def sky(app, root, shot):
    """The aircraft viewer without a wardrive: six aircraft heard, one of them on its way in, and a capture."""
    heard, fake = [0.0], FakeRtlAdsb()
    app.viewer_factory = lambda: skyview.Viewer(
        root, app.gps, launcher=fake, which=lambda name: "/usr/bin/rtl_adsb" if name == "rtl_adsb" else None,
        dongles=lambda: app.hw.sdr, feeds=(), out=root / "view", cpus=lambda: 1, kill=fake.kill,
        tools=lambda name: None, clock=lambda: NOW + 9000 + heard[0], mono=lambda: heard[0], threads=False,
        diy=bool(app.square))
    app.open("Hardware")
    press(app, "A")
    viewer = app.sky
    viewer.step()
    east = 111.32 * math.cos(math.radians(FIX["latitude"]))

    def said(step):
        lines, left = [], (SKY_STEPS - step) * SKY_STEP
        for code, flight, x, y, feet, knots, track, rate, squawk, category, every in SKY:
            if step % every and step != SKY_STEPS:
                continue
            back = knots * 1.852 / 3600 * left
            x, y = x - back * math.sin(math.radians(track)), y - back * math.cos(math.radians(track))
            lines += frames_for(plane(code, FIX["latitude"] + y / 110.57, FIX["longitude"] + x / east, flight=flight,
                                      alt_baro=int(feet - rate * left / 60) // 25 * 25, gs=knots, track=track,
                                      squawk=squawk, category=category))
            lines.append(b"*" + adsb_frame(int(code, 16), velocity_me(knots, track, rate)).hex().encode() + b";\r\n")
        if step in (2, 10, 22):
            lines += frames_for(plane("e48c20", flight="KRAKEN7", alt_baro=31000, gs=440.0, track=95.0,
                                      squawk="5310"))
        return lines

    for step in range(SKY_STEPS + 1):
        heard[0] = step * SKY_STEP
        viewer.take(said(step), heard[0])
        viewer.step()
    heard[0] += 2
    press(app, "DOWN")
    shot("aircraft")
    press(app, "ENTER")
    shot("aircraft-detail")
    press(app, "ENTER")
    shot("aircraft-route")
    press(app, "ESC", "ESC", "S")
    heard[0] += SKY_STEP
    viewer.take(said(SKY_STEPS), heard[0])
    viewer.step()
    press(app, "S", "L")
    shot("aircraft-captures")
    press(app, "U")
    shot("logs-aircraft")
    app.home()
    fake.close()


def deep_scan(app, root, shot):
    """A wardrive with Deep scan on: a second USB adapter listens in monitor mode."""
    ticks = iter(range(NOW + 21600, NOW + 10 ** 7, 3))
    adapters = [dict(ADAPTERS[0]), dict(ADAPTERS[0], interface="wlan2", phy="phy2", label="MT7921AU (AC1200)"),
                dict(ADAPTERS[2])]
    app.cfg.update(deep_scan=True, radio_tuning=True)
    app.wardrive_factory = lambda c, g: Wardrive(c, g, root=root, adapters=adapters, ble=Ble(BLUETOOTH), fleet=Fleet,
                                                 guard=_guard, clock=lambda: next(ticks), deep=Listening)
    shown = app.hw.adapters
    app.hw.adapters = [adapters[0], dict(adapters[1], interface="qmmon0"), adapters[2]]
    app.home()
    press(app, "W")
    app.drive.tracker.counts["BLE"] = 187
    app.drive.rows = 1263
    shot("wardrive-deep")
    app.open("Hardware")
    shot("hardware-deep")
    app.stop_wardrive()
    app.hw.adapters = shown
    app.cfg.update(deep_scan=False, radio_tuning=False)
    app.home()


def listen(app, root, shot):
    """A wardrive with a Cap LoRa-1262 fitted, aircraft on as well."""
    ticks = iter(range(NOW + 14400, NOW + 10 ** 7, 3))
    app.cap = FakeCap()
    app.wardrive_factory = lambda c, g: Wardrive(c, g, root=root, adapters=ADAPTERS, ble=Ble(BLUETOOTH), fleet=Fleet,
                                                 guard=_guard, clock=lambda: next(ticks), receiver=Aircraft,
                                                 cap=app.cap, listener=MeshNodes)
    app.home()
    press(app, "W")
    app.drive.tracker.counts["BLE"] = 187
    app.drive.rows = 1263
    shot("wardrive-mesh")
    app.open("Hardware")
    cards = app.screen.cards(app)
    app.screen.top = next((i for i, card in enumerate(cards) if card["tag"] == "LORA"), 0)
    app.screen.offset = max(0, app.screen.top - 2)
    shot("hardware-mesh")
    app.stop_wardrive()
    app.screen.s.update(ble=187, elapsed=1574)
    shot("summary-mesh")
    app.uploader.run_pass()
    app.stale()
    press(app, "ESC", "L")
    files = app.log_files()
    app.screen.index = next(i for i, entry in enumerate(files) if entry.get("mesh"))
    press(app)
    shot("logs-mesh")
    press(app, "ENTER")
    shot("log-detail-mesh")
    app.push(screens.Logs("mesh"))
    shot("logs-mesh-filter")


def performance_screens(app, shot):
    """Deterministic new screens; no real process memory or fault counts in pictures."""
    from quartermaster.system import diagnostics
    from quartermaster.system.language import message as ui_message
    from quartermaster.ui.screens.performance import Diagnostics, DrivePerformance
    settings = app.screen
    index, top = settings.index, settings.top
    settings.index = next(i for i, item in enumerate(settings.items) if item[0] == "deep_scan")
    shot("settings-monitor")
    press(app, "ENTER")
    app.screen.index = next(i for i, item in enumerate(app.screen.options) if item[0] == "debug")
    shot("settings-monitor-debug")
    app.pop()
    settings.index = next(i for i, item in enumerate(settings.items) if item[0] == "log_without_fix")
    shot("settings-no-gps")
    press(app, "ENTER")
    shot("settings-no-gps-options")
    app.pop()
    settings.index, settings.top = index, top
    found = {"schema": 1, "seconds": 1800, "gps_missing_seconds": 8, "gps_longest_gap_seconds": 5,
             "gps_losses": 1, "save_seconds": .18, "sync_max_seconds": .04, "radios": [
                 {"name": "Radio 1", "driver": "mt7921u", "usb_id": "0e8d:7961", "observations": 12840,
                  "new": 1840, "with_fix": 12800, "without_fix": 40, "sweeps": 180, "sweep_seconds": 1620,
                  "scan_errors": 0, "processing_seconds": 2.4}]}
    screen = DrivePerformance(app.root / "logs" / "sample.wigle.csv")
    screen.found = found
    app.push(screen)
    shot("performance")
    app.pop()
    collect = diagnostics.collect
    diagnostics.collect = lambda *args, **kwargs: {"version": __version__, "peak_process_mib": 64.0,
        "error_counts": {}, "drive": found,
        "audio": {"pending": 2, "played": 24, "coalesced": 0, "expired": 0, "failures": 0}}
    try:
        app.push(Diagnostics())
        shot("diagnostics")
        canvas = gfx.Canvas()
        if app.square:
            lines = []
            for label, value, *_ in app.screen.rows(app):
                line = "%s: %s" % (label, value) if label else str(value)
                lines += canvas.wrap(line, app.square.size - 10, app.square.small)
            offset = lines.index(str(ui_message("Alert audio")))
        else:
            rows = app.screen.layout(canvas, app)
            offset = next(i for i, row in enumerate(rows) if row[1] == str(ui_message("Alert audio")))
        app.screen.top = app.screen.index = offset
        shot("diagnostics-audio")
        app.pop()
    finally:
        diagnostics.collect = collect


def main():
    tones.find_player = lambda: None
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "screenshots"))
    parser.add_argument("--scale", type=int, default=1)
    parser.add_argument("--gif", action="store_true", help="also write the boot animation as boot.gif")
    parser.add_argument("--hats", action="store_true",
                        help="also write both Waveshare HAT screens as waveshare-preview.png")
    parser.add_argument("--diy", action="store_true",
                        help="write only the pictures of the DIY screens, in diy/128 and diy/240 under --out")
    parser.add_argument("--shared", action="store_true",
                        help="write separate native-size shared-channel samples for Cardputer and both DIY displays")
    parser.add_argument("--theme", default="dark", choices=sorted(gfx.THEMES), help="the theme the screens are in")
    args = parser.parse_args()
    if args.shared and (args.diy or args.hats or args.gif):
        parser.error("--shared must be used separately from --diy, --hats and --gif")
    if (args.diy or args.shared) and not features.check("raqm"):
        sys.exit(NO_RAQM + " Install libraqm0 and libfribidi0 first.")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="quartermaster-shots-"))
    scale = args.scale
    if args.shared:
        os.environ["TZ"] = "UTC"
        time.tzset()
        written = shared_previews(root, out, args.theme)
        print("%d native-size shared-channel pictures in %s" % (len(written), out / "shared"))
        return
    if args.diy:
        os.environ["TZ"] = "UTC"
        time.tzset()
        pictures = diy(root)
        for size, shots in pictures.items():
            folder = out / "diy" / str(size)
            folder.mkdir(parents=True, exist_ok=True)
            for name, picture in shots.items():
                picture.save(folder / (name + ".png"))
        print("%d DIY pictures in %s" % (sum(map(len, pictures.values())), out / "diy"))
        return

    def save(image, name):
        image.resize((image.width * scale, image.height * scale), 0).save(out / (name + ".png"))

    for name, t in (("boot-1", 0.2), ("boot-2", 0.45), ("boot-3", 0.62), ("boot-4", 1.0)):
        save(splash.frame(t), name)
    if args.gif:
        count = int(splash.SECONDS * 15)
        frames = [splash.frame(i / count).resize((320 * scale, 170 * scale), 0) for i in range(count + 1)]
        frames[0].save(out / "boot.gif", save_all=True, append_images=frames[1:], loop=0, optimize=True,
                       duration=[66] * count + [int(splash.HOLD * 1000) + 1200])

    old_logs(root)
    app = build(root, theme=args.theme)

    def shot(name):
        save(steady(app), name)

    tour(app, root, shot)
    app.shutdown()
    for name, picture in themes(root).items():
        save(picture, "theme-" + name)
    if args.hats:
        hats(root / "hats").save(out / "waveshare-preview.png")
    print("%d screenshots in %s" % (len(list(out.glob("*.png"))), out))


def tour(app, root, shot):
    """Every screen of the screenshots in turn, with shot(name) called while each one is open."""
    shot("home")
    wait(app, root, shot)
    press(app, "W")
    heard(app)
    shot("wardrive")
    flock(app)
    shot("wardrive-alert")
    app.cfg["alert_place"] = "top"
    shot("wardrive-alert-top")
    app.cfg["alert_place"] = "bottom"
    press(app, "A")
    shot("drive-alerts")
    press(app, "ESC")
    press(app, "ENTER")
    shot("confirm")
    press(app, "ENTER")
    app.screen.s.update(ble=187, elapsed=1574)
    shot("summary")
    app.uploader.run_pass()
    app.stale()
    press(app, "ESC", "L")
    shot("logs")
    press(app, "ENTER")
    shot("log-detail")
    press(app, "R")
    report = app.screen
    report.notice(app)
    if report.worker is not None:
        report.worker.join(10)
    press(app)
    shot("report")
    for name in ("report-security", "report-signal", "report-drive", "report-findings"):
        press(app, "RIGHT")
        shot(name)
    press(app, "ESC", "ESC", "S")
    shot("uploads")
    press(app, "ESC", "ESC", "A")
    shot("radio")
    lora_pages(app, shot)
    spectrum_pages(app, shot)
    listen_page(app, shot)
    stick_page(app, shot)
    stats_pages(app, shot)
    press(app, "S", "UP", "UP")
    shot("settings-keys")
    press(app, "ENTER", "DOWN", "T")
    deadline = time.monotonic() + 5
    while app.tests.get("wigle", ("busy",))[0] == "busy" and time.monotonic() < deadline:
        time.sleep(0.01)
    press(app)
    shot("keys")
    press(app, "DOWN", "DOWN", "DOWN", "ENTER")
    app.keyboard.type("wdk_live_8f3a61c0")
    press(app)
    shot("key-entry")
    press(app, "TAB", "RIGHT")
    shot("symbols")
    press(app, "ESC", "ESC", "UP", "UP", "UP", "UP", "ENTER")
    shot("phone-setup")
    press(app, "ESC", "ESC", "ESC", "H")
    shot("hardware")
    radio_assignment_screens(app, shot)
    coordinated_screens(app, shot)
    press(app, "ESC", "S")
    shot("settings")
    performance_screens(app, shot)
    from quartermaster.system.topboard import TopBoard
    from quartermaster.ui.screens.topboard import TopBoardStatus
    previous_board = app.top_board
    previous_choice = app.cfg.get("top_board", "standard")
    previous_module = app.cfg.get("top_module", "none")
    sample_switch, sample_power = root / "sample-top-route", root / "sample-top-power"
    sample_switch.write_text("0")
    sample_power.write_text("0")
    app.top_board = TopBoard("babelfin", switch=sample_switch, supply=sample_power)
    app.cfg["top_board"] = "babelfin"
    app.cfg["top_module"] = "none"
    app.push(TopBoardStatus())
    shot("top-board")
    app.cfg["top_board"] = "standard"
    shot("top-board-pending")
    app.top_board.error = "Cannot select GPIO routing"
    sample_switch.write_text("255")
    shot("top-board-error")
    app.top_board = TopBoard("babelfin", module="c5-node", switch=sample_switch, supply=sample_power)
    sample_switch.write_text("0")
    app.cfg.update(top_board="babelfin", top_module="c5-node")
    shot("top-board-node")
    app.top_board = TopBoard("palpack", switch=sample_switch, supply=sample_power)
    app.cfg["top_board"] = "palpack"
    shot("top-board-palpack")
    app.pop()
    app.top_board = previous_board
    app.cfg["top_board"] = previous_choice
    app.cfg["top_module"] = previous_module
    scout_status_pages(app, shot)
    scout_managed_pages(app, shot)
    press(app, "ENTER")
    shot("picker")
    press(app, "ESC")
    app.push(screens.HomeWifi())
    shot("home-wifi")
    app.pop()
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "ignore")
    press(app, "ENTER")
    shot("ignore-list")
    press(app, "ESC")
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "drive_alerts")
    press(app)
    shot("settings-alerts")
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "drive_alert_types")
    press(app, "ENTER")
    shot("alert-types")
    press(app, "ESC")
    plug_in_nodes(app, root)
    app.home()
    press(app, "N", "ENTER")
    shot("nodes")
    press(app, "DOWN", "ENTER")
    shot("node-detail")
    flashing(app, shot)
    pair_wireless_nodes(app, root)
    shot("pairing")
    app.pop()
    app.push(screens.NodeDetail(HUB))
    shot("node-hub")
    app.screen.index = next(i for i, item in enumerate(app.screen.actions(app.screen.node(app)))
                            if item[0] == "hub")
    press(app, "ENTER")
    shot("node-role")
    press(app, "ESC")
    app.pop()
    app.nodes.detach(app)
    for device in app.bus.devices.values():
        device.unplug()
    app.nodes.pump()
    app.home()
    press(app, "S")
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "theme")
    press(app)
    shot("settings-theme")
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "about")
    press(app, "ENTER")
    shot("about")
    press(app, "T")
    shot("tips")
    app.home()
    node_modes(app, shot)
    app.home()
    press(app, "R")
    shot("recon-ready")
    press(app, "T")
    shot("watch-list")
    press(app, "ESC", "SPACE")
    flagged(app)
    press(app)
    shot("recon")
    press(app, "ENTER")
    shot("recon-detail")
    press(app, "T")
    shot("recon-finder")
    app.recon.alerts[0]["time"] = NOW
    app.recon.unseen_alerts = 1
    press(app, "ESC", "ESC", "ESC")
    shot("recon-alert")
    fox_hunt(app, shot)
    app.stop_recon()
    fly(app, root, shot)
    sky(app, root, shot)
    deep_scan(app, root, shot)
    listen(app, root, shot)


if __name__ == "__main__":
    main()
