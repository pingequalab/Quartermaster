"""Offline connection and safety checks. No GPIO opens, USB or live radios."""

import base64
import hashlib
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from quartermaster.nodes import scout_companion_transport as transport


def native(body, prefix=b"@"):
    check = 0
    for value in body:
        check ^= value
    return prefix + body + b"*%02X\n" % check


def fixture_root(tmp_path):
    files = {
        "proc/device-tree/model": b"Raspberry Pi Compute Module 0 Rev 1.0\0",
        "proc/modules": b"",
        "sys/class/leds/ext_usb_gpio_fun/brightness": b"0\n",
        "sys/class/leds/ext_5v_out/brightness": b"1\n",
        "proc/device-tree/soc/gpio@7e200000/spi0_cs_pins/brcm,pins": b"\0\0\0\x08",
        "proc/device-tree/soc/spi@7e204000/spidev@1/status": b"disabled\0",
        "proc/device-tree/gpio-spi-cs/status": b"disabled\0",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (tmp_path / "dev").mkdir()
    driver = tmp_path / "sys/bus/platform/drivers/leds-gpio"
    driver.mkdir(parents=True)
    for name in ("ext_usb_gpio_fun", "ext_5v_out"):
        control = tmp_path / "sys/class/leds" / name
        (control / "device").mkdir()
        (control / "device/driver").symlink_to(driver, target_is_directory=True)
        (control / "max_brightness").write_text("1\n")
        (control / "trigger").write_text("[none] timer heartbeat\n")
    return tmp_path


@pytest.fixture
def posix(monkeypatch):
    # Keep pathlib's platform selection untouched on Windows hosts.
    monkeypatch.setattr(transport, "os", SimpleNamespace(name="posix"))


def test_readonly_preflight_requires_cardputer_and_retains_all_files(tmp_path, posix):
    root = fixture_root(tmp_path)
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(OSError, match="CardputerZero"):
        transport.preflight(root=root)
    assert transport.preflight(cardputer=True, root=root)["pins"] == (7, 22)
    assert before == {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("value", [b"1\n", b"255\n"])
def test_gpio_led_driver_on_readback_is_accepted_without_normalization(tmp_path, posix, value):
    root = fixture_root(tmp_path)
    power = root / "sys/class/leds/ext_5v_out/brightness"
    power.write_bytes(value)
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert transport.preflight(cardputer=True, root=root)["gps_untouched"]
    assert before == {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_preflight_power_optional_validates_switch_and_allows_cold_boot_off(tmp_path, posix):
    root = fixture_root(tmp_path)
    power = root / "sys/class/leds/ext_5v_out/brightness"
    power.write_bytes(b"0\n")
    with pytest.raises(OSError, match="Scout power is off"):
        transport.preflight(cardputer=True, root=root)
    assert transport.preflight(cardputer=True, root=root, require_power=False)["pins"] == (7, 22)

    # Corrupting ext_5v_out trigger or binary state still fails closed even when require_power=False.
    (root / "sys/class/leds/ext_5v_out/trigger").write_text("none [timer]\n")
    with pytest.raises(OSError, match="trigger"):
        transport.preflight(cardputer=True, root=root, require_power=False)
    (root / "sys/class/leds/ext_5v_out/trigger").write_text("[none] timer\n")
    power.write_text("2\n")
    with pytest.raises(OSError, match="state is not verified"):
        transport.preflight(cardputer=True, root=root, require_power=False)


@pytest.mark.parametrize("name", ["ext_usb_gpio_fun", "ext_5v_out"])
@pytest.mark.parametrize("field,value", [
    ("max_brightness", "255"), ("max_brightness", "0"), ("max_brightness", None),
    ("trigger", "none [timer]"), ("trigger", "[none] [timer]"), ("trigger", "none"), ("trigger", None),
    ("brightness", "2"), ("brightness", "-1"), ("brightness", "on"), ("brightness", ""),
    ("brightness", None),
])
def test_both_header_switches_reject_unknown_pwm_or_triggered_states(tmp_path, posix, name, field, value):
    root = fixture_root(tmp_path)
    path = root / "sys/class/leds" / name / field
    if value is None:
        path.unlink()
    else:
        path.write_text(value)
    with pytest.raises(OSError):
        transport.preflight(cardputer=True, root=root)


@pytest.mark.parametrize("name", ["ext_usb_gpio_fun", "ext_5v_out"])
@pytest.mark.parametrize("kind", ["missing", "other", "directory", "dangling"])
def test_header_switch_driver_must_be_bound_gpio_leds(tmp_path, posix, name, kind):
    root = fixture_root(tmp_path)
    path = root / "sys/class/leds" / name / "device/driver"
    path.unlink()
    if kind == "other":
        other = root / "sys/bus/platform/drivers/leds-pwm"
        other.mkdir()
        path.symlink_to(other, target_is_directory=True)
    elif kind == "directory":
        path.mkdir()
    elif kind == "dangling":
        path.symlink_to(root / "absent-driver", target_is_directory=True)
    with pytest.raises(OSError):
        transport.preflight(cardputer=True, root=root)


@pytest.mark.parametrize("name,value", [
    ("proc/device-tree/model", b"Raspberry Pi Zero 2 W Rev 1.0\0"),
    ("sys/class/leds/ext_usb_gpio_fun/brightness", b"1"),
    ("sys/class/leds/ext_usb_gpio_fun/brightness", b"255"),
    ("sys/class/leds/ext_5v_out/brightness", b"0"),
    ("proc/modules", b"rpi_fw_uart 1 0 - Live 0\n"),
    ("proc/device-tree/soc/gpio@7e200000/spi0_cs_pins/brcm,pins", b"\0\0\0\x07"),
    ("proc/device-tree/soc/gpio@7e200000/spi0_cs_pins/brcm,pins", b""),
    ("proc/device-tree/soc/spi@7e204000/spidev@1/status", b"okay\0"),
    ("proc/device-tree/gpio-spi-cs/status", b"okay\0"),
    ("dev/ttyRFU0", b""),
])
def test_preflight_refuses_each_pin_conflict(tmp_path, posix, name, value):
    root = fixture_root(tmp_path)
    (root / name).write_bytes(value)
    with pytest.raises(OSError):
        transport.preflight(cardputer=True, root=root)


@pytest.mark.parametrize("compatible", [b"raspberrypi,firmware-uart\0", b"rpi,fw-uart\0"])
def test_enabled_firmware_uart_is_not_accepted_just_because_device_absent(tmp_path, posix, compatible):
    root = fixture_root(tmp_path)
    node = root / "proc/device-tree/soc/serial@7e000000"
    node.mkdir()
    (node / "compatible").write_bytes(compatible)
    with pytest.raises(OSError, match="device tree"):
        transport.preflight(cardputer=True, root=root)
    (node / "status").write_bytes(b"disabled\0")
    transport.preflight(cardputer=True, root=root)


def test_unapproved_open_never_runs_preflight_or_launches_process(monkeypatch):
    def forbidden(**_):
        pytest.fail("unapproved profile reached GPIO preflight")
    monkeypatch.setattr(transport, "preflight", forbidden)
    for cardputer, approved in [(False, True), (True, False), (1, True)]:
        with pytest.raises(OSError, match="approved"):
            transport.open_port(cardputer=cardputer, approved_profile=SimpleNamespace(accepted=approved))


def test_fragmented_records_are_delivered_whole_with_first_fragment_time():
    now = [1.0]
    buf = transport.RecordBuffer(lambda: now[0])
    first, second = native(b"H,1,2,idle"), native(b"A,1,STOP,ok")
    assert not buf.feed(first[:4])
    now[0] = 1.2
    assert buf.feed(first[4:] + second) == [(first, 1.0), (second, 1.2)]


def test_incomplete_line_and_oversize_are_terminal_not_salvaged():
    now = [1.0]
    buf = transport.RecordBuffer(lambda: now[0])
    buf.feed(b"@H,")
    now[0] = 3.1
    with pytest.raises(OSError, match="timed out"):
        buf.feed(b"")
    buf = transport.RecordBuffer()
    with pytest.raises(OSError, match="limit"):
        for _ in range(100):
            buf.feed(b"x" * 64)


def test_bad_checksum_is_rejected_and_non_native_startup_notice_ignored():
    buf = transport.RecordBuffer()
    assert not buf.feed(b"Companion ready\n")
    with pytest.raises(ValueError):
        buf.feed(b"@H,1,2,idle*00\n")


class FakeProcess:
    def __init__(self):
        self.stdin, self.stdout = io.BytesIO(), io.BytesIO()
        self.dead = False
        self.terminated = 0

    def poll(self):
        return 0 if self.dead else None

    def terminate(self):
        self.dead = True
        self.terminated += 1

    def wait(self, timeout):
        return 0


def port_without_reader(monkeypatch, now=4.0):
    monkeypatch.setattr(threading.Thread, "start", lambda _: None)
    process = FakeProcess()
    return transport.CompanionPort(process, monotonic=lambda: now)


def test_records_never_guess_gps_from_arrival_and_queue_expiry_is_explicit(monkeypatch):
    port = port_without_reader(monkeypatch)
    line = native(b"W,1,0,00:11:22:33:44:55,-50,36,5180,3,4,4,0,74657374")
    port._records.append((line, 3.0))
    found, meta = port.read_node_record()
    assert found == line and meta["position_unknown"] is True
    assert "observation_age_at_monotonic" not in meta
    port._records.append((line, 1.0))
    with pytest.raises(OSError, match="backlog"):
        port.read_node_record()
    assert not port._records


def test_successful_write_requires_exact_worker_confirmation(monkeypatch):
    port = port_without_reader(monkeypatch)
    line = native(b"STOP", b"#")
    port._replies.put({"kind": "written", "id": 1})
    assert port.write(line) == len(line)
    request = json.loads(port.process.stdin.getvalue())
    assert request["id"] == 1 and not port.closed


def test_wrong_receipt_aborts_without_replaying_command(monkeypatch):
    port = port_without_reader(monkeypatch)
    line = native(b"STOP", b"#")
    port._replies.put({"kind": "written", "id": 99})
    with pytest.raises(OSError, match="acknowledgement"):
        port.write(line)
    assert port.closed and port.process.terminated == 1 and port._next == 1


def test_close_is_idempotent_and_drops_prior_session_records(monkeypatch):
    port = port_without_reader(monkeypatch)
    port._records.append((native(b"H,1,2,idle"), 3.0))
    port.close()
    port.close()
    assert not port._records and port.process.terminated == 1
    with pytest.raises(OSError):
        port.read_node_record()


def test_only_valid_scan_and_hub_commands_are_accepted():
    assert transport.CompanionPort.accepts(native(b"HUB", b"#"))
    assert transport.CompanionPort.accepts(native(b"PAIR,10", b"#"))
    assert not transport.CompanionPort.accepts(native(b"DEAUTH", b"#"))
    assert not transport.CompanionPort.accepts(native(b"STOP", b"#") * 2)


def test_partial_serial_read_does_not_consume_a_record(monkeypatch):
    port = port_without_reader(monkeypatch)
    line = native(b"H,1,2,idle")
    port._records.append((line, 3.0))
    port._available.set()
    assert port.read(1) == b"" and port.in_waiting == len(line)
    assert port.read(len(line)) == line and port.in_waiting == 0


@pytest.mark.parametrize("bad", [[], "record", {"kind": "status", "counters": {"rx": -1}, "at": 3.0},
                                 {"kind": "status", "counters": {}, "at": 50.0}])
def test_malformed_worker_messages_abort_instead_of_silently_stopping_reader(monkeypatch, bad):
    port = port_without_reader(monkeypatch)
    port.process.stdout = io.BytesIO(json.dumps(bad).encode() + b"\n")
    port._receive()
    assert port.closed and port.failure_reason == "reply-interrupted"
    assert port._available.is_set() and port.process.terminated == 1


def test_status_has_verified_sample_time_and_empty_wait_is_bounded(monkeypatch):
    port = port_without_reader(monkeypatch)
    message = {"kind": "status", "at": 3.5, "counters": {"rx_bytes": 15}}
    port.process.stdout = io.BytesIO(json.dumps(message).encode() + b"\n")
    port._receive()
    assert port.status_snapshot()["sampled_at"] == 3.5
    assert port.status_snapshot()["rx_bytes"] == 15
    port = port_without_reader(monkeypatch)
    assert port.read_node_record() == (b"", None)
    assert port.empty_polls == 1


def test_full_consumer_queue_is_terminal_without_drop_oldest(monkeypatch):
    port = port_without_reader(monkeypatch)
    line = native(b"H,1,2,idle")
    port._records.extend([(line, 3.0)] * transport.MAX_RECORDS)
    message = {"kind": "record", "at": 3.5, "line": base64.b64encode(line).decode()}
    port.process.stdout = io.BytesIO(json.dumps(message).encode() + b"\n")
    port._receive()
    assert port.closed and len(port._records) == transport.MAX_RECORDS
    assert port._records[0][1] == 3.0


def test_upstream_source_stays_separate_and_documented():
    base = Path(transport.__file__).parents[1] / "vendor/pingequa_sync2w"
    assert "PINGEQUA Lab" in (base / "LICENSE").read_text()
    origin = (base / "ORIGIN.md").read_text()
    assert "b529da7fcae00802cc6e989720292a28fb4833b4" in origin
    text = Path(transport.__file__).read_text()
    assert "--unload-rfu" not in text and "--enforce-ext-usb-zero" not in text
    worker_src = (base / "qm_sync2w_worker.c").read_text()
    assert "SYNC2W_SHARED_LIB" in worker_src
    assert "--unload-rfu" not in worker_src and "--enforce-ext-usb-zero" not in worker_src
    local_py = (base / "scout_sync2w.py").read_text()
    assert hashlib.sha256(local_py.encode()).hexdigest() == "30d012647a1660005332237f8a1ec896d21b844b59a3b1540baa09e022e3ef8d"
    local_c = (base / "sync2w_fast.c").read_text()
    assert hashlib.sha256(local_c.encode()).hexdigest() == "6fe0295aef6edefb5cf5a63be930753d13a693405d16e52d4daf154203af125a"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions and link checks")
def test_verified_native_worker_prefers_valid_receipt_and_rejects_tampering(tmp_path, monkeypatch):
    root = tmp_path / "host"
    worker_dir = root / transport.NATIVE_WORKER_DIR
    worker_dir.mkdir(parents=True)
    for parent in (root, root / "var", root / "var/lib", root / "var/lib/quartermaster", worker_dir):
        parent.chmod(0o755)
    uid = os.getuid()
    assert transport.verified_native_worker(root=root, owner=uid) is None
    assert transport.worker_command(root=root, owner=uid)[:3] == [sys.executable, "-B", "-m"]

    sources = transport.native_worker_sources()
    binary = root / transport.NATIVE_WORKER_BIN
    receipt = root / transport.NATIVE_WORKER_RECEIPT
    binary_bytes = b"#!/bin/sh\nexit 0\n"
    binary.write_bytes(binary_bytes)
    binary.chmod(0o755)
    receipt_obj = {
        "schema": 1,
        "engine_source_sha256": sources["engine_source_sha256"],
        "worker_source_sha256": sources["worker_source_sha256"],
        "binary_sha256": hashlib.sha256(binary_bytes).hexdigest(),
    }
    receipt.write_text(json.dumps(receipt_obj))
    receipt.chmod(0o644)

    expected = [str(binary), "--worker"]
    assert transport.verified_native_worker(root=root, owner=uid) == expected
    assert transport.worker_command(root=root, owner=uid) == expected
    assert transport.verified_native_worker(root=root, owner=uid + 1) is None

    # Writable parent, writable binary, SUID/SGID bits, wrong hashes, extra keys, hard/symlinks are all rejected.
    worker_dir.chmod(0o775)
    assert transport.verified_native_worker(root=root, owner=uid) is None
    worker_dir.chmod(0o755)

    binary.chmod(0o775)
    assert transport.verified_native_worker(root=root, owner=uid) is None
    binary.chmod(0o644)
    assert transport.verified_native_worker(root=root, owner=uid) is None
    binary.chmod(0o755)

    real_lstat = Path.lstat
    for special in (0o4000, 0o2000):
        def fake_lstat(self, _special=special):
            st = real_lstat(self)
            if self == binary:
                return SimpleNamespace(
                    st_mode=st.st_mode | _special, st_uid=st.st_uid, st_nlink=st.st_nlink,
                    st_dev=st.st_dev, st_ino=st.st_ino, st_size=st.st_size,
                    st_mtime_ns=st.st_mtime_ns, st_ctime_ns=st.st_ctime_ns,
                )
            return st
        with monkeypatch.context() as ctx:
            ctx.setattr(Path, "lstat", fake_lstat)
            assert transport.verified_native_worker(root=root, owner=uid) is None

    receipt.write_text(json.dumps(dict(receipt_obj, extra=1)))
    assert transport.verified_native_worker(root=root, owner=uid) is None
    receipt.write_text(json.dumps(dict(receipt_obj, binary_sha256="0" * 64)))
    assert transport.verified_native_worker(root=root, owner=uid) is None
    receipt.write_text(json.dumps(receipt_obj))
    assert transport.verified_native_worker(root=root, owner=uid) == expected

    alias = worker_dir / "alias"
    os.link(binary, alias)
    assert transport.verified_native_worker(root=root, owner=uid) is None
    alias.unlink()
    binary.rename(alias)
    binary.symlink_to(alias)
    assert transport.verified_native_worker(root=root, owner=uid) is None


@pytest.mark.skipif(not shutil.which("cc"), reason="C compiler is needed to test constrained worker build")
def test_constrained_c_worker_compiles_and_passes_self_test(tmp_path):
    sources = transport.native_worker_sources()
    built = tmp_path / "sync2w-worker"
    compiled = subprocess.run(
        [shutil.which("cc"), "-O2", "-Wall", "-Wextra", "-Werror",
         "-I", str(sources["vendor_dir"]), str(sources["worker_source"]), "-o", str(built)],
        capture_output=True, text=True, timeout=60,
    )
    assert compiled.returncode == 0, compiled.stderr
    tested = subprocess.run([str(built), "--self-test"], capture_output=True, text=True, timeout=15)
    assert tested.returncode == 0 and "SELF-TEST PASS" in tested.stdout, tested.stdout + tested.stderr
    for rejected in ("--unload-rfu", "--pty", "--enforce-ext-usb-zero"):
        res = subprocess.run([str(built), rejected], capture_output=True, text=True, timeout=10)
        assert res.returncode == 2


@pytest.mark.parametrize("busy_pin", [7, 22, 23])
def test_busy_pin_refusal_only_closes_mapping_and_never_changes_pin_functions(busy_pin):
    calls = []
    io = SimpleNamespace(open=lambda: calls.append("open"), close=lambda: calls.append("close"),
                         read_pin_fsel=lambda pin: int(pin == busy_pin),
                         setup_pins=lambda: calls.append("setup"), release_pins=lambda: calls.append("release"))
    owner = transport._PinOwner(io)
    with pytest.raises(OSError, match="not released"):
        try:
            owner.acquire()
        finally:
            owner.close()
    owner.close()
    assert calls == ["open", "close"]


def test_partial_pin_setup_failure_releases_only_owned_pins():
    calls = []

    def setup():
        calls.append("setup")
        raise OSError("setup interrupted")

    io = SimpleNamespace(open=lambda: calls.append("open"), close=lambda: calls.append("close"),
                         read_pin_fsel=lambda _: 0, setup_pins=setup,
                         release_pins=lambda: calls.append("release"))
    owner = transport._PinOwner(io)
    with pytest.raises(OSError, match="interrupted"):
        try:
            owner.acquire()
        finally:
            owner.close()
    owner.close()
    assert calls == ["open", "setup", "release"]


def test_empty_fast_never_proves_attached_peer_or_refreshes_liveness():
    now = [10.0]
    calls = []
    engine = SimpleNamespace(_connected=True)

    def probe(data, **kwargs):
        calls.append((data, kwargs))
        return False

    engine.send_downlink_chunk = probe
    proof = transport._LinkProof(lambda: now[0])
    idle = SimpleNamespace(crc_ok=True, is_empty_fast=True)
    with pytest.raises(OSError, match="response lost"):
        proof.update(engine, idle)
    assert proof.verified_at is None
    assert len(calls) == 1 and calls[0][0] == b"" and calls[0][1]["max_retries"] == 2


def test_idle_probe_requires_full_matching_ack_and_preserves_native_delivery():
    now, calls, delivered = [10.0], [], []
    engine = SimpleNamespace(_connected=True)

    def probe(data, **kwargs):
        calls.append(data)
        if kwargs["on_uplink"]:
            kwargs["on_uplink"](b"native fragment")
        return True

    engine.send_downlink_chunk = probe
    proof = transport._LinkProof(lambda: now[0])
    idle = SimpleNamespace(crc_ok=True, is_empty_fast=True)
    assert proof.update(engine, idle, delivered.append) == 10.0
    now[0] = 10.5
    assert proof.update(engine, idle, delivered.append) == 10.0
    assert len(calls) == 1
    now[0] = 11.1
    assert proof.update(engine, idle, delivered.append) == 11.1
    assert calls == [b"", b""] and delivered == [b"native fragment"] * 2


def test_full_crc_frame_proves_peer_but_bad_crc_and_empty_frames_do_not():
    now, calls = [5.0], []
    engine = SimpleNamespace(_connected=True, send_downlink_chunk=lambda *a, **k: calls.append(a) or False)
    proof = transport._LinkProof(lambda: now[0])
    assert proof.update(engine, SimpleNamespace(crc_ok=True, is_empty_fast=False)) == 5.0
    now[0] = 5.5
    assert proof.update(engine, SimpleNamespace(crc_ok=False, is_empty_fast=False)) == 5.0
    now[0] = 6.1
    with pytest.raises(OSError, match="response lost"):
        proof.update(engine, SimpleNamespace(crc_ok=True, is_empty_fast=True))
    assert len(calls) == 1 and proof.verified_at == 5.0


def test_disconnected_engine_never_probes_or_rehandshakes():
    engine = SimpleNamespace(_connected=False)
    proof = transport._LinkProof()
    with pytest.raises(OSError, match="interrupted"):
        proof.update(engine)
    assert proof.verified_at is None


def fake_worker(monkeypatch, *, busy=False, probe_ok=True):
    """Exercise the real worker's ownership/ready/cleanup control flow offline."""
    calls, output = [], bytearray()

    class GPIO:
        def open(self):
            calls.append("map")

        def close(self):
            calls.append("unmap")

        def read_pin_fsel(self, pin):
            calls.append(("read_pin", pin))
            return int(busy and pin == 22)

        def setup_pins(self):
            calls.append("setup")

        def release_pins(self):
            calls.append("release")

    class Engine:
        def __init__(self, gpio, **kwargs):
            calls.append("engine")
            self._connected = True

        def handshake(self):
            calls.append("handshake")
            return True

        def poll_uplink(self):
            return b"", False, SimpleNamespace(crc_ok=True, is_empty_fast=True)

        def send_downlink_chunk(self, payload, **kwargs):
            calls.append(("probe", payload))
            return probe_ok

        def send_exit_to_uart(self):
            calls.append("exit")

    vendor = "quartermaster.vendor.pingequa_sync2w.scout_sync2w"
    monkeypatch.setitem(sys.modules, vendor, SimpleNamespace(GpioMemTransport=GPIO, Sync2wHostEngine=Engine))
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(LOCK_EX=2, LOCK_NB=4,
                                                             flock=lambda *args: calls.append("flock")))
    monkeypatch.setattr(signal, "signal", lambda *args: None)
    monkeypatch.setattr(signal, "SIGPIPE", 13, raising=False)
    monkeypatch.setattr(transport, "preflight", lambda **kwargs: calls.append("preflight"))
    monkeypatch.setattr(transport, "sys", SimpleNamespace(stdin=SimpleNamespace(fileno=lambda: 10),
                                                          stdout=SimpleNamespace(fileno=lambda: 11)))
    monkeypatch.setattr(transport, "os", SimpleNamespace(
        O_CREAT=1, O_RDWR=2, O_NOFOLLOW=4, O_CLOEXEC=8,
        open=lambda *args: 12, fstat=lambda _: SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=1, st_nlink=1),
        getuid=lambda: 1, set_blocking=lambda *args: None, close=lambda _: calls.append("close_lock"),
        write=lambda fd, data: output.extend(data) or len(data), read=lambda *args: b""))
    import select
    monkeypatch.setattr(select, "select", lambda *args: ([10], [], []))
    return calls, output


def test_worker_busy_pin_failure_never_creates_engine_or_drives_pins(monkeypatch):
    calls, output = fake_worker(monkeypatch, busy=True)
    with pytest.raises(OSError, match="not released"):
        transport._worker()
    assert "map" in calls and "unmap" in calls and "close_lock" in calls
    assert "setup" not in calls and "release" not in calls and "engine" not in calls
    assert not output


def test_worker_does_not_announce_ready_on_disconnected_empty_fast_link(monkeypatch):
    calls, output = fake_worker(monkeypatch, probe_ok=False)
    with pytest.raises(OSError, match="response lost"):
        transport._worker()
    assert calls.count("handshake") == 1 and calls.count(("probe", b"")) == 1
    assert calls[-3:] == ["exit", "release", "close_lock"]
    assert not output


def test_worker_requires_proven_fresh_session_before_ready_and_cleans_up_on_parent_close(monkeypatch):
    calls, output = fake_worker(monkeypatch)
    transport._worker()
    assert json.loads(output) == {"kind": "ready"}
    assert calls.count("handshake") == 1 and calls.count(("probe", b"")) == 1
    assert calls[-3:] == ["exit", "release", "close_lock"]
