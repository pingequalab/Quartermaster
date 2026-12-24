"""A package update cannot switch an existing Scout installation to SYNC-2W."""

import json
import os
import sys
from types import SimpleNamespace

import pytest

from quartermaster.nodes import scout_companion_profile as profile


@pytest.fixture
def installed(tmp_path):
    marker = tmp_path / profile.MARKER
    marker.parent.mkdir(parents=True)
    for path in (tmp_path, tmp_path / "etc", marker.parent):
        path.chmod(0o755)
    marker.write_text(json.dumps(profile.PROFILE))
    marker.chmod(0o644)
    return tmp_path, marker


def read(root):
    return profile.read(root, root.stat().st_uid)


def test_missing_approval_keeps_existing_setup_disabled(tmp_path):
    assert read(tmp_path) is None
    assert profile.approved(cardputer=False, root=tmp_path) is None


def test_exact_marker_is_accepted_without_opening_any_device(installed):
    root, _ = installed
    assert read(root) == profile.PROFILE


@pytest.mark.parametrize("fields", [{"schema": True}, {"profile": "cm0-rpi-fw-uart-38400-v1"},
                                   {"firmware": "0.4.0-rc"}, {"firmware": "0.4.0-rc3"},
                                   {"source_commit": "unreviewed"}, {"extra": 1}])
def test_profile_edits_and_unknown_versions_are_refused(installed, fields):
    root, marker = installed
    marker.write_text(json.dumps(dict(profile.PROFILE, **fields)))
    assert read(root) is None


def test_two_profile_markers_are_never_accepted(installed):
    root, _ = installed
    (root / profile.FLOW_MARKER).write_bytes(b"{}")
    assert read(root) is None


@pytest.mark.parametrize("data", [b'{"schema":1,"schema":1}', b"{", b"[]", b"\xff", b" " * 2049])
def test_ambiguous_or_malformed_profile_is_refused(installed, data):
    root, marker = installed
    marker.write_bytes(data)
    assert read(root) is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX marker permissions")
@pytest.mark.parametrize("relative", ["", "etc", "etc/quartermaster", profile.MARKER])
def test_writable_marker_or_parent_is_refused(installed, relative):
    root, _ = installed
    target = root / relative
    target.chmod(target.stat().st_mode | 0o020)
    assert read(root) is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX profile and symlink checks")
def test_symlink_hard_link_and_foreign_owner_are_refused(installed):
    root, marker = installed
    assert profile.read(root, os.getuid() + 1) is None
    alias = root / "alias"
    os.link(marker, alias)
    assert read(root) is None
    alias.unlink()
    marker.rename(alias)
    marker.symlink_to(alias)
    assert read(root) is None


@pytest.mark.skipif(os.name != "posix", reason="Linux-only approved profile")
def test_only_cardputer_can_construct_approved_runtime_profile(installed, monkeypatch):
    root, _ = installed
    # Construction does not import a transport, start a worker, or touch GPIO.
    monkeypatch.setitem(sys.modules, "quartermaster.nodes.scout_companion",
                        SimpleNamespace(CompanionProfile=lambda **kwargs: kwargs))
    assert profile.approved(cardputer=True, root=root, owner=os.getuid()) == {
        "firmware": "0.4.1", "accepted": True}
    assert profile.approved(cardputer=False, root=root, owner=os.getuid()) is None
    assert profile.approved(cardputer=1, root=root, owner=os.getuid()) is None
    assert profile.approved(cardputer=True, root=root, owner=True) is None
