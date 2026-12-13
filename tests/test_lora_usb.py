"""USB LoRa sticks: the CH341 bridge, the stick's radio, finding sticks in sysfs, and the cap or the stick in use."""

import ctypes
import inspect
import os
import time

import pytest

from quartermaster.lora import ch341, mesh, radios, sx1262, usbstick
from tests.fakes import FIX, FakeCap, FakeRadio, Gps
from tests.test_core import NOW
from tests.test_lora import Chip, wait_for
from tests.test_lora_send import RESTORE

US = sx1262.plan("US")
MESHSTICK = usbstick.Stick("1-1", 1, 5, "MESHSTICK 1262", "26073697", "meshstick")
MESHTOAD = usbstick.Stick("1-2", 1, 7, "MESHTOAD", "13374201", "meshtoad")


# The bridge, through a stand-in for libusb.

class Lib:
    """libusb-1.0 as far as the bridge uses it, with a CH341 on the far side: what is written to its OUT endpoint
    is read as the bridge's commands, and its IN endpoint answers as the bridge would."""

    def __init__(self, devices=((1, 5),), status=0x00, echo=None):
        self.devices = list(devices)
        self.status = status
        self.echo = echo or (lambda data: bytes(len(data)))
        self.writes, self.pending, self.uio = [], [], []
        self.spi_in = []
        self.errors = {}
        self.claimed = self.released = self.closed = self.exited = 0
        self.detach = None
        self._handles = {}

    def _fail(self, name):
        code = self.errors.get(name)
        if callable(code):
            code = code()
        return code

    def libusb_init(self, context):
        return self._fail("init") or 0

    def libusb_exit(self, context):
        self.exited += 1

    def libusb_get_device_list(self, context, out):
        array = (ctypes.c_void_p * (len(self.devices) + 1))(*range(1, len(self.devices) + 1))
        self._array = array
        where = ctypes.c_void_p(ctypes.addressof(array))
        ctypes.memmove(ctypes.addressof(out._obj), ctypes.addressof(where), ctypes.sizeof(ctypes.c_void_p))
        return len(self.devices)

    def libusb_free_device_list(self, devices, unref):
        pass

    def libusb_get_bus_number(self, device):
        return self.devices[device - 1][0]

    def libusb_get_device_address(self, device):
        return self.devices[device - 1][1]

    def libusb_open(self, device, handle):
        code = self._fail("open")
        if code:
            return code
        handle._obj.value = 77
        return 0

    def libusb_close(self, handle):
        self.closed += 1

    def libusb_set_auto_detach_kernel_driver(self, handle, enable):
        self.detach = enable
        return self._fail("detach") or 0

    def libusb_claim_interface(self, handle, number):
        code = self._fail("claim")
        if code:
            return code
        self.claimed += 1
        return 0

    def libusb_release_interface(self, handle, number):
        self.released += 1
        return 0

    def libusb_bulk_transfer(self, handle, endpoint, data, length, done, timeout):
        assert timeout == ch341.TIMEOUT_MS
        code = self._fail("transfer")
        if code:
            return code
        if endpoint == ch341.OUT:
            raw = bytes(data[:length]) if isinstance(data, (bytes, bytearray)) else ctypes.string_at(data, length)
            self.writes.append(raw)
            assert len(raw) <= ch341.PACKET
            if raw[0] == ch341.SPI_STREAM:
                mosi = raw[1:].translate(ch341.REVERSED)
                self.spi_in.append(mosi)
                self.pending.append(self.echo(mosi).translate(ch341.REVERSED))
            elif raw[0] == ch341.STATUS:
                self.pending.append(bytes((self.status, 0, 0, 0, 0, 0)))
            elif raw[0] == ch341.UIO_STREAM:
                assert raw[3] == ch341.UIO_END and raw[1] & 0xC0 == 0x80 and raw[2] & 0xC0 == 0x40
                self.uio.append((raw[1] & 0x3F, raw[2] & 0x3F))
            done._obj.value = length
            return 0
        assert endpoint == ch341.IN
        answer = self.pending.pop(0)
        ctypes.memmove(data, answer, len(answer))
        done._obj.value = len(answer)
        return 0


def bridge(lib, bus=1, address=5):
    return ch341.Ch341(bus, address, lib=lib)


def make_lib(**kwargs):
    return Lib(**kwargs)


def test_the_bridge_is_opened_where_it_sits_and_its_driver_set_aside():
    lib = make_lib(devices=[(1, 2), (1, 5)])
    device = bridge(lib)
    assert lib.claimed == 1 and lib.detach == 1
    device.close()
    device.close()
    assert (lib.released, lib.closed, lib.exited) == (1, 1, 1)


@pytest.mark.parametrize("where, code", [("open", ch341.ACCESS), ("claim", ch341.BUSY), ("init", ch341.IO)])
def test_a_bridge_that_cannot_be_opened_says_why_and_is_let_go(where, code):
    lib = make_lib()
    lib.errors[where] = code
    with pytest.raises(ch341.UsbError) as raised:
        bridge(lib)
    assert raised.value.code == code and lib.claimed == 0
    assert lib.exited == (0 if where == "init" else 1) and lib.closed == (1 if where == "claim" else 0)


def test_a_bridge_that_is_not_plugged_in_is_not_found():
    lib = make_lib(devices=[(2, 9)])
    with pytest.raises(ch341.UsbError) as raised:
        bridge(lib)
    assert raised.value.code == ch341.NO_DEVICE and lib.exited == 1


def test_spi_goes_in_31_byte_packets_each_byte_turned_round_and_comes_back_turned_round():
    lib = make_lib(echo=lambda data: bytes(b ^ 0xFF for b in data))
    device = bridge(lib)
    data = bytes(range(70))
    assert device.spi(data) == bytes(b ^ 0xFF for b in data)
    assert lib.spi_in == [data[:31], data[31:62], data[62:]]
    assert [len(write) for write in lib.writes] == [32, 32, 9]
    assert lib.writes[0][1] == ch341.REVERSED[0] and lib.writes[0][2] == 0x80, "0x01 goes as 0x80: LSB first"


def test_lines_are_set_on_d0_to_d5_only_and_pins_are_read_from_the_status():
    lib = make_lib(status=usbstick.BUSY | usbstick.DIO1)
    device = bridge(lib)
    device.lines(0xFF, 0xFF)
    assert lib.uio == [(0x3F, 0x3F)] and (device.state, device.mode) == (0x3F, 0x3F)
    assert device.pins() == usbstick.BUSY | usbstick.DIO1
    assert lib.writes[-1] == bytes((ch341.STATUS,))


def test_a_stick_pulled_out_mid_transfer_is_an_error_at_once():
    lib = make_lib()
    device = bridge(lib)
    lib.errors["transfer"] = ch341.NO_DEVICE
    with pytest.raises(ch341.UsbError) as raised:
        device.spi(b"\x11\x00\x00")
    assert raised.value.code == ch341.NO_DEVICE


def test_the_turned_round_bytes_are_right():
    assert ch341.REVERSED[0x01] == 0x80 and ch341.REVERSED[0x80] == 0x01 and ch341.REVERSED[0x0F] == 0xF0
    assert ch341.REVERSED[0x2B] == 0xD4 and all(ch341.REVERSED[ch341.REVERSED[b]] == b for b in range(256))


def test_libusb_is_loaded_only_when_a_stick_is_opened(monkeypatch):
    monkeypatch.setattr(ch341, "_lib", None)
    loaded = []
    monkeypatch.setattr(ch341.ctypes, "CDLL", lambda path: loaded.append(path) or (_ for _ in ()).throw(OSError()))
    either = radios.Lora(FakeCap(sx1262.ABSENT))
    either.start()
    either.look_again()
    either.refresh()
    assert loaded == [] and either.state == sx1262.ABSENT, "with no stick, libusb is never loaded"
    with pytest.raises(ch341.Missing):
        ch341.library()
    assert len(loaded) == 1


# The stick's radio: the cap's driver with its bytes going through a bridge.

class Bridge:
    """A CH341 with the SX1262 of test_lora behind it: chip select frames each transfer, BUSY and DIO1 are read on
    D4 and D6, and every line is kept to see what the stick was left with."""

    opened = []

    def __init__(self, chip, error=None):
        self.chip, self.error = chip, error
        self.state = self.mode = 0
        self.lines_seen, self.modes_seen, self.rxen_at = [], [], []
        self.closed = 0
        self.gone = False

    def make(self, bus, address):
        if self.error is not None:
            raise self.error
        Bridge.opened.append((bus, address))
        return self

    def lines(self, state, mode):
        if self.gone:
            raise ch341.UsbError(ch341.NO_DEVICE)
        assert mode in (usbstick.DIRECTIONS, usbstick.PROBE, 0) and not mode & (usbstick.BUSY | usbstick.DIO1)
        self.state, self.mode = state & 0x3F, mode
        self.lines_seen.append(self.state)
        self.modes_seen.append(mode)

    def pins(self):
        if self.gone:
            raise ch341.UsbError(ch341.NO_DEVICE)
        chip, bits = self.chip, 0
        if chip.busy:
            bits |= usbstick.BUSY
        if chip._due is not None:
            polls, due = chip._due
            chip._due = (polls - 1, due) if polls > 0 else None
            if polls <= 0:
                chip.irq |= due
        if chip.irq & chip.dio_mask:
            bits |= usbstick.DIO1
        return bits

    def spi(self, data):
        if self.gone:
            raise ch341.UsbError(ch341.NO_DEVICE)
        assert not self.state & usbstick.CS, "chip select is low for the whole transfer"
        self.rxen_at.append((data[0], bool(self.state & usbstick.RXEN)))
        return bytes(self.chip.transfer(list(data)))

    def close(self):
        self.closed += 1


def stick_radio(monkeypatch, tmp_path, stick=MESHSTICK, **kwargs):
    chip = Chip(monkeypatch, tmp_path)
    chip.registers[0x0740] = usbstick.SYNC_AT_RESET
    monkeypatch.setattr(usbstick.time, "sleep", lambda seconds: None)
    device = Bridge(chip, **kwargs)
    radio = usbstick.UsbRadio(stick, device=device.make, find=lambda: [stick])
    return chip, device, radio


def test_a_stick_is_told_exactly_what_the_cap_is_told_but_its_own_tcxo(monkeypatch, tmp_path):
    chip, device, radio = stick_radio(monkeypatch, tmp_path)
    radio.open(US[0])
    radio.tune(US[1])
    chip.packet, chip.irq = bytes(range(40)), 0x0002
    heard = radio.receive(0)
    radio.alive()
    radio.close()
    (tmp_path / "cap").mkdir()
    cap_chip = Chip(monkeypatch, tmp_path / "cap")
    cap = cap_chip.radio().open(US[0])
    cap.tune(US[1])
    cap_chip.packet, cap_chip.irq = bytes(range(40)), 0x0002
    assert cap.receive(0) == heard and heard[0] == bytes(range(40))
    cap.alive()
    cap.close()
    expected = [b"\x1d\x07\x40\x00\x00\x00"] + [frame.replace(b"\x97\x06", b"\x97\x02") if frame[0] == 0x97 else
                                                frame for frame in cap_chip.frames]
    assert chip.frames == expected
    assert b"\x97\x02\x00\x01\x40" in chip.frames, "1.8 V on DIO3, as meshtasticd sets these sticks"
    assert not set(chip.sent) & sx1262.TX_COMMANDS
    assert device.closed == 1 and device.lines_seen[-1] == usbstick.IDLE, "chip select up and RX enable off"


def test_the_rx_enable_is_on_only_while_the_radio_listens(monkeypatch, tmp_path):
    chip, device, radio = stick_radio(monkeypatch, tmp_path)
    radio.open(US[0])
    states = dict()
    for opcode, rxen in device.rxen_at:
        states.setdefault(opcode, set()).add(rxen)
    assert states[0x82] == {True} and states[0x80] == {False}
    assert device.state & usbstick.RXEN, "listening: the receive path is open"
    radio.close()
    assert not device.state & usbstick.RXEN


def test_an_older_meshstick_has_no_rx_enable_line_to_drive(monkeypatch, tmp_path):
    old = MESHSTICK._replace(product="MESHSTICK", kind="meshstick-v1")
    chip, device, radio = stick_radio(monkeypatch, tmp_path, stick=old)
    radio.open(US[0])
    assert not any(state & usbstick.RXEN for state in device.lines_seen)
    radio.close()


def test_a_ch341_that_is_not_a_lora_stick_is_only_read_and_left_alone(monkeypatch, tmp_path):
    chip, device, radio = stick_radio(monkeypatch, tmp_path)
    chip.registers[0x0740] = b"\x00\x00"
    with pytest.raises(sx1262.RadioError) as raised:
        radio.open(US[0])
    assert str(raised.value) == sx1262.ABSENT
    assert chip.frames == [b"\x1d\x07\x40\x00\x00\x00"], "a read, and nothing written"
    assert device.closed == 1


@pytest.mark.parametrize("error, state", [
    (ch341.UsbError(ch341.ACCESS), sx1262.DENIED), (ch341.UsbError(ch341.BUSY), sx1262.BUSY_ELSEWHERE),
    (ch341.UsbError(ch341.NO_DEVICE), sx1262.ABSENT), (ch341.Missing(), sx1262.MISSING),
    (ch341.UsbError(ch341.IO), sx1262.ABSENT)])
def test_a_stick_that_cannot_be_opened_says_why(monkeypatch, tmp_path, error, state):
    chip, device, radio = stick_radio(monkeypatch, tmp_path, error=error)
    with pytest.raises(sx1262.RadioError) as raised:
        radio.open(US[0])
    assert str(raised.value) == state and chip.frames == []


def test_a_stick_no_longer_plugged_in_is_not_opened(monkeypatch, tmp_path):
    chip, device, radio = stick_radio(monkeypatch, tmp_path)
    radio.find = lambda: []
    with pytest.raises(sx1262.RadioError) as raised:
        radio.open(US[0])
    assert str(raised.value) == sx1262.ABSENT and chip.frames == []


def test_a_stick_pulled_out_while_listening_is_gone_not_broken(monkeypatch, tmp_path):
    chip, device, radio = stick_radio(monkeypatch, tmp_path)
    radio.open(US[0])
    device.gone = True
    for step in (lambda: radio.receive(0), radio.alive, lambda: radio.tune(US[1])):
        with pytest.raises(sx1262.RadioError) as raised:
            step()
        assert str(raised.value) == sx1262.ABSENT
    with pytest.raises(sx1262.RadioError):
        radio.close()           # the listener lets that go: what matters is that the bridge is let go too
    assert device.closed == 1 and radio._resources is None


def test_a_meshtoad_sends_lower_for_its_amplifier_and_the_usb_port(monkeypatch, tmp_path):
    chip, device, radio = stick_radio(monkeypatch, tmp_path, stick=MESHTOAD)
    chip.registers[0x0889] = b"\xfb"
    radio.open(US[0])
    result, _ = radio.transmit(bytes(range(20)), US[0], 30, wait=lambda seconds: False)
    assert result == sx1262.SENT and chip.transmitted[-1]["power"] == 10
    assert chip.sent[-len(RESTORE):] == RESTORE
    states = {}
    for opcode, rxen in device.rxen_at:
        states.setdefault(opcode, set()).add(rxen)
    assert states[0x83] == {False}, "the receive path is shut while it sends"
    radio.close()
    (tmp_path / "stick").mkdir()
    stick_chip, _, meshstick = stick_radio(monkeypatch, tmp_path / "stick")
    stick_chip.registers[0x0889] = b"\xfb"
    meshstick.open(US[0])
    meshstick.transmit(bytes(range(20)), US[0], 14, wait=lambda seconds: False)
    assert stick_chip.transmitted[-1]["power"] == 14
    meshstick.close()


def test_the_stick_modules_never_send_by_themselves():
    for module in (ch341, usbstick, radios):
        assert inspect.getsource(module).count(".transmit(") == 0


def test_the_cap_still_waits_on_dio1_as_often_as_before():
    assert sx1262.CapRadio.poll == sx1262.POLL and sx1262.CapRadio.max_dbm == sx1262.MAX_DBM
    assert sx1262.CapRadio.tx_gain == 0 and sx1262.CapRadio.tcxo == b"\x06\x00\x01\x40"


# Finding sticks in sysfs.

def usb_device(root, name, vendor="1a86", product="5512", busnum=1, devnum=5, name_text="MESHSTICK 1262",
               serial="26073697"):
    folder = root / name
    folder.mkdir(parents=True)
    for field, value in (("idVendor", vendor), ("idProduct", product), ("busnum", busnum), ("devnum", devnum),
                         ("product", name_text), ("serial", serial)):
        if value is not None:
            (folder / field).write_text("%s\n" % value)
    return folder


def test_sticks_are_found_in_sysfs_without_being_opened(tmp_path):
    root = tmp_path / "usb"
    usb_device(root, "1-1.2", devnum=7, name_text="MESHTOAD", serial=None)
    usb_device(root, "1-1.1")
    usb_device(root, "1-1.3", product="7523")
    if os.name != "nt":
        usb_device(root, "1-1.1:1.0")
    usb_device(root, "1-1.4", devnum=9, name_text=None)
    usb_device(root, "usb1", vendor="1d6b", product="0002")
    found = usbstick.find(root)
    assert [(s.port, s.address, s.product, s.serial, s.kind) for s in found] == [
        ("1-1.1", 5, "MESHSTICK 1262", "26073697", "meshstick"), ("1-1.2", 7, "MESHTOAD", "", "meshtoad"),
        ("1-1.4", 9, "", "26073697", "unknown")]
    assert usbstick.find(tmp_path / "nothing") == []


def test_each_stick_is_known_by_its_name():
    assert usbstick.kind_of("MESHSTICK 1262") == "meshstick" and usbstick.kind_of("MESHSTICK") == "meshstick-v1"
    assert usbstick.kind_of("MeshToad") == "meshtoad" and usbstick.kind_of("") == "unknown"
    assert usbstick.KINDS["meshstick"].max_dbm == 22 and usbstick.KINDS["meshtoad"].max_dbm == 10
    assert usbstick.label(MESHTOAD) == "MeshToad" and usbstick.label(None) == "LoRa stick"


# The cap or the stick.

NOT_LORA = "not a LoRa radio"     # a StickRadio error: the device answered, and not as a radio


class StickRadio(FakeRadio):
    made = []

    def __init__(self, stick, error=None):
        super().__init__(error=error)
        self.stick = stick
        StickRadio.made.append(self)

    def open(self, profile=None):
        if self.error == NOT_LORA:
            raise usbstick.NotLora()
        return super().open(profile)


def lora(cap, sticks, error=None):
    StickRadio.made = []
    return radios.Lora(cap, find=lambda: list(sticks), radio_class=lambda stick: StickRadio(stick, error))


def test_with_the_cap_found_a_stick_is_never_opened():
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [MESHSTICK])
    either.start()
    either.wait(1)
    assert either.kind == "cap" and either.found and either.label == "LoRa cap"
    assert either.radio() is cap.the_radio and StickRadio.made == []
    assert either.look_again() is False and StickRadio.made == []


def test_without_a_cap_the_stick_is_looked_at_once_and_used():
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [MESHSTICK])
    either.start()
    either.wait(1)
    assert either.kind == "stick" and either.found and either.label == "MeshStick"
    assert len(StickRadio.made) == 1 and StickRadio.made[0].closed == 1, "the look let it go again"
    radio = either.radio()
    assert isinstance(radio, StickRadio) and radio.stick == MESHSTICK
    assert either.cardputer


def test_while_the_cap_is_looked_for_the_stick_waits_and_is_looked_at_once_the_cap_is_not_there():
    cap = FakeCap(sx1262.CHECKING)
    either = lora(cap, [MESHSTICK])
    either.start()
    either.wait(1)
    assert StickRadio.made == [] and either.state == sx1262.CHECKING
    cap.state = sx1262.ABSENT
    assert either.look_again() is True
    either.wait(1)
    assert either.kind == "stick" and either.found and len(StickRadio.made) == 1


def test_without_either_nothing_is_there():
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [])
    either.start()
    assert either.kind == "cap" and either.state == sx1262.ABSENT and either.radio() is cap.the_radio


def test_a_stick_that_does_not_answer_is_not_opened_again_until_plugged_in_again(monkeypatch):
    clock = [0.0]
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [MESHSTICK], error=NOT_LORA)
    either.clock = lambda: clock[0]
    either.start()
    either.wait(1)
    assert either.state == sx1262.ABSENT and len(StickRadio.made) == 1
    clock[0] += 60
    assert either.look_again() is False and len(StickRadio.made) == 1
    replugged = MESHSTICK._replace(address=6)
    either._find = lambda: [replugged]
    clock[0] += 60
    assert either.look_again() is True
    either.wait(1)
    assert len(StickRadio.made) == 2


def test_a_stick_held_by_another_app_says_so_and_is_looked_at_again_later():
    clock = [0.0]
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [MESHSTICK], error=sx1262.BUSY_ELSEWHERE)
    either.clock = lambda: clock[0]
    either.start()
    either.wait(1)
    assert either.state == sx1262.BUSY_ELSEWHERE
    assert either.look_again() is False, "only a stick not found is looked for again"


def test_a_stick_pulled_out_while_nothing_listens_is_noticed():
    clock = [0.0]
    sticks = [MESHSTICK]
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, sticks)
    either._find = lambda: list(sticks)
    either.clock = lambda: clock[0]
    either.start()
    either.wait(1)
    assert either.found
    sticks.clear()
    either.refresh()
    assert either.state != sx1262.ABSENT, "sysfs is read at most every 2 seconds"
    clock[0] += radios.SCAN_SECONDS
    either.refresh()
    assert either.state == sx1262.ABSENT and either.kind == "cap"


def test_off_in_settings_leaves_the_stick_alone():
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [MESHSTICK])
    either.start(False)
    assert either.state == sx1262.OFF and StickRadio.made == [] and either.look_again() is False
    either.state = sx1262.CHECKING
    either.start()
    either.wait(1)
    assert either.found


def test_the_listener_goes_on_with_the_stick_when_the_cap_is_pulled_off(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "REPLUG_SECONDS", 0.05)
    monkeypatch.setattr(mesh, "ALIVE_SECONDS", 0.0)
    sticks = []
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, sticks)
    either._find = lambda: list(sticks)
    listener = mesh.Listener(tmp_path, Gps(FIX), either.radio, US, clock=lambda: NOW)
    told = []

    def presence(present):
        told.append(present)
        either.state = sx1262.FOUND if present else sx1262.ABSENT
    listener.presence = presence
    listener.start(NOW)
    try:
        wait_for(lambda: listener.state == mesh.LISTENING)
        sticks.append(MESHSTICK)
        cap.the_radio.alive_error = sx1262.ABSENT
        cap.the_radio.error = sx1262.ABSENT
        wait_for(lambda: told == [False, True])
        assert listener.state == mesh.LISTENING and either.kind == "stick" and either.found
        assert cap.state == sx1262.ABSENT and StickRadio.made and StickRadio.made[-1].opened
        sticks.clear()
        StickRadio.made[-1].alive_error = sx1262.ABSENT
        cap.the_radio.alive_error = cap.the_radio.error = None
        wait_for(lambda: told == [False, True, False, True])
        assert listener.state == mesh.LISTENING and either.kind == "cap" and cap.state == sx1262.FOUND
    finally:
        listener.stop()


def test_anything_else_is_still_the_caps():
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [])
    assert either.the_radio is cap.the_radio and either.started == []
    either.state = sx1262.CHECKING
    assert cap.state == sx1262.CHECKING
    either.cardputer = False
    either.the_radio = FakeRadio()
    assert cap.cardputer is False and either.radio() is cap.the_radio and not either.cardputer


def test_a_diy_pi_never_uses_a_stick_as_it_has_no_lora_at_all():
    cap = FakeCap(sx1262.ABSENT)
    cap.cardputer = False
    either = lora(cap, [MESHSTICK])
    either.start()
    either.wait(1)
    assert either.stick is None and either.kind == "cap" and StickRadio.made == [] and not either.cardputer
    assert either.look_again() is False and StickRadio.made == []


def test_usb_only_host_detects_unplugs_and_recovers_without_cap_gpio():
    cap = sx1262.Cap(cardputer=False)
    sticks = [MESHSTICK]
    either = radios.Lora(cap, find=lambda: list(sticks), radio_class=StickRadio, usb_supported=True)
    cap.radio = lambda: pytest.fail("USB-only host tried Cardputer GPIO")
    either.start()
    either.wait(1)
    assert not either.cardputer and either.found and either.kind == "stick"
    radio = either.radio()
    radio.open(US[0])
    radio.close()
    sticks.clear()
    absent = either.radio()
    with pytest.raises(sx1262.RadioError, match=sx1262.ABSENT):
        absent.open(US[0])
    absent.close()
    sticks.append(MESHSTICK)
    radio = either.radio()
    radio.open(US[0])
    radio.close()
    assert either.found


def test_usb_only_host_can_start_empty_and_find_a_later_stick():
    cap = sx1262.Cap(cardputer=False)
    sticks = []
    clock = [0]
    either = radios.Lora(cap, find=lambda: list(sticks), radio_class=StickRadio,
                         clock=lambda: clock[0], usb_supported=True)
    either.start()
    assert not either.found and either.label == "USB LoRa"
    sticks.append(MESHSTICK)
    clock[0] = 3
    assert either.look_again()
    either.wait(1)
    assert either.found and either.label == "MeshStick"


def test_usb_only_host_ignores_imported_top_port_configuration():
    from quartermaster.lora.topusb import TopUsb
    cap = sx1262.Cap(cardputer=False)
    cap.radio = lambda: pytest.fail("USB-only host probed Cardputer GPIO")
    port = TopUsb(cap, switch=lambda _: pytest.fail("USB-only host switched Cardputer pins"))
    port.set(True)
    port.wait(1)
    port.sync()
    assert not port.on and port._probe is None


# What the review of the first version found.

def test_an_unknown_ch341_is_read_before_it_is_reset_and_left_alone_when_it_is_no_radio(monkeypatch, tmp_path):
    unknown = MESHSTICK._replace(product="USB UART-LPT", kind="unknown")
    chip, device, radio = stick_radio(monkeypatch, tmp_path, stick=unknown)
    chip.registers[0x0740] = b"\xff\xff"
    with pytest.raises(sx1262.RadioError) as raised:
        radio.open(US[0])
    assert str(raised.value) == sx1262.ABSENT
    assert chip.frames == [b"\x1d\x07\x40\x00\x00\x00"], "a read, and nothing written"
    assert all(not mode & (usbstick.RESET | usbstick.RXEN) for mode in device.modes_seen), \
        "never reset, and the RX enable never driven"
    assert device.modes_seen[-1] == 0, "every line it was given is an input again"
    assert device.closed == 1


def test_an_unknown_ch341_with_a_radio_on_it_is_used_as_a_stick(monkeypatch, tmp_path):
    unknown = MESHSTICK._replace(product="", kind="unknown")
    chip, device, radio = stick_radio(monkeypatch, tmp_path, stick=unknown)
    chip.registers[0x0740] = b"\x24\xb4"        # left as Meshtastic set it: read before the reset
    seen = []
    transfer = chip.transfer

    def watch(data):
        if data[:3] == [0x1D, 0x07, 0x40] and not seen:
            seen.append(bytes(chip.registers[0x0740]))
            chip.registers[0x0740] = usbstick.SYNC_AT_RESET     # what the reset after the read gives
        return transfer(data)
    chip.transfer = watch
    radio.open(US[0])
    assert seen[0] == b"\x24\xb4" and radio.max_dbm == 10
    radio.close()


def test_a_lora_sync_word_is_two_bytes_that_each_end_in_4():
    for sync in (b"\x14\x24", b"\x24\xb4", b"\x34\x44"):
        assert usbstick.looks_like_lora(sync)
    for sync in (b"\x00\x00", b"\xff\xff", b"\x14", b"\x14\x25", b"\xa2\xa2"):
        assert not usbstick.looks_like_lora(sync)


def fail_next_open(radio):
    """Make the next open of a fake radio fail once, as a cap that misses one answer."""
    name = "_open_untold" if hasattr(radio, "_open_untold") else "open"
    real, misses = getattr(radio, name), []

    def open_once_failing(profile=None):
        if not misses:
            misses.append(1)
            raise sx1262.RadioError(sx1262.ABSENT)
        return real(profile)
    setattr(radio, name, open_once_failing)
    return misses


def test_a_cap_that_misses_once_is_not_given_up_for_a_usb_device_that_is_no_radio(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "REPLUG_SECONDS", 0.05)
    monkeypatch.setattr(mesh, "ALIVE_SECONDS", 0.0)
    cap = FakeCap(sx1262.FOUND)
    programmer = MESHSTICK._replace(product="USB UART-LPT", kind="unknown")
    either = lora(cap, [programmer], error=NOT_LORA)
    either.start()
    either.wait(1)
    assert StickRadio.made == []
    listener = mesh.Listener(tmp_path, Gps(FIX), either.radio, US, clock=lambda: NOW)
    told = []

    def presence(present):
        told.append(present)
        either.state = sx1262.FOUND if present else sx1262.ABSENT
    listener.presence = presence
    listener.start(NOW)
    try:
        wait_for(lambda: listener.state == mesh.LISTENING)
        misses = fail_next_open(cap.the_radio)
        cap.the_radio.alive_error = sx1262.ABSENT
        wait_for(lambda: told == [False])
        cap.the_radio.alive_error = None
        wait_for(lambda: told == [False, True])
        assert misses == [1], "one open of the cap failed before it came back"
        assert listener.state == mesh.LISTENING and cap.state == sx1262.FOUND
        assert either.kind == "cap" and either.found and either.label == "LoRa cap"
        assert len(StickRadio.made) <= 1, "the device that is no radio was opened once at most"
        time.sleep(0.3)
        assert len(StickRadio.made) <= 1
    finally:
        listener.stop()


def test_a_stick_that_cannot_be_opened_takes_turns_with_the_cap():
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [MESHSTICK], error=sx1262.BUSY_ELSEWHERE)
    first = either.radio()
    assert isinstance(first, StickRadio)
    with pytest.raises(sx1262.RadioError):
        first.open()
    cap.the_radio.error = sx1262.ABSENT
    second = either.radio()
    assert second is cap.the_radio
    with pytest.raises(sx1262.RadioError):
        second.open()
    assert isinstance(either.radio(), StickRadio), "held elsewhere is no reason to give the stick up"


def test_with_lora_on_a_usb_device_that_is_no_radio_is_not_opened_again():
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [MESHSTICK], error=NOT_LORA)
    either.start()
    either.wait(1)
    assert len(StickRadio.made) == 1
    for _ in range(5):
        assert either.radio() is cap.the_radio
    assert len(StickRadio.made) == 1


def test_a_second_stick_is_used_when_the_first_is_no_radio():
    cap = FakeCap(sx1262.ABSENT)
    programmer = MESHSTICK._replace(product="USB UART-LPT", kind="unknown")
    clock = [0.0]
    StickRadio.made = []

    def make(stick):
        return StickRadio(stick, NOT_LORA if stick is programmer else None)
    either = radios.Lora(cap, find=lambda: [programmer, MESHTOAD], radio_class=make, clock=lambda: clock[0])
    either.start()
    either.wait(1)
    assert [radio.stick for radio in StickRadio.made] == [programmer]
    clock[0] += radios.SCAN_SECONDS
    assert either.look_again() is True
    either.wait(1)
    assert either.stick == MESHTOAD and either.found and either.label == "MeshToad"
    assert isinstance(either.radio(), StickRadio) and StickRadio.made[-1].stick == MESHTOAD


def test_a_stick_swapped_for_another_while_nothing_listens_is_looked_at_afresh():
    clock = [0.0]
    sticks = [MESHSTICK]
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, sticks)
    either._find = lambda: list(sticks)
    either.clock = lambda: clock[0]
    either.start()
    either.wait(1)
    assert either.found and len(StickRadio.made) == 1
    sticks[:] = [MESHTOAD]
    clock[0] += radios.SCAN_SECONDS
    either.refresh()
    assert either.state == sx1262.ABSENT and either.label == "MeshToad"
    assert either.look_again() is True
    either.wait(1)
    assert either.found and StickRadio.made[-1].stick == MESHTOAD


def test_a_stick_plugged_in_later_stays_absent_while_it_is_looked_at_so_it_is_announced():
    clock = [0.0]
    sticks = []
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, sticks)
    either._find = lambda: list(sticks)
    either.clock = lambda: clock[0]
    either.start()
    sticks.append(MESHSTICK)
    clock[0] += radios.SCAN_SECONDS
    states = []
    real = either._radio_class

    def make(stick):
        states.append(either.state)
        return real(stick)
    either._radio_class = make
    assert either.look_again() is True
    either.wait(1)
    assert states == [sx1262.ABSENT] and either.found


def test_a_cap_that_misses_once_is_opened_again_first_even_with_a_busy_stick_beside_it(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "REPLUG_SECONDS", 0.05)
    monkeypatch.setattr(mesh, "ALIVE_SECONDS", 0.0)
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [MESHSTICK], error=sx1262.BUSY_ELSEWHERE)
    clock = [0.0]
    either.clock = lambda: clock[0]
    either.start()
    listener = mesh.Listener(tmp_path, Gps(FIX), either.radio, US, clock=lambda: NOW)
    told = []

    def presence(present):
        told.append(present)
        either.state = sx1262.FOUND if present else sx1262.ABSENT
    listener.presence = presence
    listener.start(NOW)
    try:
        wait_for(lambda: listener.state == mesh.LISTENING)
        clock[0] += radios.CAP_SETTLE_SECONDS     # it has listened for a while
        misses = fail_next_open(cap.the_radio)
        cap.the_radio.alive_error = sx1262.ABSENT
        wait_for(lambda: told == [False])
        cap.the_radio.alive_error = None
        wait_for(lambda: told == [False, True])
        assert misses == [1], "one open of the cap failed before it came back"
        assert listener.state == mesh.LISTENING and cap.state == sx1262.FOUND
        assert either.kind == "cap" and either.found and either.label == "LoRa cap"
        assert StickRadio.made == [], "the cap that answered last was opened again before the stick was tried"
    finally:
        listener.stop()


@pytest.mark.parametrize("stick_error", [None, sx1262.BUSY_ELSEWHERE, sx1262.DENIED, sx1262.MISSING])
def test_a_cap_fitted_later_is_still_looked_for_whatever_the_stick_says(stick_error):
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [MESHSTICK], error=stick_error)
    either.start()
    either.wait(1)
    assert either.kind == "stick" and either.wants_look()
    either.look_again()
    assert cap.looked_again == 1


def test_a_stick_that_waited_for_the_caps_first_look_is_looked_at_as_part_of_the_start():
    clock = [0.0]
    cap = FakeCap(sx1262.CHECKING)
    either = lora(cap, [MESHSTICK])
    either.clock = lambda: clock[0]
    either.start()
    cap.state = sx1262.ABSENT
    states = []
    real = either._radio_class

    def make(stick):
        states.append(either.state)
        return real(stick)
    either._radio_class = make
    assert either.look_again() is True
    either.wait(1)
    assert states == [sx1262.CHECKING] and either.found


@pytest.mark.parametrize("cap_state", [sx1262.DENIED, sx1262.BUSY_ELSEWHERE, sx1262.MISSING, sx1262.ABSENT])
def test_a_usb_device_that_is_no_radio_never_hides_what_the_cap_says(cap_state):
    cap = FakeCap(cap_state)
    programmer = MESHSTICK._replace(product="USB UART-LPT", kind="unknown")
    either = lora(cap, [programmer], error=NOT_LORA)
    either.start()
    either.wait(1)
    assert either.kind == "cap" and either.state == cap_state and either.label == "LoRa cap"
    assert either.stick_failed


def test_a_cap_pulled_off_beside_a_busy_stick_is_still_waited_for_as_often_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "REPLUG_SECONDS", 0.05)
    monkeypatch.setattr(mesh, "ALIVE_SECONDS", 0.0)
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [MESHSTICK], error=sx1262.BUSY_ELSEWHERE)
    either.start()
    listener = mesh.Listener(tmp_path, Gps(FIX), either.radio, US, clock=lambda: NOW, retry=30.0)
    told = []

    def presence(present):
        told.append(present)
        either.state = sx1262.FOUND if present else sx1262.ABSENT
    listener.presence = presence
    listener.start(NOW)
    try:
        wait_for(lambda: listener.state == mesh.LISTENING)
        cap.the_radio.alive_error = cap.the_radio.error = sx1262.ABSENT
        wait_for(lambda: len(StickRadio.made) >= 2)
        assert listener.state == mesh.REMOVED, "a stick held elsewhere does not slow the wait for the cap"
        assert either.kind == "cap" and either.label == "LoRa cap"
        cap.the_radio.alive_error = cap.the_radio.error = None
        wait_for(lambda: told == [False, True])
        assert listener.state == mesh.LISTENING and cap.state == sx1262.FOUND and either.found
    finally:
        listener.stop()


def test_a_stick_pulled_out_while_it_listens_is_still_named_while_it_is_waited_for(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "REPLUG_SECONDS", 0.05)
    monkeypatch.setattr(mesh, "ALIVE_SECONDS", 0.0)
    sticks = [MESHTOAD]
    cap = FakeCap(sx1262.ABSENT)
    cap.the_radio.error = sx1262.ABSENT
    either = lora(cap, sticks)
    either._find = lambda: list(sticks)
    either.start()
    either.wait(1)
    listener = mesh.Listener(tmp_path, Gps(FIX), either.radio, US, clock=lambda: NOW)
    listener.presence = lambda present: setattr(either, "state", sx1262.FOUND if present else sx1262.ABSENT)
    listener.start(NOW)
    try:
        wait_for(lambda: listener.state == mesh.LISTENING)
        assert either.label == "MeshToad"
        sticks.clear()
        StickRadio.made[-1].alive_error = sx1262.ABSENT
        wait_for(lambda: listener.state == mesh.REMOVED)
        time.sleep(0.2)
        assert either.kind == "stick" and either.label == "MeshToad" and not either.found
    finally:
        listener.stop()
    either.refresh()
    assert either.kind == "cap"


def test_nothing_listening_forgets_whose_turn_it_was():
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [MESHSTICK])
    either.radio().open()
    cap.state = sx1262.ABSENT
    either.refresh()
    assert isinstance(either.radio(), StickRadio)


def test_a_cap_taken_off_while_nothing_listened_gives_way_to_a_stick_after_two_misses():
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [MESHSTICK])
    cap.the_radio.error = sx1262.ABSENT
    with pytest.raises(sx1262.RadioError):
        either.radio().open()
    assert cap.state == sx1262.FOUND, "one miss can be a hiccup on the bus"
    second = either.radio()
    assert second is cap.the_radio
    with pytest.raises(sx1262.RadioError):
        second.open()
    assert cap.state == sx1262.ABSENT
    assert isinstance(either.radio(), StickRadio)


def test_a_cap_that_misses_with_no_stick_stays_found_as_before():
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [])
    cap.the_radio.error = sx1262.ABSENT
    with pytest.raises(sx1262.RadioError):
        either.radio().open()
    assert cap.state == sx1262.FOUND


# What the review of the second version found.

def test_a_found_cap_that_misses_once_beside_a_good_stick_is_opened_again_and_stays_the_radio():
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [MESHSTICK])
    cap.the_radio.error = sx1262.ABSENT
    with pytest.raises(sx1262.RadioError):
        either.radio().open()
    cap.the_radio.error = None
    radio = either.radio()
    assert radio is cap.the_radio
    radio.open()
    assert StickRadio.made == [] and cap.state == sx1262.FOUND and either.kind == "cap" and either.found


def test_a_cap_that_lost_its_turn_and_answers_again_is_found_again():
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [MESHSTICK], error=sx1262.BUSY_ELSEWHERE)
    stick = either.radio()
    with pytest.raises(sx1262.RadioError):
        stick.open()
    radio = either.radio()
    assert radio is cap.the_radio
    radio.open()
    assert cap.state == sx1262.FOUND and either.found and either.kind == "cap"


def test_a_cap_that_answered_last_and_goes_is_opened_again_once_before_the_stick():
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [MESHSTICK])
    either.radio().open()
    cap.state = sx1262.ABSENT           # the listener said the cap was pulled off: its first miss
    cap.the_radio.error = sx1262.ABSENT
    radio = either.radio()
    assert radio is cap.the_radio and StickRadio.made == []
    with pytest.raises(sx1262.RadioError):
        radio.open()
    assert isinstance(either.radio(), StickRadio), "a second miss in a row: the stick is next"


def test_a_stick_the_listener_opened_without_a_look_is_found():
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [MESHSTICK])
    assert either.stick_state == sx1262.ABSENT
    radio = either.radio()
    assert isinstance(radio, StickRadio)
    radio.open()
    assert either.kind == "stick" and either.found and either.label == "MeshStick"


@pytest.mark.parametrize("cap_state", [sx1262.DENIED, sx1262.BUSY_ELSEWHERE, sx1262.MISSING])
def test_a_good_stick_is_used_when_the_cap_cannot_listen(cap_state):
    cap = FakeCap(cap_state)
    either = lora(cap, [MESHSTICK])
    either.start()
    either.wait(1)
    assert either.kind == "stick" and either.found and either.label == "MeshStick"
    assert isinstance(either.radio(), StickRadio)


@pytest.mark.parametrize("error", [sx1262.ABSENT, "boom"])
def test_a_stick_that_misses_once_on_usb_is_looked_at_again_not_given_up(error):
    clock = [0.0]
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, [MESHSTICK], error=error)
    either.clock = lambda: clock[0]
    either.start()
    either.wait(1)
    assert not either.found and not either.stick_failed
    StickRadio.made[-1].error = None
    either._radio_class = lambda stick: StickRadio(stick)
    clock[0] += sx1262.LOOK_AGAIN_SECONDS + 1
    assert either.look_again() is True
    either.wait(1)
    assert either.found and either.kind == "stick"


def test_a_stick_that_misses_once_on_usb_while_listening_is_handed_out_again():
    cap = FakeCap(sx1262.ABSENT)
    cap.the_radio.error = sx1262.ABSENT
    either = lora(cap, [MESHSTICK], error=sx1262.ABSENT)
    with pytest.raises(sx1262.RadioError):
        either.radio().open()
    assert not either.stick_failed
    assert either.radio() is cap.the_radio
    with pytest.raises(sx1262.RadioError):
        cap.the_radio.open()
    assert isinstance(either.radio(), StickRadio)


class Probed(Bridge):
    """A CH341 that is not a stick: every line it is given and every transfer is kept, nothing is a radio."""

    def __init__(self, chip, busy=False, answer=b"\xff" * 6):
        super().__init__(chip)
        self.busy, self.answer, self.calls = busy, answer, []

    def lines(self, state, mode):
        self.calls.append(("lines", state, mode))
        self.state, self.mode = state, mode

    def pins(self):
        self.calls.append(("pins",))
        return usbstick.BUSY if self.busy else 0

    def spi(self, data):
        self.calls.append(("spi", bytes(data)))
        return self.answer


@pytest.mark.parametrize("busy", [False, True])
def test_an_unknown_ch341_is_probed_with_only_chip_select_clock_and_data_and_then_left_as_inputs(
        monkeypatch, tmp_path, busy):
    unknown = MESHSTICK._replace(product="USB UART-LPT", kind="unknown")
    chip = Chip(monkeypatch, tmp_path)
    monkeypatch.setattr(usbstick.time, "sleep", lambda seconds: None)
    device = Probed(chip, busy=busy)
    radio = usbstick.UsbRadio(unknown, device=device.make, find=lambda: [unknown])
    with pytest.raises(usbstick.NotLora):
        radio.open(US[0])
    driven = [call for call in device.calls if call[0] == "lines"]
    assert all(not mode & (usbstick.RESET | usbstick.RXEN) for _, _, mode in driven), "reset and RX enable untouched"
    assert all(mode in (usbstick.PROBE, 0) for _, _, mode in driven)
    assert driven[0] == ("lines", 0, 0), "every line an input first: a reset left low is let go"
    assert driven[-1] == ("lines", 0, 0), "every line it was given is an input again"
    if busy:
        assert not any(call[0] == "spi" for call in device.calls), "BUSY high after a wake: nothing is read"
    else:
        assert [call for call in device.calls if call[0] == "spi"] == [("spi", b"\x1d\x07\x40\x00\x00\x00")]
    assert device.closed == 1


def test_usb_errors_are_never_taken_for_not_a_radio(monkeypatch, tmp_path):
    chip, device, radio = stick_radio(monkeypatch, tmp_path, error=ch341.UsbError(ch341.TIMEOUT))
    with pytest.raises(sx1262.RadioError) as raised:
        radio.open(US[0])
    assert not isinstance(raised.value, usbstick.NotLora) and str(raised.value) == sx1262.ABSENT


# What the review of the fixes found.

def test_a_stick_plugged_in_during_a_wardrive_takes_over_from_a_cap_that_is_gone():
    clock = [0.0]
    sticks = []
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, sticks)
    either._find = lambda: list(sticks)
    either.clock = lambda: clock[0]
    either._scanned = None
    either.refresh()
    cap.the_radio.error = sx1262.ABSENT
    with pytest.raises(sx1262.RadioError):
        either.radio().open()
    sticks.append(MESHSTICK)
    clock[0] += 30                      # the listener's next try
    with pytest.raises(sx1262.RadioError):
        either.radio().open()
    assert cap.state == sx1262.ABSENT
    assert isinstance(either.radio(), StickRadio)


def test_a_cap_that_opens_and_dies_straight_after_gives_way_to_a_good_stick():
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [MESHSTICK])
    either.radio().open()
    cap.state = sx1262.ABSENT           # the listener heard nothing more: pulled off
    radio = either.radio()
    assert radio is cap.the_radio, "the first time, the cap is opened again"
    radio.open()
    cap.state = sx1262.ABSENT           # and it died again at once
    assert isinstance(either.radio(), StickRadio)


def test_a_cap_that_comes_back_for_good_keeps_its_turn():
    clock = [0.0]
    cap = FakeCap(sx1262.FOUND)
    either = lora(cap, [MESHSTICK])
    either.clock = lambda: clock[0]
    either.radio().open()
    cap.state = sx1262.ABSENT
    either.radio().open()
    clock[0] += radios.CAP_SETTLE_SECONDS + 1
    cap.state = sx1262.ABSENT
    assert either.radio() is cap.the_radio and StickRadio.made == []


def test_while_a_pulled_stick_is_waited_for_the_caps_own_reason_keeps_the_quick_pace():
    sticks = [MESHSTICK]
    cap = FakeCap(sx1262.DENIED)
    cap.the_radio.error = sx1262.DENIED
    either = lora(cap, sticks)
    either._find = lambda: list(sticks)
    either.radio().open()
    sticks.clear()
    radio = either.radio()
    assert radio is cap.the_radio
    with pytest.raises(sx1262.RadioError) as raised:
        radio.open()
    assert str(raised.value) == sx1262.ABSENT, "the listener stays waiting for a radio pulled out, not failed"


def test_the_stick_that_listened_plugged_in_again_without_permission_yet_is_waited_for():
    sticks = [MESHSTICK]
    cap = FakeCap(sx1262.ABSENT)
    either = lora(cap, sticks)
    either._find = lambda: list(sticks)
    either.radio().open()
    again = MESHSTICK._replace(address=9)
    sticks[:] = [again]
    either._radio_class = lambda stick: StickRadio(stick, sx1262.DENIED)
    with pytest.raises(sx1262.RadioError) as raised:
        either.radio().open()
    assert str(raised.value) == sx1262.ABSENT and either.stick_state == sx1262.DENIED


@pytest.mark.parametrize("cap_state", [sx1262.DENIED, sx1262.BUSY_ELSEWHERE, sx1262.MISSING])
def test_a_cap_that_opens_after_saying_it_could_not_is_found(cap_state):
    cap = FakeCap(cap_state)
    either = lora(cap, [MESHSTICK], error=sx1262.BUSY_ELSEWHERE)
    with pytest.raises(sx1262.RadioError):
        either.radio().open()
    radio = either.radio()
    assert radio is cap.the_radio
    radio.open()
    assert cap.state == sx1262.FOUND and either.found and either.kind == "cap"


def test_a_stick_looked_at_long_after_the_cap_was_found_is_not_part_of_the_start():
    cap = FakeCap(sx1262.CHECKING)
    either = lora(cap, [MESHSTICK])
    either.start()
    cap.state = sx1262.FOUND
    either.refresh()
    cap.state = sx1262.ABSENT
    states = []
    real = either._radio_class

    def make(stick):
        states.append(either.state)
        return real(stick)
    either._radio_class = make
    assert either.look_again() is True
    either.wait(1)
    assert states == [sx1262.ABSENT] and either.found
