import errno
import json
import socket
import struct
import threading
import time

import pytest
from PIL import Image

from quartermaster.nodes import biscuit
from quartermaster.radio import helper_client
from quartermaster.system import config
from quartermaster.ui import biscuit_screen, gfx, icons, node_screen, screens
from quartermaster.ui.app import NODE_ON, NODE_ON_SHORT
from tests import test_pi_words, test_radiod
from tests.test_pi_words import act, look, said
from tests.test_radiod import ask, radiod, session
from tests.test_ui import make_app, placed, press, screen_text

device = test_pi_words.device
radios = test_radiod.radios

PAGER = bytes.fromhex("00c0ca000002")
BISCUIT = bytes.fromhex("24ec4a0000b1")
OTHER = bytes.fromhex("24ec4a0000c2")
NET6 = bytes.fromhex("aa0000000006")
NET24 = bytes.fromhex("aa0000000024")


def radiotap(mhz, rssi):
    return struct.pack("<BBHI", 0, 0, 13, 1 << 3 | 1 << 5) + struct.pack("<HHb", mhz, 0, rssi)


def beacon(bssid, ssid, akm=8, he_channel=None):
    head = struct.pack("<HH6s6s6sH", 0x0080, 0, b"\xff" * 6, bssid, bssid, 0) + b"\0" * 8
    head += struct.pack("<HH", 100, 0x0011)
    rsn = struct.pack("<H", 1) + b"\x00\x0f\xac\x04" + struct.pack("<H", 1) + b"\x00\x0f\xac\x04" + \
        struct.pack("<H", 1) + b"\x00\x0f\xac" + bytes([akm]) + b"\0\0"
    out = head + bytes([0, len(ssid)]) + ssid + bytes([48, len(rsn)]) + rsn
    if he_channel:
        he = bytes([36]) + (1 << 17).to_bytes(3, "little") + b"\0\0\0" + bytes([he_channel, 0, 0, 0, 0])
        out += bytes([255, len(he)]) + he
    return out


class FakeBiscuit:
    def __init__(self, reply=b"wdbatch=1 nodecfg=1 ap6=1", mac=BISCUIT):
        self.reply, self.mac = reply, mac
        self.firmware, self.texts, self.acks, self.records = [], [], [], []
        self.assigned = False
        self.seq = 0

    def heard(self, dst, payload, out):
        if payload[4] == radiod.WARDRIVE_BATCH:
            if dst == self.mac:
                body, at = payload[8:], 0
                for _ in range(payload[7]):
                    size = body[at + 10]
                    self.records.append(body[at:at + 11 + size])
                    at += 11 + size
            return
        kind, counter, text = radiod.read_enow(payload)
        if kind == radiod.CORE_REQUEST and dst == radiod.BROADCAST:
            out.append(self.say(radiod.enow(radiod.CORE_REPLY, 0, self.reply)))
        if dst != self.mac:
            return
        if kind == radiod.FW_VERSION:
            self.firmware.append(text)
            if not self.assigned:
                self.assigned = True
                out.append(self.say(radiod.enow(radiod.ROLE_ASSIGN, 0, b"\x01TOKN")))
        elif kind == radiod.NODE_TEXT:
            self.texts.append(text)
        elif kind == radiod.ROLE_ACK:
            self.acks.append((counter, text))

    def say(self, payload, seq=None):
        self.seq += 1
        return radiotap(2437, -40) + radiod.espnow_frame(PAGER, self.mac, self.seq if seq is None else seq, payload,
                                                         nonce=b"1234")


class FakeRadio:
    def __init__(self, biscuits, limit=30.0):
        self.mac = PAGER
        self.biscuits, self.limit = biscuits, limit
        self.now, self.freq = 0.0, None
        self.tuned, self.sent, self.queue = [], [], []
        self.node = None
        self.closed = False

    def clock(self):
        return self.now

    def tune(self, freq):
        self.freq = freq
        self.tuned.append(freq)

    def send(self, dst, payload):
        self.sent.append((dst, payload, self.freq))
        if self.freq == 2437:
            for one in self.biscuits:
                one.heard(dst, payload, self.queue)
        return True

    def recv(self, timeout):
        self.now += max(timeout, 0.01)
        if self.node is not None and self.now > self.limit:
            self.node.stop()
        if self.freq == 2437:
            out, self.queue = self.queue, []
            return out + [radiotap(2437, -50) + beacon(NET24, b"two-four")]
        if self.freq == 5975:
            return [radiotap(5975, -60) + beacon(NET6, b"six-gig")]
        return []

    def close(self):
        self.closed = True


def run_node(biscuits, limit=30.0, channels=None):
    radio = FakeRadio(biscuits, limit)
    reports = []
    node = radiod.BiscuitNode(radio.tune, radio, lambda kind, body: reports.append((kind, body)),
                              channels or set(radiod.ALL_6GHZ),
                              clock=radio.clock)
    radio.node = node
    node.run()
    return node, radio, reports


def test_frames_and_messages_round_trip():
    payload = radiod.enow(radiod.NODE_HEARTBEAT, 7, b"hi")
    assert len(payload) == 212 and radiod.read_enow(payload) == (radiod.NODE_HEARTBEAT, 7, b"hi")
    frame = radiod.espnow_frame(BISCUIT, PAGER, 5, payload, nonce=b"abcd")
    assert radiod.read_espnow(frame) == (BISCUIT, PAGER, payload)
    assert radiod.read_espnow(frame[:30]) is None
    with pytest.raises(ValueError):
        radiod.espnow_frame(BISCUIT, PAGER, 1, b"x" * 251)
    records = [(bytes([i]) * 6, radiod.ap6_record(bytes([i]) * 6, 37, -70, 4, b"x" * 32)) for i in range(20)]
    seq, packed = radiod.wardrive_batches(254, records)
    assert all(len(body) <= 250 for body, _ in packed) and sum(len(ids) for _, ids in packed) == 20
    assert seq == (254 + len(packed)) & 0xFF


def test_the_node_joins_the_biscuit_that_answers_with_no_pairing_on_the_node():
    good = FakeBiscuit(b"wdbatch=1 ap6=1 name=Pro", OTHER)
    node, radio, reports = run_node([FakeBiscuit(b"wdbatch=1 encrypt=1"), good], limit=6)
    assert node.core == OTHER and good.firmware[0] == b"Pager:v1.1.0"
    assert radio.sent[0][0] == radiod.BROADCAST and radiod.read_enow(radio.sent[0][1])[0] == radiod.CORE_REQUEST
    final = [body for kind, body in reports if kind == "status"][-1]
    assert final["biscuit"] == "24:EC:4A:00:00:C2" and final["name"] == "Pro"


def test_the_pager_name_is_sent_again_so_the_biscuit_keeps_it():
    fake = FakeBiscuit()
    node, _, _ = run_node([fake], limit=70)
    assert len(fake.firmware) >= 5 and set(fake.firmware) == {b"Pager:v1.1.0"}
    before = len(fake.firmware)
    node.handle(BISCUIT, radiod.ROLE_ASSIGN, 0, b"\x01TOKN")
    node.check_in(node.clock())
    assert len(fake.firmware) == before + 1


def test_a_repeated_frame_is_handled_once():
    fake = FakeBiscuit()
    node, radio, _ = run_node([fake], limit=1)
    acks = len(fake.acks)
    again = fake.say(radiod.enow(radiod.ROLE_ASSIGN, 0, b"\x01TOKN"), seq=900)
    node.frame(again)
    node.frame(again)
    assert len([p for d, p, _ in radio.sent if p[4] == radiod.ROLE_ACK]) == acks + 1


def test_the_node_reports_as_a_pager_then_scans_6ghz_only_for_its_own_biscuit():
    fake = FakeBiscuit()
    node, radio, reports = run_node([fake, FakeBiscuit(mac=OTHER)])
    assert node.core == BISCUIT and node.state == "scanning"
    assert fake.firmware[0] == b"Pager:v1.1.0" and fake.texts == []
    assert {p[4] for _, p, _ in radio.sent} <= {radiod.CORE_REQUEST, radiod.NODE_HEARTBEAT, radiod.FW_VERSION,
                                                radiod.ROLE_ACK, radiod.WARDRIVE_BATCH}
    assert fake.acks[0] == (1, b"TOKN")
    assert set(radio.tuned) - {2437} and all(f == 2437 or 5955 <= f <= 7115 for f in radio.tuned)
    assert all(freq == 2437 and dst in (BISCUIT, radiod.BROADCAST) for dst, _, freq in radio.sent)
    sent = [r[1:7] for r in fake.records]
    assert set(sent) == {NET6} and 1 < len(sent) <= 30 / radiod.RESEND_SECONDS + 1
    record = fake.records[0]
    assert record[0] == radiod.AP6_RECORD and record[7] == 5 and struct.unpack("b", record[8:9])[0] == -60
    assert record[9] == 4 and record[11:] == b"six-gig"
    final = [body for kind, body in reports if kind == "status"][-1]
    assert final["final"] and final["sent"] == 1 and final["heard"] == 1


class FlakyRadio(FakeRadio):
    """Every 7th return to channel 6 fails as a busy USB adapter does, leaving the radio on its 6 GHz channel."""

    def __init__(self, biscuits, limit=60.0):
        super().__init__(biscuits, limit)
        self.homes = 0

    def tune(self, freq):
        if freq == 2437:
            self.homes += 1
            if self.homes % 7 == 0:
                raise OSError(16, "Device or resource busy")
        super().tune(freq)


def test_the_node_sends_only_on_channel_6_even_when_a_return_there_fails():
    biscuit = FakeBiscuit()
    radio = FlakyRadio([biscuit])
    node = radiod.BiscuitNode(radio.tune, radio, lambda kind, body: None, set(radiod.ALL_6GHZ), clock=radio.clock)
    radio.node = node
    node.run()
    assert node.tune_failures and node.state == "scanning" and biscuit.records
    assert {freq for _, _, freq in radio.sent} == {2437}
    assert node.sent == len(biscuit.records)
    sends = len(radio.sent)
    node.tune(6135)
    node.frame(radiotap(6135, -40) + radiod.espnow_frame(PAGER, BISCUIT, 9, radiod.enow(radiod.CONFIG_UPDATE),
                                                         nonce=b"1234"))
    assert len(radio.sent) == sends


class Told(FakeRadio):
    """The fake radio, with the Biscuit saying more at set times: [(seconds, kind)]."""

    def __init__(self, biscuits, limit, later):
        super().__init__(biscuits, limit)
        self.later = list(later)

    def recv(self, timeout):
        if self.later and self.now >= self.later[0][0] and self.freq == 2437:
            self.queue.append(self.biscuits[0].say(radiod.enow(self.later.pop(0)[1], 0, b"\x01TOKN")))
        return super().recv(timeout)


def test_the_6ghz_channel_is_reported_while_the_node_scans_and_not_once_the_biscuit_stops_it_or_lets_it_go():
    radio = Told([FakeBiscuit()], 50.0, [(15.0, radiod.STOP_SCAN), (25.0, radiod.ROLE_ASSIGN), (40.0, radiod.RELEASE)])
    reports = []
    node = radiod.BiscuitNode(radio.tune, radio, lambda kind, body: reports.append((kind, body)),
                              set(radiod.ALL_6GHZ), clock=radio.clock)
    radio.node = node
    node.run()
    assert not radio.later
    states = [(body["state"], body["channel"]) for kind, body in reports if kind == "status" and not body["final"]]
    scanning = [channel for state, channel in states if state == "scanning"]
    assert len(scanning) > 15 and all(channel in radiod.ALL_6GHZ for channel in scanning)
    assert len(set(scanning)) > 5
    assert all(channel is None for state, channel in states if state != "scanning")
    assert [state for state, _ in states].count("joined") > 15 and "searching" in [state for state, _ in states]


class Pulled(FakeRadio):
    """The adapter is pulled out at the first 6 GHz channel change after `at` seconds: from then on each channel
    change fails after a moment, as iw does, and the node's socket says the network is down."""

    def __init__(self, biscuits, at):
        super().__init__(biscuits, at + 30)
        self.at, self.down, self.tries = at, False, 0

    def tune(self, freq):
        self.down = self.down or self.now >= self.at and freq != 2437
        if self.down:
            self.tries += 1
            self.now += 0.03
            raise radiod.Refused("channel change failed: No such device (-19)")
        super().tune(freq)

    def recv(self, timeout):
        if self.down:
            raise OSError(errno.ENETDOWN, "Network is down")
        return super().recv(timeout)


def test_an_adapter_pulled_out_mid_sweep_ends_the_node_at_once_without_trying_every_channel():
    radio = Pulled([FakeBiscuit()], 10.0)
    reports = []
    node = radiod.BiscuitNode(radio.tune, radio, lambda kind, body: reports.append((kind, body)),
                              set(radiod.ALL_6GHZ), clock=radio.clock)
    radio.node = node
    node.run()
    assert reports[-1] == ("error", {"error": "OSError: [Errno 100] Network is down"})
    assert radio.tries == 1 and radio.closed
    link = biscuit.BiscuitLink(connect=None)
    link._message(dict(reports[-1][1], kind="error"))
    assert link.error == biscuit.GONE


def test_a_secure_biscuit_and_old_firmware_get_no_scan():
    node, radio, _ = run_node([FakeBiscuit(b"wdbatch=1 encrypt=1")], limit=3)
    assert node.core is None and node.state == "secure"
    old = FakeBiscuit(b"wdbatch=1")
    node, radio, _ = run_node([old], limit=6)
    assert node.state == "old" and set(radio.tuned) == {2437} and old.records == []


def test_6ghz_beacons_are_read_with_their_channel_and_security():
    assert radiod.six_ghz_network(beacon(NET6, b"a"), -60, 5975)[1:4] == (5, -60, 4)
    assert radiod.six_ghz_network(beacon(NET6, b"a", he_channel=37), -60, 5975)[1] == 37
    assert radiod.six_ghz_network(beacon(NET6, b"a", akm=18), -60, 6135)[3] == 0x0D
    assert radiod.six_ghz_network(beacon(NET6, b"a", akm=1), -60, 6135)[3] == 0x06
    assert radiod.six_ghz_network(beacon(NET6, b"a", akm=12), -60, 6135)[3] == 0x07
    assert radiod.six_ghz_network(beacon(NET6, b"a"), -60, 2437) is None
    assert radiod.six_ghz_network(beacon(NET6, b"a")[:30], -60, 5975) is None


def bpf(code, packet):
    a = x = pc = 0
    while True:
        op, jt, jf, k = code[pc]
        pc += 1
        if op == 0x30:
            a = packet[k]
        elif op == 0x50:
            a = packet[x + k]
        elif op == 0x64:
            a = (a << k) & 0xFFFFFFFF
        elif op == 0x0C:
            a = (a + x) & 0xFFFFFFFF
        elif op == 0x07:
            x = a
        elif op == 0x15:
            pc += jt if a == k else jf
        elif op == 0x06:
            return k
        else:
            raise AssertionError("opcode %#x" % op)


def test_the_node_filter_keeps_only_what_the_node_reads():
    assert bpf(radiod.NODE_FILTER, radiotap(5975, -60) + beacon(NET6, b"x"))
    assert bpf(radiod.NODE_FILTER, radiotap(2437, -40) + radiod.espnow_frame(PAGER, BISCUIT, 1, radiod.enow(1)))
    assert bpf(radiod.NODE_FILTER, radiotap(2437, -40) + b"\xd4\x00\x00\x00" + PAGER)
    assert not bpf(radiod.NODE_FILTER, radiotap(2437, -40) + b"\x08\x00" + b"\0" * 30)
    assert not bpf(radiod.NODE_FILTER, radiotap(2437, -40) + b"\x40\x00" + b"\0" * 30)


class QuietSocket:
    def __init__(self, mac):
        self.mac, self.closed, self.sent = mac, False, []

    def send(self, dst, payload):
        self.sent.append(payload)
        return True

    def recv(self, timeout):
        time.sleep(min(timeout, 0.01))
        return []

    def close(self):
        self.closed = True


def test_the_helper_runs_a_node_only_on_its_own_free_monitor_and_stops_it_with_the_monitor(radios):  # noqa: F811
    sent = []
    _, sess = session(radios, sent)
    sockets = []
    sess.system.node_socket = lambda vif: sockets.append(QuietSocket(PAGER)) or sockets[-1]
    assert ask(sess, cmd="biscuit_node", vif="qmmon0", device="cardputer")["ok"] is False
    vif = ask(sess, cmd="monitor_start", iface="wlan2")["vif"]
    for bad in ({"device": "laptop"}, {}, {"device": "pi", "pair": True}, {"device": "pi", "target": "24:EC:4A:00:00:B1"},
                {"device": "pi", "text": "hi"}):
        assert ask(sess, cmd="biscuit_node", vif=vif, **bad)["ok"] is False, bad
    assert ask(sess, cmd="hop_plan", vif=vif, plan=[[2412, 20, 100]])["ok"]
    assert ask(sess, cmd="biscuit_node", vif=vif, device="pi")["error"] == "the monitor is busy"
    ask(sess, cmd="monitor_stop", vif=vif)
    vif = ask(sess, cmd="monitor_start", iface="wlan2")["vif"]
    answer = ask(sess, cmd="biscuit_node", vif=vif, device="pi")
    assert answer == {"ok": True, "channels": 2, "answers": True}
    node = sess.monitors[vif]["node"]
    assert node.channels == {1, 33}
    deadline = time.monotonic() + 3
    while not any(m.startswith(b"B") for m in sent) and time.monotonic() < deadline:
        time.sleep(0.02)
    status = json.loads(next(m for m in sent if m.startswith(b"B"))[1:])
    assert status["kind"] == "status" and status["state"] == "searching"
    assert sockets[-1].sent and all(p[4] == radiod.CORE_REQUEST for p in sockets[-1].sent)
    assert (vif, 2437) in sess.system.hops
    sess.restore()
    assert not node.is_alive() and sockets[-1].closed and vif not in sess.monitors


def test_the_helper_needs_6ghz_and_channel_6_on_the_adapter(radios):  # noqa: F811
    _, sess = session(radios)
    sess.system.node_socket = lambda vif: QuietSocket(PAGER)
    vif = ask(sess, cmd="monitor_start", iface="wlan2")["vif"]
    real = sess.system.phy_info

    def no_six(phy):
        info = real(phy)
        info["freqs"] = {f: v for f, v in info["freqs"].items() if f < 5900}
        return info
    sess.system.phy_info = no_six
    assert "no 6 GHz channels" in ask(sess, cmd="biscuit_node", vif=vif, device="pi")["error"]


def test_a_running_node_keeps_its_monitor_from_hopping(radios):  # noqa: F811
    _, sess = session(radios)
    sess.system.node_socket = lambda vif: QuietSocket(PAGER)
    vif = ask(sess, cmd="monitor_start", iface="wlan2")["vif"]
    assert ask(sess, cmd="biscuit_node", vif=vif, device="pi")["ok"]
    assert ask(sess, cmd="hop_plan", vif=vif, plan=[[6115, 20, 100]])["error"] == "the monitor is busy"
    sess.restore()
    assert vif not in sess.monitors


def test_the_client_hands_biscuit_messages_to_its_sink():
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    client = helper_client.Client(connect=lambda path: ours).open()
    got = []
    client.biscuit = got.append
    theirs.send(b"B" + json.dumps({"kind": "status", "state": "scanning"}).encode())
    theirs.send(b"Bnot json")
    theirs.send(b"B[1]")
    deadline = time.monotonic() + 2
    while not got and time.monotonic() < deadline:
        time.sleep(0.01)
    client.close()
    theirs.close()
    assert got == [{"kind": "status", "state": "scanning"}]


ADAPTERS6 = [{"interface": "wlan0", "usb": False, "monitor": False, "driver": "brcmfmac", "freqs": [2412, 2437],
              "connected": True, "default_route": True},
             {"interface": "wlan1", "usb": True, "monitor": True, "driver": "mt7921u", "freqs": [2437, 5180, 5955],
              "connected": False, "default_route": False}]


REFUSED = ([dict(ADAPTERS6[1], driver="rtw89_8852cu")], [dict(ADAPTERS6[1], monitor=False)],
           [dict(ADAPTERS6[1], freqs=[5180, 5955])])


def test_picking_the_adapter():
    assert biscuit.pick_adapter(ADAPTERS6)["interface"] == "wlan1"
    assert biscuit.pick_adapter(ADAPTERS6[:1]) is None and "Plug in" in biscuit.why_none(ADAPTERS6[:1])
    five = [dict(ADAPTERS6[1], freqs=[2437, 5180])]
    assert biscuit.pick_adapter(five) is None and "6 GHz" in biscuit.why_none(five)
    busy = [dict(ADAPTERS6[1], connected=True)]
    assert biscuit.pick_adapter(busy) is None and "in use" in biscuit.why_none(busy)
    for adapters in (ADAPTERS6[:1], five, busy) + REFUSED:
        assert len(biscuit.why_none(adapters)) <= 120
    assert [biscuit.pick_adapter(adapters) for adapters in REFUSED] == [None] * 3
    assert [biscuit.why_none(adapters) for adapters in REFUSED] == [
        "Node mode needs a 6 GHz adapter with an MT7921AU or MT7925U chip.", "The 6 GHz adapter has no monitor mode.",
        "Node mode talks on 2.4 GHz channel 6, and the 6 GHz adapter does not have it."]
    assert "in use" in biscuit.why_none(REFUSED[0] + busy)
    assert radiod.biscuit_name(BISCUIT) == "Biscuit 00B1"
    assert radiod.biscuit_name(BISCUIT, b"wdbatch=1 name=Pro") == "Pro"


class FakeClient:
    def __init__(self, script=()):
        self.closed = threading.Event()
        self.biscuit = None
        self.requests = []
        self.script = list(script)

    def request(self, cmd, timeout=None, **args):
        self.requests.append(dict(args, cmd=cmd))
        if cmd == "adapters":
            return {"adapters": ADAPTERS6}
        if cmd == "monitor_start":
            return {"vif": "qmmon0"}
        if cmd == "biscuit_node":
            def talk():
                for message in self.script:
                    time.sleep(0.02)
                    if self.biscuit and not self.closed.is_set():
                        self.biscuit(message)
            threading.Thread(target=talk, daemon=True).start()
            return {"channels": 59}
        raise helper_client.HelperError("refused")

    def close(self):
        self.closed.set()


def wait_for(check, seconds=3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


def test_the_link_runs_and_stops_through_the_helper():
    clients = []

    def connect(script):
        def opened():
            clients.append(FakeClient(script))
            return clients[-1], "ready", ""
        return opened
    link = biscuit.BiscuitLink(device="pi", connect=connect([{"kind": "status", "state": "scanning", "heard": 4,
                                                              "sent": 3, "name": "Biscuit Pro"}]))
    assert link.start()
    assert wait_for(lambda: link.state == biscuit.SCANNING)
    assert clients[-1].requests[-1] == {"cmd": "biscuit_node", "vif": "qmmon0", "device": "pi"}
    assert link.status()["heard"] == 4 and link.status()["adapter"] == "wlan1" and link.name == "Biscuit Pro"
    clients[-1].close()
    assert wait_for(lambda: link.state == biscuit.FAILED) and "helper" in link.error
    link.connect = connect([])
    assert link.start()
    assert wait_for(lambda: link.state == biscuit.SEARCHING)
    link.stop(wait=True)
    assert link.state == biscuit.OFF and clients[-1].closed.is_set()


def test_a_node_started_again_at_once_waits_for_the_adapter_the_last_run_is_putting_back(monkeypatch):
    class Restoring(FakeClient):
        def request(self, cmd, timeout=None, **args):
            if cmd == "adapters" and len(self.requests) < self.away:
                self.requests.append({"cmd": cmd})
                return {"adapters": ADAPTERS6[:1]}
            return super().request(cmd, timeout, **args)
    clients = []

    def connect(away):
        def opened():
            clients.append(Restoring())
            clients[-1].away = away
            return clients[-1], "ready", ""
        return opened
    link = biscuit.BiscuitLink(device="pi", connect=connect(2))
    assert link.start()
    assert wait_for(lambda: link.state == biscuit.SEARCHING)
    assert link.adapter == "wlan1" and [r["cmd"] for r in clients[-1].requests][:4] == ["adapters"] * 3 + [
        "monitor_start"]
    link.stop(wait=True)
    monkeypatch.setattr(biscuit, "ADAPTER_WAIT", 1.0)
    link.connect = connect(99)
    began = time.monotonic()
    assert link.start()
    assert wait_for(lambda: link.state == biscuit.FAILED)
    assert time.monotonic() - began >= 1.0 and link.error == biscuit.why_none(ADAPTERS6[:1])
    assert link.start()
    assert wait_for(lambda: len(clients[-1].requests) == 2)
    link.stop(wait=True)
    assert link.state == biscuit.OFF and len(clients[-1].requests) == 2


def test_a_missing_helper_is_said_in_the_words_of_the_device(tmp_path):
    link = biscuit.BiscuitLink(connect=lambda: (None, "missing", ""), diy=True)
    assert link.start()
    assert wait_for(lambda: link.state == biscuit.FAILED)
    assert link.error == helper_client.words("missing", diy=True)


def drawn_in(app, monkeypatch, color, face=None):
    """The texts the screen draws now in one color, and in one font when given."""
    found, put = [], gfx.Canvas.put

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        if fill == color and face in (None, f):
            found.append(text)
        return put(canvas, xy, text, f, fill, anchor)
    with monkeypatch.context() as patch:
        patch.setattr(gfx.Canvas, "put", record)
        app.compose()
    return found


def test_the_no_6ghz_reason_is_shown_whole(device, tmp_path, monkeypatch):
    five = [dict(ADAPTERS6[1], freqs=[2437, 5180])]
    monkeypatch.setattr(biscuit, "ADAPTER_WAIT", 0)
    app = make_app(tmp_path)
    app.push(biscuit_screen.BiscuitNode())
    for adapters in (five,) + REFUSED:
        class NoSix(FakeClient):
            def request(self, cmd, timeout=None, **args):
                return {"adapters": adapters} if cmd == "adapters" else super().request(cmd, timeout, **args)
        app.biscuit = biscuit.BiscuitLink(connect=lambda: (NoSix(), "ready", ""))
        press(app, "ENTER")
        assert wait_for(lambda: app.biscuit.state == biscuit.FAILED)
        assert app.biscuit.error == biscuit.why_none(adapters)
        assert " ".join(drawn_in(app, monkeypatch, gfx.RED)) == app.biscuit.error
    assert biscuit.why_none(five).endswith(" allows 6 GHz.")


class Link:
    """Node mode in the state a test puts it in."""

    def __init__(self, state=biscuit.OFF, **live):
        self.state, self.live = state, live
        self.name, self.error, self.device, self.diy, self.tag = "", "", "cardputer", False, False
        self.started = 0

    @property
    def running(self):
        return self.state not in (biscuit.OFF, biscuit.FAILED)

    @property
    def firmware(self):
        return biscuit.BiscuitLink.firmware.fget(self)

    def status(self):
        return dict(self.live, state=self.state, error=self.error, adapter="wlan1", seconds=95)

    def start(self):
        self.started += 1
        self.state = biscuit.SEARCHING
        return True

    def stop(self, wait=False):
        self.state = biscuit.OFF


def test_the_biscuit_screen_in_every_state_on_every_screen(device, tmp_path, drawn):
    app = make_app(tmp_path)
    app.biscuit = Link()
    app.open("Node")
    app.screen.index = next(i for i, entry in enumerate(node_screen.ENTRIES) if entry[0] == "biscuit")
    assert node_screen.value(app, "biscuit") == ("Off", gfx.MUTED)
    look(app)
    press(app, "ENTER")
    assert isinstance(app.screen, biscuit_screen.BiscuitNode)
    look(app)
    press(app, "ENTER")
    assert app.biscuit.started == 1 and app.biscuit.state == biscuit.SEARCHING
    look(app)
    assert node_screen.value(app, "biscuit") == ("Waiting", gfx.AMBER)
    app.biscuit.state, app.biscuit.name = biscuit.SCANNING, "Biscuit Pro"
    app.biscuit.live = {"heard": 148, "sent": 141, "updates": 233, "queued": 7, "channel": 37}
    look(app)
    assert node_screen.value(app, "biscuit") == ("Scanning", gfx.GREEN)
    app.start_wardrive()
    assert not app.wardriving and app.toast_text.startswith("Biscuit node mode is on")
    for state in (biscuit.JOINED, biscuit.SECURE, biscuit.OLD):
        app.biscuit.state = state
        look(app)
    press(app, "ENTER")
    assert app.biscuit.state == biscuit.OFF
    app.biscuit.state, app.biscuit.error = biscuit.FAILED, helper_client.words("missing", diy=bool(app.square))
    look(app)
    said(device, drawn, [])
    assert any("Pager:v1.1.0" in text for text in drawn) and any("Biscuit Pro" in text for text in drawn)


def test_on_a_hat_the_node_screen_shows_whole_sentences_and_names_the_biscuit(device, tmp_path, drawn):
    """The 1.44 inch screen has room for seven short lines. What to do comes first while the node waits, and a
    line that would stop halfway is left out."""
    app = make_app(tmp_path)
    if app.square is None:
        return
    app.biscuit = link = Link()
    app.push(biscuit_screen.BiscuitNode())

    def shown():
        return " ".join(screen_text(app, drawn).split("\n"))
    for state in (biscuit.STARTING, biscuit.SEARCHING, biscuit.JOINED, biscuit.SECURE, biscuit.OLD, biscuit.STOPPING):
        link.state, link.name = state, "Biscuit Pro 4C1E" if state == biscuit.JOINED else ""
        text = shown()
        word, detail, _ = biscuit_screen.WORDS[state]
        assert word in text and detail in text, state
        assert "6 GHz heard" not in text and ("Biscuit Pro 4C1E" in text) == (state == biscuit.JOINED)
    link.state, link.name = biscuit.SCANNING, "Biscuit Pro 4C1E"
    link.live = {"heard": 148, "sent": 131, "updates": 412, "queued": 17, "channel": 37}
    text = shown()
    for words in ("Scanning", "Biscuit Pro 4C1E", "6 GHz heard 148", "Sent 131", "Waiting 17", "6 GHz channel 37"):
        assert words in text, words
    detail = biscuit_screen.WORDS[biscuit.SCANNING][1]
    assert (detail in text) == app.square.large and ("for the" in text) == app.square.large
    link.state = biscuit.JOINED
    text = shown()
    assert biscuit_screen.WORDS[biscuit.JOINED][1] in text
    assert ("6 GHz heard 148" in text) == ("Waiting 17" in text) == app.square.large
    link.state, link.live, link.name = biscuit.FAILED, {}, ""
    link.error = "No 6 GHz channels on the USB adapter. Set the Wi-Fi country first."
    text = shown()
    assert link.error in text and "Reports as Pager:v1.1.0" in text
    assert ("Set the Biscuit to Extended node mode" in text) == ("Needs a 6 GHz USB adapter." in text) == \
        app.square.large
    link.state, link.error = biscuit.OFF, ""
    text = shown()
    assert "Set the Biscuit to Extended node mode" in text and "Needs a 6 GHz USB adapter." in text
    app.change("biscuit_name", "quartermaster")
    text = shown()
    assert ("Reports as Pager:v1.1.0 QUARTERMASTER" in text) == app.square.large and "Needs a 6 GHz" in text
    assert not [line for line in drawn if "…" in line]


def test_big_node_counts_fit_their_tiles(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    app.biscuit = Link(biscuit.SCANNING, heard=148, sent=100000, updates=1234567, queued=7, channel=37)
    app.push(biscuit_screen.BiscuitNode())
    found, put = {}, gfx.Canvas.put

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        found[text] = f
        return put(canvas, xy, text, f, fill, anchor)
    monkeypatch.setattr(gfx.Canvas, "put", record)
    app.compose()
    app.biscuit.live.update(heard=99999, sent=999999)
    app.compose()
    assert not [text for text in found if "…" in text]
    assert found["148"] == found["7"] == found["99,999"] == gfx.font("display", 17)
    assert found["100,000"] == found["999,999"] == gfx.font("display", 15)
    assert found["1,234,567"] == gfx.font("display", 12)


def test_node_mode_waits_for_a_wardrive_or_recon_to_stop(tmp_path):
    app = make_app(tmp_path)
    app.biscuit = Link()
    app.start_wardrive()
    app.push(biscuit_screen.BiscuitNode())
    press(app, "ENTER")
    assert app.biscuit.started == 0 and app.toast_text == "Stop the wardrive first: node mode scans 6 GHz only."
    app.stop_wardrive()
    assert isinstance(app.screen, (screens.Summary, screens.Home, biscuit_screen.BiscuitNode))
    app.start_recon()
    app.push(biscuit_screen.BiscuitNode())
    press(app, "ENTER")
    assert app.biscuit.started == 0 and app.toast_text == "Stop Recon first: node mode scans 6 GHz only."
    app.stop_recon()
    press(app, "ENTER")
    assert app.biscuit.started == 1


def test_the_node_mode_toasts_are_whole_on_every_screen(device, tmp_path, monkeypatch):
    app = make_app(tmp_path)
    face = gfx.font("bold", 10) if app.square is None else app.square.small
    app.biscuit = Link(biscuit.SCANNING)
    on = NODE_ON % ("Biscuit", "Biscuit") if app.square else NODE_ON_SHORT % "Biscuit"
    assert on.endswith("Stop it under Node > Biscuit node first." if app.square else
                       "Stop it under Node.")
    for start in (app.start_wardrive, app.start_recon):
        app.home()
        start()
        assert not app.wardriving and not app.recon_running and app.toast_text == on
        assert " ".join(drawn_in(app, monkeypatch, gfx.AMBER, face)).replace("\u00a0", " ") == on
    app.biscuit = Link()
    for start, stop, words in ((app.start_wardrive, app.stop_wardrive, "the wardrive"),
                               (app.start_recon, app.stop_recon, "Recon")):
        start()
        app.push(biscuit_screen.BiscuitNode())
        press(app, "ENTER")
        assert app.biscuit.started == 0 and app.toast_text == "Stop %s first: node mode scans 6 GHz only." % words
        assert " ".join(drawn_in(app, monkeypatch, gfx.AMBER, face)) == app.toast_text
        stop()


def test_the_menu_ends_with_the_node_tile_and_the_biscuit_shop_and_jcmk_logos(tmp_path, monkeypatch, drawn):
    app = make_app(tmp_path)
    app.biscuit, app.jcmk = Link(), Link()
    home = app.screen
    assert home.TILES[-1] == ("N", "Node", "node") and len(home.TILES) == 8
    assert "About" not in [label for _, label, _ in home.TILES]
    assert not {letter for letter, _, _ in home.TILES} & set("FXZC")
    drew, real = [], icons.draw

    def record(canvas, name, x, y, size, color):
        drew.append((name, x, y, size))
        real(canvas, name, x, y, size, color)
    with monkeypatch.context() as patch:
        patch.setattr(icons, "draw", record)
        picture = app.compose()
    name, x, y, size = drew[-1]
    assert (name, size) == ("node", home.LOGO) and size >= icons.BISCUIT_WHOLE
    tile = 4 + 3 * ((gfx.W - 8 - 12) // 4 + 4)
    letter = tile + (gfx.W - 8 - 12) // 4 - 7 - gfx.Canvas().text_width("N", gfx.font("monob", 9))
    assert x + icons.width("node", size) < letter - 2
    for left in (x, x + size + icons.gap(size)):
        inked = [picture.getpixel((left + dx, y + dy)) for dx in range(size) for dy in range(size)]
        assert gfx.TEXT in inked and 150 < sum(pixel != gfx.SURFACE for pixel in inked) < size * size - 100
    found = placed(app, monkeypatch)
    assert found["Node"][0] >= y + size and found[node_screen.IDLE] == (found["Node"][0] + 16, gfx.MUTED)
    for state, words in ((biscuit.SEARCHING, ("Waiting", gfx.AMBER)), (biscuit.SCANNING, ("Scanning", gfx.GREEN)),
                         (biscuit.FAILED, ("Stopped", gfx.AMBER)), (biscuit.OFF, (node_screen.IDLE, gfx.MUTED))):
        app.biscuit = Link(state)
        assert home.subtitle("Node", app) == words and words[0] in screen_text(app, drawn)
    app.biscuit = Link()
    press(app, "LEFT")
    assert home.index == 7 and gfx.GOLD in [app.compose().getpixel((x + dx, y + dy))
                                            for dx in range(size) for dy in range(size)]


def test_the_logo_is_whole_on_the_menu_and_the_biscuit_alone_where_it_is_small():
    logo = gfx.image(icons.BISCUIT_LOGO).getchannel("A")

    def shrunk(size):
        return logo.resize((size, size), Image.Resampling.LANCZOS)

    def stronger(picture, than):
        return all(ours >= theirs for ours, theirs in zip(picture.tobytes(), than.tobytes()))
    for size in (24, 26, 48):
        whole = icons.biscuit(size)
        assert (whole.size, whole.mode, whole.getextrema()) == ((size, size), "L", (0, 255))
        assert stronger(whole, shrunk(size)) and whole.tobytes() != shrunk(size).tobytes()
        assert [bool(level) for level in whole.tobytes()] == [bool(level) for level in shrunk(size).tobytes()]
    for size in (14, 18, 23):
        small = icons.biscuit(size)
        assert (small.size, small.mode, small.getextrema()) == ((size, size), "L", (0, 255))
        left, top, right, bottom = small.point(lambda level: 255 * (level > 100)).getbbox()
        assert right - left >= size - 2 and bottom - top >= size - 2
        assert [small.getpixel((x, y)) for x in (0, size - 1) for y in (0, size - 1)] == [0] * 4
        assert sum(level > 128 for level in small.tobytes()) > sum(level > 128 for level in shrunk(size).tobytes())
    assert icons.render("biscuit", 26, gfx.TEXT).getchannel("A").tobytes() == icons.biscuit(26).tobytes()
    assert icons.render("biscuit", 14, gfx.GOLD).getpixel((7, 0))[:3] == gfx.GOLD


def test_about_is_the_last_setting_and_opens_from_there(device, tmp_path, drawn):
    assert config.SECTIONS[-1][0] == "KEYS AND ABOUT" and config.SECTIONS[-1][1][-1][:2] == ("about", "About")
    app = make_app(tmp_path)
    app.open("Settings")
    press(app, "UP")
    assert app.screen.items[app.screen.index][0] == "about" and app.screen.index == len(app.screen.items) - 1
    assert app.screen.value(app, "about") == ""
    look(app)
    assert "About" in drawn
    press(app, "ENTER")
    assert isinstance(app.screen, screens.About) and len(app.stack) == 3
    look(app)
    press(app, "ESC")
    assert isinstance(app.screen, screens.Settings)
    said(device, drawn, [])


def test_the_biscuit_node_tab_opens_from_the_menu_and_names_the_node(device, tmp_path, drawn):
    app = make_app(tmp_path)
    app.biscuit = Link()
    if app.square is None:
        look(app)
        assert "Node" in drawn
        press(app, "N")
    else:
        press(app, "RIGHT", "RIGHT")
        assert app.screen.index == 7
        app.toast_until = 0  # The idle subtitle appears after the setup reminder clears.
        text = screen_text(app, drawn)
        assert "Node" in text and node_screen.IDLE in text
        press(app, "ENTER")
    assert isinstance(app.screen, node_screen.NodeMenu) and len(app.stack) == 2
    text = screen_text(app, drawn)
    assert all(label in text for _, label, _, _ in node_screen.ENTRIES)
    press(app, "DOWN", "DOWN", "ENTER")
    assert isinstance(app.screen, biscuit_screen.BiscuitNode) and len(app.stack) == 3
    assert biscuit_screen.reports_as(app) == "Pager:v1.1.0" and app.cfg["biscuit_name"] == "pager"
    look(app)
    assert any("Reports as Pager:v1.1.0" in text and "adds QUARTERMASTER" in text for text in drawn)
    act(app, "Name")
    assert app.cfg["biscuit_name"] == "quartermaster" and app.toast_text == "Reports as Pager:v1.1.0 QUARTERMASTER"
    assert config.load(tmp_path / "config.json")["biscuit_name"] == "quartermaster"
    del drawn[:]
    look(app)
    assert any("Reports as Pager:v1.1.0 QUARTERMASTER" in text and "takes it off" in text for text in drawn)
    assert not [text for text in drawn if "…" in text]
    press(app, "ENTER")
    assert app.biscuit.started == 1 and app.biscuit.tag is True
    assert (app.biscuit.device, app.biscuit.diy) == (("pi", True) if app.square else ("cardputer", False))
    assert "Name" not in [label for _, label in app.screen.hints(app)]
    press(app, "N")
    assert app.cfg["biscuit_name"] == "quartermaster" and app.toast_text == biscuit_screen.RUNNING
    look(app)
    press(app, "ENTER")
    assert app.biscuit.state == biscuit.OFF
    act(app, "Name")
    assert app.cfg["biscuit_name"] == "pager" and app.toast_text == "Reports as Pager:v1.1.0"
    press(app, "ENTER")
    assert app.biscuit.started == 2 and app.biscuit.tag is False
    said(device, drawn, [])


def test_a_running_node_shows_the_name_the_helper_sends(tmp_path, drawn):
    app = make_app(tmp_path, biscuit_name="quartermaster")
    app.biscuit = Link(biscuit.SCANNING, firmware="Pager:v1.1.0")
    assert biscuit_screen.reports_as(app) == "Pager:v1.1.0"
    app.push(biscuit_screen.BiscuitNode())
    text = screen_text(app, drawn)
    assert "Reports as Pager:v1.1.0" in text and "QUARTERMASTER" not in text
    app.biscuit = Link(biscuit.SCANNING, firmware="Pager:v1.1.0 QUARTERMASTER")
    lines = screen_text(app, drawn).split("\n")
    at = lines.index("Reports as Pager:v1.1.0")
    assert lines[at + 1] == "QUARTERMASTER" and lines[at + 2] == "On for 00:01:35"
    assert not [line for line in lines if "…" in line]
    app.biscuit = Link(biscuit.SEARCHING)
    app.biscuit.tag = True
    assert biscuit_screen.reports_as(app) == "Pager:v1.1.0 QUARTERMASTER"


def test_the_name_is_kept_with_the_settings_but_changed_only_on_the_biscuit_node_screen(tmp_path, drawn):
    assert not {key for _, items in config.SECTIONS for key, *_ in items} & {"nodes", "flash_node", "biscuit_node",
                                                                             "biscuit_name"}
    assert [key for key, *_ in config.NODE_SETTINGS] == ["biscuit_name"] and config.DEFAULTS["biscuit_name"] == "pager"
    saved = tmp_path / "config.json"
    saved.write_text(json.dumps({"biscuit_name": "Flipper"}), encoding="utf-8")
    assert config.load(saved)["biscuit_name"] == "pager"
    saved.write_text(json.dumps({"biscuit_name": "quartermaster"}), encoding="utf-8")
    assert config.load(saved)["biscuit_name"] == "quartermaster"
    app = make_app(tmp_path)
    app.open("Settings")
    assert "Name on the Biscuit" not in [label for _, label, _, _ in app.screen.items]
    assert "Biscuit" not in screen_text(app, drawn)


def test_the_link_asks_for_the_name_only_when_it_is_wanted():
    clients = []

    def opened():
        clients.append(FakeClient([{"kind": "status", "state": "scanning", "firmware": "Pager:v1.1.0 QUARTERMASTER"}]))
        return clients[-1], "ready", ""
    link = biscuit.BiscuitLink(device="cardputer", connect=opened)
    assert link.tag is False and link.firmware == "Pager:v1.1.0"
    link.tag = True
    assert link.firmware == "Pager:v1.1.0 QUARTERMASTER"
    assert link.start()
    assert wait_for(lambda: link.state == biscuit.SCANNING)
    assert clients[-1].requests[-1] == {"cmd": "biscuit_node", "vif": "qmmon0", "device": "cardputer", "tag": True}
    assert link.firmware == link.status()["firmware"] == "Pager:v1.1.0 QUARTERMASTER"
    link.stop(wait=True)
    link.tag = False
    assert link.start()
    assert wait_for(lambda: link.state == biscuit.SCANNING)
    assert clients[-1].requests[-1] == {"cmd": "biscuit_node", "vif": "qmmon0", "device": "cardputer"}
    link.stop(wait=True)


def test_a_helper_of_the_last_version_is_told_apart_from_a_failure():
    class Old(FakeClient):
        def request(self, cmd, timeout=None, **args):
            if cmd == "biscuit_node" and "tag" in args:
                raise helper_client.HelperError("unexpected argument")
            return super().request(cmd, timeout, **args)
    link = biscuit.BiscuitLink(connect=lambda: (Old(), "ready", ""))
    link.tag = True
    assert link.start()
    assert wait_for(lambda: link.state == biscuit.FAILED)
    assert link.error == biscuit.OLD_HELPER == "The radio helper is still the last version. Try again in a minute."
    link.tag = False
    assert link.start()
    assert wait_for(lambda: link.state == biscuit.SEARCHING)
    link.stop(wait=True)
    assert link.state == biscuit.OFF and link.error == ""


def test_the_node_adds_quartermaster_after_the_pager_name_only_when_asked():
    fake = FakeBiscuit()
    radio = FakeRadio([fake], 70.0)
    node = radiod.BiscuitNode(radio.tune, radio, lambda kind, body: None, set(radiod.ALL_6GHZ), clock=radio.clock,
                              firmware=radiod.BISCUIT_FIRMWARE + radiod.BISCUIT_TAG)
    radio.node = node
    node.run()
    assert len(fake.firmware) >= 5 and set(fake.firmware) == {b"Pager:v1.1.0 QUARTERMASTER"}
    assert fake.texts == [] and node.state == "scanning" and fake.records
    assert node.status()["firmware"] == "Pager:v1.1.0 QUARTERMASTER"
    plain, _, reports = run_node([FakeBiscuit()], limit=6)
    assert plain.firmware == b"Pager:v1.1.0" == radiod.BISCUIT_FIRMWARE
    assert [body for kind, body in reports if kind == "status"][-1]["firmware"] == "Pager:v1.1.0"
    assert biscuit.FIRMWARE.encode() == radiod.BISCUIT_FIRMWARE and biscuit.TAG.encode() == radiod.BISCUIT_TAG


def test_the_helper_takes_the_name_switch_and_nothing_else(radios):  # noqa: F811
    _, sess = session(radios)
    sess.system.node_socket = lambda vif: QuietSocket(PAGER)
    for bad in ("yes", 1, None, "QUARTERMASTER", ["x"]):
        vif = ask(sess, cmd="monitor_start", iface="wlan2")["vif"]
        assert ask(sess, cmd="biscuit_node", vif=vif, device="cardputer", tag=bad)["error"] == "bad tag", bad
        assert "node" not in sess.monitors[vif]
        ask(sess, cmd="monitor_stop", vif=vif)
    for tag, name in ((True, b"Pager:v1.1.0 QUARTERMASTER"), (False, b"Pager:v1.1.0"), (None, b"Pager:v1.1.0")):
        vif = ask(sess, cmd="monitor_start", iface="wlan2")["vif"]
        extra = {} if tag is None else {"tag": tag}
        assert ask(sess, cmd="biscuit_node", vif=vif, device="cardputer", **extra)["ok"]
        assert sess.monitors[vif]["node"].firmware == name
        ask(sess, cmd="monitor_stop", vif=vif)
    sess.restore()


def test_the_node_sends_from_a_pager_address_that_keeps_the_adapter_s_own_ending(monkeypatch):
    assert radiod.pager_address(bytes.fromhex("a0d76840e9b5")) == bytes.fromhex("001337" + "40e9b5")
    system = radiod.System.__new__(radiod.System)
    system.mac = lambda vif: "a0:d7:68:40:e9:b5"
    made = []
    monkeypatch.setattr(radiod, "NodeSocket", lambda vif, mac: made.append((vif, mac)) or "socket")
    assert system.node_socket("qmmon0") == "socket"
    assert made == [("qmmon0", bytes.fromhex("00133740e9b5"))]


def node_on_wlan2(radios):
    _, sess = session(radios)
    sess.system.node_socket = lambda vif: QuietSocket(PAGER)
    tuned = []
    sess.system.set_freq = lambda vif, ifindex, freq: tuned.append((vif, ifindex, freq)) or radios.calls.append(
        ["tune", vif, freq])
    vif = ask(sess, cmd="monitor_start", iface="wlan2")["vif"]
    return sess, vif, tuned


def test_the_node_adds_an_active_monitor_with_the_pager_address_after_its_own_is_on_channel_6(radios):  # noqa: F811
    sess, vif, tuned = node_on_wlan2(radios)
    mac = sess.system.mac(vif)
    before = len(radios.calls)
    answer = ask(sess, cmd="biscuit_node", vif=vif, device="cardputer")
    assert answer["ok"] and answer["answers"] is True
    assert tuned[0] == (vif, None, 2437)
    changes = [c for c in radios.calls[before:] if c[0] in ("ip", "tune") or "add" in c or c[3:4] == ["set"]]
    assert changes[:4] == [["tune", vif, 2437],
                           ["iw", "phy", "phy2", "interface", "add", "qmack0", "type", "monitor", "flags", "active"],
                           ["ip", "link", "set", "qmack0", "address", "00:13:37" + mac[8:]],
                           ["ip", "link", "set", "qmack0", "up"]]
    assert not any(c[:4] == ["ip", "link", "set", vif] for c in radios.calls[before:])
    assert radios.links["qmack0"] == "monitor"
    adapters = [a["interface"] for a in ask(sess, cmd="adapters")["adapters"]]
    assert "qmack0" not in adapters and vif not in adapters and "wlan1" in adapters
    assert ask(sess, cmd="scan", iface="qmack0")["ok"] is False
    assert ask(sess, cmd="monitor_start", iface="qmack0")["ok"] is False
    assert ask(sess, cmd="monitor_stop", vif=vif)["ok"]
    assert not (radios.net / "qmack0").exists() and not (radios.net / vif).exists()
    assert (radios.net / "wlan2").exists()
    sess.restore()


def test_the_node_still_runs_when_the_radio_refuses_the_second_monitor(radios):  # noqa: F811
    sess, vif, tuned = node_on_wlan2(radios)
    radios.fail.add(("ip", "link", "set", "qmack0"))
    answer = ask(sess, cmd="biscuit_node", vif=vif, device="cardputer")
    assert answer["ok"] and answer["answers"] is False
    assert not (radios.net / "qmack0").exists()
    sess.restore()


def test_a_second_monitor_left_by_a_killed_helper_is_removed_with_its_monitor(radios, tmp_path):  # noqa: F811
    helper, sess = session(radios)
    helper.state_path = str(tmp_path / "state.json")
    sess.system.node_socket = lambda vif: QuietSocket(PAGER)
    sess.system.set_freq = lambda vif, ifindex, freq: None
    vif = ask(sess, cmd="monitor_start", iface="wlan2")["vif"]
    assert ask(sess, cmd="biscuit_node", vif=vif, device="cardputer")["answers"]
    sess.monitors[vif]["node"].stop()
    helper.remember()
    again = radiod.Helper(radios.system())
    again.state_path = helper.state_path
    again.recover()
    assert not (radios.net / "qmack0").exists() and not (radios.net / vif).exists()
    assert (radios.net / "wlan2").exists()


def test_a_monitor_is_not_given_a_number_whose_second_monitor_name_is_taken(radios):  # noqa: F811
    _, sess = session(radios)
    radios._make("qmack0", "phy1", "monitor")
    assert ask(sess, cmd="monitor_start", iface="wlan2")["vif"] == "qmmon1"
    sess.restore()


def test_a_second_connection_never_picks_the_monitors_a_running_node_holds(radios):  # noqa: F811
    helper, sess = session(radios)
    sess.system.node_socket = lambda vif: QuietSocket(PAGER)
    vif = ask(sess, cmd="monitor_start", iface="wlan1")["vif"]
    assert ask(sess, cmd="biscuit_node", vif=vif, device="pi")["ok"]
    assert {"qmmon0", "qmack0"} <= set(radios.links)
    other = helper.open_session(lambda data: None)
    listed = ask(other, cmd="adapters")["adapters"]
    assert [a["interface"] for a in listed] == ["wlan0", "wlan2"]
    assert biscuit.pick_adapter(listed)["interface"] == "wlan2"
    sess.restore()
    assert biscuit.pick_adapter(ask(other, cmd="adapters")["adapters"])["interface"] == "wlan1"
    other.restore()
