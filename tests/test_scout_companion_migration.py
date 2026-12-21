"""Synthetic Linux host files only; no test opens GPIO or changes real boot files."""
from contextlib import redirect_stdout
import io
import json
import mmap
import os
import stat
import sys
from types import SimpleNamespace
import uuid

import pytest

from tools import scout_companion_migrate as migration
from tools import scout_companion_setup as approval
from quartermaster.nodes import scout_companion_transport as transport

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic boot-file transactions")
setup, trial = migration.setup, migration.trial
READ_PIN_FUNCTIONS = migration.read_pin_functions


@pytest.fixture
def host(tmp_path, monkeypatch):
    root = tmp_path / "host"
    paths = migration.Paths(root)

    def put(path, data, mode=0o644):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(mode)

    original = ("# Synthetic user comment\r\n" + "\r\n".join(trial.CONFIG_PROFILE) + "\r\n").encode()
    put(paths.config, original, 0o755)
    put(paths.at("/proc/device-tree/model"), trial.EXPECTED_MODEL + b"\0")
    put(paths.at("/proc/sys/kernel/osrelease"), trial.EXPECTED_KERNEL.encode())
    put(paths.at("/proc/sys/kernel/random/boot_id"), str(uuid.uuid4()).encode())
    put(paths.at("/proc/device-tree/chosen/bootloader/tryboot"), bytes(4))
    put(paths.at("/proc/modules"), b"unrelated_module 0 0 - Live 0\n")
    put(paths.at("/sys/class/leds/ext_usb_gpio_fun/brightness"), b"0\n")
    for folder in ("dev", "etc", "var/lib"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    source = paths.at("/usr/share/quartermaster/tools/scout_gpio_trial")
    overlay = b"\xd0\x0d\xfe\xed" + bytes(36)
    m5, fw = b"synthetic M5 overlay", b"synthetic RFU overlay"
    put(paths.boot / "overlays/cardputerzero-v5-overlay.dtbo", m5)
    put(paths.boot / "overlays/rpi-fw-uart.dtbo", fw)
    monkeypatch.setattr(trial, "EXPECTED_M5", setup.sha(m5))
    monkeypatch.setattr(trial, "EXPECTED_FW_UART", setup.sha(fw))
    monkeypatch.setattr(setup, "RESERVATION_SHA", setup.sha(overlay))
    put(source / trial.OVERLAY_NAME, overlay)
    put(source / "manifest.json", setup.encoded({"schema": 1,
        "baseline_config_profile_sha256": trial.EXPECTED_CONFIG,
        "m5_overlay_sha256": trial.EXPECTED_M5,
        "firmware_uart_overlay_sha256": trial.EXPECTED_FW_UART,
        "reservation_overlay_sha256": setup.RESERVATION_SHA}))
    backup, image = root / "verified-backup.bin", root / "verified-image.bin"
    put(backup, bytes(migration.FLASH_SIZE), 0o600)
    put(image, b"synthetic merged image", 0o600)
    put(paths.at("/home/user/preferences.json"), b'{"monitor":"off","channel_priority":"auto"}')
    put(paths.at("/home/user/recording.csv"), b"synthetic completed recording\n")
    for path in (root, *root.rglob("*")):
        if path.is_dir():
            path.chmod(0o755)
    monkeypatch.setitem(sys.modules, "quartermaster.nodes.scout_companion_transport",
                        SimpleNamespace(preflight=lambda **kwargs: {"ready": True}))
    monkeypatch.setattr(migration, "read_pin_functions", lambda paths: {7: 0, 22: 0, 23: 0})
    return SimpleNamespace(paths=paths, source=source, original=original, overlay=overlay,
                           backup=backup, image=image, put=put)


def stage(host):
    return migration.stage(host.paths, host.source, firmware_backup=host.backup,
                           firmware_image=host.image, firmware_source=migration.profile.PROFILE["source_commit"], confirmed=True)


def boot(host, *, is_trial=True):
    host.put(host.paths.at("/proc/sys/kernel/random/boot_id"), str(uuid.uuid4()).encode())
    host.put(host.paths.at("/proc/device-tree/chosen/bootloader/tryboot"), int(is_trial).to_bytes(4, "big"))


def trials(host):
    stage(host)
    boot(host)
    migration.accept_trial(host.paths, seated=False, confirmed=True)
    boot(host)
    migration.accept_trial(host.paths, seated=True, confirmed=True)


def verified(host):
    trials(host)
    migration.promote(host.paths)
    boot(host, is_trial=False)
    migration.verify_boot(host.paths, confirmed=True)


def snapshot(host):
    return {path.relative_to(host.paths.root).as_posix(): (path.read_bytes(), path.stat().st_mode & 0o777)
            for path in host.paths.root.rglob("*") if path.is_file()}


def real_switch_preflight(host, monkeypatch, power):
    """Use the same transport guard as trial acceptance and normal operation."""
    monkeypatch.setitem(sys.modules, "quartermaster.nodes.scout_companion_transport", transport)
    driver = host.paths.at("/sys/bus/platform/drivers/leds-gpio")
    driver.mkdir(parents=True)
    for name, level in (("ext_usb_gpio_fun", b"0\n"), ("ext_5v_out", power)):
        control = host.paths.at("/sys/class/leds") / name
        host.put(control / "brightness", level)
        host.put(control / "max_brightness", b"1\n")
        host.put(control / "trigger", b"[none] timer\n")
        (control / "device").mkdir()
        (control / "device/driver").symlink_to(driver, target_is_directory=True)
    for path, value in (
        ("/proc/device-tree/soc/gpio@7e200000/spi0_cs_pins/brcm,pins", b"\0\0\0\x08"),
        ("/proc/device-tree/soc/spi@7e204000/spidev@1/status", b"disabled\0"),
        ("/proc/device-tree/gpio-spi-cs/status", b"disabled\0"),
    ):
        host.put(host.paths.at(path), value)


@pytest.mark.parametrize("power", [b"1\n", b"255\n"])
def test_trial_and_normal_acceptance_share_binary_power_readback_guard(host, monkeypatch, power):
    real_switch_preflight(host, monkeypatch, power)
    before = snapshot(host)
    verified(host)
    assert migration.approval_ready(host.paths)["image_sha256"] == setup.sha(host.image.read_bytes())
    assert all(snapshot(host)[path] == value for path, value in before.items()
               if path.startswith("sys/") or path.startswith("home/"))
    assert host.paths.at("/sys/class/leds/ext_5v_out/brightness").read_bytes() == power


@pytest.mark.parametrize("field,value", [("brightness", b"0"), ("max_brightness", b"255"),
                                         ("trigger", b"none [timer]")])
def test_trial_rejects_off_or_unverified_power_before_recording_acceptance(host, monkeypatch, field, value):
    real_switch_preflight(host, monkeypatch, b"255\n")
    stage(host)
    boot(host)
    host.put(host.paths.at("/sys/class/leds/ext_5v_out") / field, value)
    before = snapshot(host)
    with pytest.raises(OSError):
        migration.accept_trial(host.paths, seated=False, confirmed=True)
    assert snapshot(host) == before
    assert migration.load(host.paths)[0]["state"] == "staged"


def test_check_and_cli_default_are_read_only(host, monkeypatch):
    before = snapshot(host)
    assert migration.check(host.paths, host.source)["state"] == "not-staged"
    monkeypatch.setattr(migration, "Paths", lambda: host.paths)
    monkeypatch.setattr(migration, "__file__", str(host.source.parent / "scout_companion_migrate.py"))
    monkeypatch.setattr(trial, "require_root", lambda: None)
    output = io.StringIO()
    with redirect_stdout(output):
        assert migration.main([]) == 0
    assert json.loads(output.getvalue())["state"] == "not-staged"
    assert snapshot(host) == before


def test_stage_preserves_normal_boot_user_settings_and_receipts_artifacts(host):
    before = snapshot(host)
    result = stage(host)
    assert result["state"] == "staged"
    assert all(result[name] is False for name in ("reboot_performed", "gpio_written", "power_changed", "firmware_flashed", "gps_opened"))
    after = snapshot(host)
    assert all(after[name] == value for name, value in before.items())
    assert host.paths.tryboot.read_bytes() == host.original + migration.SUFFIX
    assert host.paths.overlay.read_bytes() == host.overlay
    assert host.paths.config.read_bytes() == host.original
    receipt, original = migration.load(host.paths)
    assert original == host.original
    assert receipt["firmware_image_sha256"] == setup.sha(host.image.read_bytes())
    assert receipt["firmware_backup_sha256"] == setup.sha(host.backup.read_bytes())
    assert receipt["config_mode"] == 0o755
    assert migration.check(host.paths, host.source)["state"] == "staged"


def test_full_lifecycle_requires_normal_boot_before_approval_then_exact_rollback(host):
    trials(host)
    migration.promote(host.paths)
    assert not host.paths.tryboot.exists()
    assert host.paths.config.read_bytes() == host.original + migration.SUFFIX
    with pytest.raises(setup.SetupError, match="normal-boot verification"):
        approval.approve(setup.Paths(host.paths.root), migration.profile.PROFILE["source_commit"])
    with pytest.raises(setup.SetupError, match="Reboot normally"):
        migration.verify_boot(host.paths, confirmed=True)
    boot(host, is_trial=False)
    migration.verify_boot(host.paths, confirmed=True)
    assert migration.approval_ready(host.paths)["image_sha256"] == setup.sha(host.image.read_bytes())
    assert approval.approve(setup.Paths(host.paths.root), migration.profile.PROFILE["source_commit"])["approved"]
    with pytest.raises(setup.SetupError, match="Revoke"):
        migration.rollback(host.paths)
    approval.revoke(setup.Paths(host.paths.root))
    assert migration.rollback(host.paths)["state"] == "rolled-back"
    assert host.paths.config.read_bytes() == host.original
    assert not host.paths.overlay.exists() and not host.paths.tryboot.exists()
    assert migration.rollback(host.paths)["state"] == "rolled-back"


def test_flow2_owner_is_retired_separately_and_its_receipt_preserved(host):
    old = setup.Paths(host.paths.root)
    setup.enable(old, host.source)
    before = snapshot(host)
    with pytest.raises(setup.SetupError, match="Retire FLOW2"):
        stage(host)
    assert snapshot(host) == before
    setup.disable(old)
    old_receipt = (old.state / "receipt.json").read_bytes()
    verified(host)
    migration.rollback(host.paths)
    assert (old.state / "receipt.json").read_bytes() == old_receipt
    assert host.paths.config.read_bytes() == host.original
    setup.enable(old, host.source)
    assert host.paths.config.read_bytes() == host.original + trial.SUFFIX


@pytest.mark.parametrize("name", ["autoboot.txt", "tryboot.txt", "dt-blob.bin", "overlays/scout-header-reserve.dtbo"])
def test_unowned_boot_files_prevent_staging_without_writes(host, name):
    host.put(host.paths.boot / name, b"foreign")
    before = snapshot(host)
    with pytest.raises(setup.SetupError):
        stage(host)
    assert snapshot(host) == before


@pytest.mark.parametrize("relative,data", [
    ("proc/sys/kernel/osrelease", b"another kernel"),
    ("proc/device-tree/model", b"another board\0"),
    ("proc/modules", b"rpi_fw_uart 0 0 - Live 0\n"),
    ("dev/ttyRFU1", b"unexpected UART"),
    ("proc/321/cmdline", b"python3\0-m\0quartermaster\0"),
    ("etc/quartermaster/scout-companion.json", b"existing approval")])
def test_platform_and_ownership_conflicts_fail_before_boot_changes(host, relative, data):
    host.put(host.paths.root / relative, data)
    before = snapshot(host)
    with pytest.raises(setup.SetupError):
        stage(host)
    assert snapshot(host) == before


@pytest.mark.parametrize("kind", ["overlay", "tryboot", "config"])
def test_foreign_edits_are_not_overwritten_on_rollback(host, kind):
    stage(host)
    target = getattr(host.paths, kind)
    target.write_bytes(b"foreign edit")
    before = snapshot(host)
    with pytest.raises(setup.SetupError):
        migration.rollback(host.paths)
    assert snapshot(host) == before


@pytest.mark.parametrize("kind", ["overlay", "tryboot", "config"])
def test_foreign_edits_block_promotion_before_any_changes(host, kind):
    trials(host)
    getattr(host.paths, kind).write_bytes(b"foreign")
    before = snapshot(host)
    with pytest.raises(setup.SetupError):
        migration.promote(host.paths)
    assert snapshot(host) == before


@pytest.mark.parametrize("target_name", [trial.OVERLAY_NAME, "tryboot.txt"])
@pytest.mark.parametrize("after", [False, True])
def test_interrupted_stage_is_recoverable_without_approval(host, monkeypatch, target_name, after):
    publish = setup.publish
    def interrupted(paths, path, data, mode, created=lambda: None):
        if path.name == target_name:
            if after:
                publish(paths, path, data, mode, created)
            raise OSError("simulated power interruption")
        return publish(paths, path, data, mode, created)
    with monkeypatch.context() as patch:
        patch.setattr(setup, "publish", interrupted)
        with pytest.raises(OSError):
            stage(host)
    assert migration.load(host.paths)[0]["state"] == "staging"
    assert host.paths.config.read_bytes() == host.original
    with pytest.raises(setup.SetupError):
        migration.promote(host.paths)
    with pytest.raises(setup.SetupError):
        migration.approval_ready(host.paths)
    migration.rollback(host.paths)
    assert host.paths.config.read_bytes() == host.original
    assert not host.paths.overlay.exists() and not host.paths.tryboot.exists()


@pytest.mark.parametrize("after", [False, True])
def test_interrupted_config_promotion_never_approves_and_rolls_back(host, monkeypatch, after):
    trials(host)
    replace = setup.replace_exact
    def interrupted(paths, path, expected, desired, mode, committed=lambda: None):
        if path == paths.config:
            if after:
                replace(paths, path, expected, desired, mode, committed)
            raise OSError("simulated exchange interruption")
        return replace(paths, path, expected, desired, mode, committed)
    with monkeypatch.context() as patch:
        patch.setattr(setup, "replace_exact", interrupted)
        with pytest.raises(OSError):
            migration.promote(host.paths)
    assert migration.load(host.paths)[0]["state"] == "promoting"
    with pytest.raises(setup.SetupError):
        migration.approval_ready(host.paths)
    migration.rollback(host.paths)
    assert host.paths.config.read_bytes() == host.original


def test_crash_before_receipt_leaves_no_boot_changes_and_refuses_unknown_artifacts(host, monkeypatch):
    original = setup.write_receipt
    def interrupted(paths, receipt):
        if isinstance(paths, migration.Paths):
            raise OSError("receipt not persisted")
        return original(paths, receipt)
    monkeypatch.setattr(setup, "write_receipt", interrupted)
    with pytest.raises(OSError):
        stage(host)
    assert host.paths.config.read_bytes() == host.original
    assert not host.paths.overlay.exists() and not host.paths.tryboot.exists()
    with pytest.raises(setup.SetupError, match="Unrecorded"):
        migration.check(host.paths, host.source)


@pytest.mark.parametrize("change", [
    {"schema": True}, {"state": "unknown"}, {"unexpected": True},
    {"transaction": "../../foreign"}, {"config_mode": 0o666},
    {"firmware_image_size": True}, {"operator_verified_firmware_and_recovery": 1},
    {"detached_boot": None}, {"seated_boot": None}, {"promotion_boot": None},
    {"verified_boot": None}])
def test_invalid_receipts_cannot_approve_or_change_files(host, change):
    verified(host)
    path = host.paths.state / "receipt.json"
    value = json.loads(path.read_bytes())
    value.update(change)
    path.write_bytes(setup.encoded(value))
    before = snapshot(host)
    with pytest.raises(setup.SetupError):
        migration.approval_ready(host.paths)
    with pytest.raises(setup.SetupError):
        migration.rollback(host.paths)
    assert snapshot(host) == before


@pytest.mark.parametrize("name", ["config.original", "firmware.backup", "firmware.image"])
def test_changed_backup_artifacts_are_never_used_for_recovery(host, name):
    stage(host)
    receipt, _ = migration.load(host.paths)
    migration._artifact(host.paths, receipt, name).write_bytes(b"changed")
    before = snapshot(host)
    with pytest.raises(setup.SetupError):
        migration.rollback(host.paths)
    assert snapshot(host) == before


def test_acceptance_requires_new_trial_boots_and_explicit_operator_confirmation(host):
    stage(host)
    with pytest.raises(setup.SetupError, match="Physical"):
        migration.accept_trial(host.paths, seated=False)
    with pytest.raises(setup.SetupError, match="separate boot"):
        migration.accept_trial(host.paths, seated=False, confirmed=True)
    boot(host, is_trial=False)
    with pytest.raises(setup.SetupError, match="Boot type"):
        migration.accept_trial(host.paths, seated=False, confirmed=True)
    boot(host)
    migration.accept_trial(host.paths, seated=False, confirmed=True)
    with pytest.raises(setup.SetupError, match="separate boot"):
        migration.accept_trial(host.paths, seated=True, confirmed=True)
    with pytest.raises(setup.SetupError, match="Detached and seated"):
        migration.promote(host.paths)


def test_runtime_conflicts_block_acceptance_without_pin_changes(host, monkeypatch):
    stage(host)
    boot(host)
    monkeypatch.setattr(migration, "read_pin_functions", lambda paths: {7: 1, 22: 0, 23: 0})
    before = snapshot(host)
    with pytest.raises(setup.SetupError, match="released inputs"):
        migration.accept_trial(host.paths, seated=False, confirmed=True)
    assert snapshot(host) == before


@pytest.mark.parametrize("raw", [None, b"1", b"\0\0\0\x02"])
def test_unknown_tryboot_support_fails_closed(host, raw):
    target = host.paths.at("/proc/device-tree/chosen/bootloader/tryboot")
    target.unlink() if raw is None else target.write_bytes(raw)
    before = snapshot(host)
    with pytest.raises(setup.SetupError):
        stage(host)
    assert snapshot(host) == before


def test_restage_after_rollback_archives_previous_receipt_and_artifacts(host):
    stage(host)
    migration.rollback(host.paths)
    prior, _ = migration.load(host.paths)
    stage(host)
    current, _ = migration.load(host.paths)
    assert current["transaction"] != prior["transaction"]
    archive = host.paths.state / ("receipt." + prior["transaction"] + ".json")
    assert json.loads(archive.read_bytes()) == prior
    assert migration._artifact(host.paths, prior, "firmware.backup").exists()


def test_symlink_config_is_never_followed(host):
    outside = host.paths.root / "unmanaged-config"
    host.paths.config.rename(outside)
    host.paths.config.symlink_to(outside)
    with pytest.raises(setup.SetupError, match="Symbolic-link"):
        stage(host)
    assert outside.read_bytes() == host.original


def test_source_mismatch_blocks_approval_but_allows_rollback(host, monkeypatch):
    verified(host)
    monkeypatch.setitem(migration.profile.PROFILE, "source_commit", "a" * 40)
    with pytest.raises(setup.SetupError, match="reference differs"):
        migration.approval_ready(host.paths)
    migration.rollback(host.paths)
    assert host.paths.config.read_bytes() == host.original


def test_bad_firmware_inputs_do_not_touch_boot_files(host):
    host.backup.write_bytes(b"incomplete")
    before = snapshot(host)
    with pytest.raises(setup.SetupError, match="complete 4 MB"):
        stage(host)
    assert snapshot(host) == before


def test_boot_filesystem_executable_mode_is_preserved_through_rollback(host):
    (host.paths.boot / "overlays/cardputerzero-v5-overlay.dtbo").chmod(0o755)
    verified(host)
    receipt, _ = migration.load(host.paths)
    assert receipt["config_mode"] == receipt["overlay_mode"] == 0o755
    assert host.paths.overlay.stat().st_mode & 0o777 == 0o755
    assert host.paths.config.stat().st_mode & 0o777 == 0o755
    migration.rollback(host.paths)
    assert host.paths.config.stat().st_mode & 0o777 == 0o755


@pytest.mark.parametrize("after", [False, True])
def test_interrupted_rollback_resumes_from_owned_state(host, monkeypatch, after):
    verified(host)
    remove = setup.remove_exact
    def interrupted(paths, path, expected, **kwargs):
        if path == paths.overlay:
            if after:
                remove(paths, path, expected, **kwargs)
            raise OSError("simulated rollback interruption")
        return remove(paths, path, expected, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(setup, "remove_exact", interrupted)
        with pytest.raises(OSError):
            migration.rollback(host.paths)
    assert migration.load(host.paths)[0]["state"] == "rolling-back"
    assert host.paths.config.read_bytes() == host.original
    assert migration.rollback(host.paths)["state"] == "rolled-back"
    assert not host.paths.overlay.exists()


def test_racing_foreign_trial_is_retained_and_blocks_cleanup(host, monkeypatch):
    publish = setup.publish
    def competing_owner(paths, path, data, mode, created=lambda: None):
        if path == host.paths.tryboot:
            path.write_bytes(b"foreign concurrent trial")
            path.chmod(0o755)
        return publish(paths, path, data, mode, created)
    with monkeypatch.context() as patch:
        patch.setattr(setup, "publish", competing_owner)
        with pytest.raises(setup.SetupError):
            stage(host)
    before = snapshot(host)
    with pytest.raises(setup.SetupError, match="Trial file changed"):
        migration.rollback(host.paths)
    assert snapshot(host) == before


@pytest.mark.parametrize("state", ["staged", "promoted", "verified", "rolled-back"])
def test_final_receipt_write_interruption_does_not_lose_recovery(host, monkeypatch, state):
    write = setup.write_receipt
    def interrupted(paths, receipt):
        if isinstance(paths, migration.Paths) and receipt["state"] == state:
            raise OSError("receipt sync failed")
        return write(paths, receipt)
    if state != "staged":
        trials(host)
    if state in {"verified", "rolled-back"}:
        migration.promote(host.paths)
        boot(host, is_trial=False)
    with monkeypatch.context() as patch:
        patch.setattr(setup, "write_receipt", interrupted)
        with pytest.raises(OSError):
            if state == "staged":
                stage(host)
            elif state == "promoted":
                migration.promote(host.paths)
            elif state == "verified":
                migration.verify_boot(host.paths, confirmed=True)
            else:
                migration.rollback(host.paths)
    assert migration.load(host.paths)[0]["state"] != state
    assert migration.rollback(host.paths)["state"] == "rolled-back"
    assert host.paths.config.read_bytes() == host.original


def test_flow2_cannot_enable_over_a_staged_companion_trial(host):
    stage(host)
    before = snapshot(host)
    with pytest.raises(setup.SetupError, match="boot trial"):
        setup.enable(setup.Paths(host.paths.root), host.source)
    assert snapshot(host) == before


def test_gpio_evidence_mapping_has_no_write_permissions_or_pin_setup(host, monkeypatch):
    # Exercise the real reader with fake OS/mmap backends, never /dev/gpiomem.
    calls = []
    class Registers:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            calls.append("unmapped")
        def __getitem__(self, item):
            return bytes(4)
    def open_readonly(path, flags):
        assert path == host.paths.at("/dev/gpiomem")
        assert flags & os.O_ACCMODE == os.O_RDONLY
        calls.append("opened-readonly")
        return 123
    def map_readonly(fd, size, *, flags, prot):
        assert fd == 123 and size == 4096
        assert flags == mmap.MAP_SHARED and prot == mmap.PROT_READ
        calls.append("mapped-readonly")
        return Registers()
    monkeypatch.setattr(migration, "os", SimpleNamespace(open=open_readonly, O_RDONLY=os.O_RDONLY,
        O_NOFOLLOW=os.O_NOFOLLOW, fstat=lambda fd: SimpleNamespace(st_mode=stat.S_IFCHR),
        close=lambda fd: calls.append("closed")))
    monkeypatch.setattr(migration, "mmap", SimpleNamespace(mmap=map_readonly,
        MAP_SHARED=mmap.MAP_SHARED, PROT_READ=mmap.PROT_READ))
    assert READ_PIN_FUNCTIONS(host.paths) == {7: 0, 22: 0, 23: 0}
    assert calls == ["opened-readonly", "mapped-readonly", "unmapped", "closed"]
