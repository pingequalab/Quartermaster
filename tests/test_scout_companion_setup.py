"""Marker transactions use a temporary host tree, never real boot or GPIO files."""

import json
import os
import shutil
import sys
from types import SimpleNamespace

import pytest

from quartermaster.nodes import scout_companion_transport as transport_mod
from tools import scout_companion_setup as companion


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic marker and permissions")
setup, profile = companion.setup, companion.profile


@pytest.fixture
def host(tmp_path, monkeypatch):
    root = tmp_path / "host"
    for folder in ("boot/firmware", "proc", "dev", "etc", "var/lib"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    for path in (root, *root.rglob("*")):
        path.chmod(0o755)
    (root / "boot/firmware/config.txt").write_bytes(b"# Existing settings\nunchanged=yes\n")
    (root / "etc/preferences.json").write_bytes(b'{"monitor":"off"}')
    monkeypatch.setitem(sys.modules, "quartermaster.nodes.scout_companion_transport",
                        SimpleNamespace(preflight=lambda **kwargs: {"ready": True}))
    return setup.Paths(root)


def snapshot(paths):
    return {path.relative_to(paths.root).as_posix(): path.read_bytes()
            for path in paths.root.rglob("*") if path.is_file()}


def test_default_check_creates_no_marker_lock_or_other_file(host):
    before = snapshot(host)
    assert companion.check(host)["approved"] is False
    assert snapshot(host) == before
    assert not host.state.exists()


def test_approval_and_revocation_only_change_owned_marker_and_lock(host):
    before = snapshot(host)
    assert companion.approve(host, profile.PROFILE["source_commit"])["approved"] is True
    after = snapshot(host)
    assert all(after[key] == value for key, value in before.items())
    assert set(after) - set(before) == {profile.MARKER, "var/lib/quartermaster/scout-gpio-setup/lock"}
    assert profile.read(host.root, os.geteuid()) == profile.PROFILE
    approved = snapshot(host)
    assert companion.approve(host, profile.PROFILE["source_commit"])["approved"] is True
    assert snapshot(host) == approved
    assert companion.revoke(host)["approved"] is False
    assert not host.at("/" + profile.MARKER).exists()
    assert all(snapshot(host)[key] == value for key, value in before.items())


@pytest.mark.parametrize("relative", [profile.FLOW_MARKER, "boot/firmware/tryboot.txt", "boot/firmware/autoboot.txt"])
def test_conflicting_setup_prevents_approval_without_writes(host, relative):
    conflict = host.root / relative
    conflict.parent.mkdir(parents=True, exist_ok=True)
    conflict.write_bytes(b"existing")
    before = snapshot(host)
    with pytest.raises(setup.SetupError):
        companion.approve(host, profile.PROFILE["source_commit"])
    assert snapshot(host) == before
    assert not host.state.exists()


def test_failed_transport_preflight_does_not_publish_approval(host, monkeypatch):
    def unavailable(**kwargs):
        raise OSError("SPI owns BCM7")
    monkeypatch.setitem(sys.modules, "quartermaster.nodes.scout_companion_transport",
                        SimpleNamespace(preflight=unavailable))
    before = snapshot(host)
    with pytest.raises(OSError, match="SPI owns BCM7"):
        companion.approve(host, profile.PROFILE["source_commit"])
    assert snapshot(host) == before


def test_flow2_enable_refuses_existing_companion_approval_before_boot_checks(host):
    marker = host.at("/" + profile.MARKER)
    marker.parent.mkdir()
    marker.write_bytes(setup.encoded(profile.PROFILE))
    before = snapshot(host)
    with pytest.raises(setup.SetupError, match="Companion approval"):
        setup.enable(host, host.root / "unused-source")
    assert snapshot(host) == before


def test_running_app_blocks_setup_and_no_source_acknowledgment_is_refused(host):
    process = host.at("/proc/12345")
    process.mkdir()
    (process / "cmdline").write_bytes(b"python3\x00-m\x00quartermaster\x00")
    before = snapshot(host)
    with pytest.raises(setup.SetupError, match="active"):
        companion.approve(host, profile.PROFILE["source_commit"])
    assert snapshot(host) == before
    (process / "cmdline").unlink()
    with pytest.raises(setup.SetupError, match="source commit"):
        companion.approve(host, None)
    assert not host.state.exists()


def test_foreign_marker_is_neither_overwritten_nor_removed(host):
    marker = host.at("/" + profile.MARKER)
    marker.parent.mkdir()
    marker.write_text(json.dumps(dict(profile.PROFILE, source_commit="other")))
    before = snapshot(host)
    with pytest.raises(setup.SetupError):
        companion.approve(host, profile.PROFILE["source_commit"])
    with pytest.raises(setup.SetupError):
        companion.revoke(host)
    assert marker.read_bytes() == before[profile.MARKER]


def test_revoke_remains_available_when_host_transport_is_unavailable(host, monkeypatch):
    companion.approve(host, profile.PROFILE["source_commit"])
    def unavailable(**kwargs):
        raise OSError("host unavailable")
    monkeypatch.setitem(sys.modules, "quartermaster.nodes.scout_companion_transport",
                        SimpleNamespace(preflight=unavailable))
    assert companion.revoke(host)["approved"] is False


@pytest.mark.skipif(not shutil.which("cc"), reason="C compiler is needed for worker build tests")
def test_build_and_remove_worker_lifecycle_and_tamper_protection(host, monkeypatch):
    monkeypatch.setitem(sys.modules, "quartermaster.nodes.scout_companion_transport", transport_mod)
    monkeypatch.setattr(transport_mod, "preflight", lambda **kwargs: {"ready": True})
    before = snapshot(host)
    built = companion.build_worker(host)
    assert built["native_worker_ready"] is True and len(built["binary_sha256"]) == 64
    assert companion.check(host)["native_worker_ready"] is True
    # Repeating build on unchanged sources leaves artifacts intact.
    assert companion.build_worker(host)["binary_sha256"] == built["binary_sha256"]

    # Tampered receipt (including malformed JSON) or binary is retained for review and refused by remove_worker.
    receipt = host.at("/" + transport_mod.NATIVE_WORKER_RECEIPT)
    saved_receipt = receipt.read_bytes()
    receipt.write_bytes(b"{broken-json")
    receipt.chmod(0o644)
    with pytest.raises(setup.SetupError, match="retained for review"):
        companion.remove_worker(host)
    receipt.write_bytes(saved_receipt)
    receipt.chmod(0o644)

    binary = host.at("/" + transport_mod.NATIVE_WORKER_BIN)
    saved = binary.read_bytes()
    binary.write_bytes(saved + b"x")
    binary.chmod(0o755)
    with pytest.raises(setup.SetupError, match="retained for review"):
        companion.remove_worker(host)
    binary.write_bytes(saved)
    binary.chmod(0o755)

    removed = companion.remove_worker(host)
    assert removed["native_worker_ready"] is False
    assert not binary.exists()
    assert not host.at("/" + transport_mod.NATIVE_WORKER_RECEIPT).exists()
    assert all(snapshot(host)[key] == value for key, value in before.items())
