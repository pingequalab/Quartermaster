"""An app update alone must never opt a host into the Scout GPIO profile."""

import json
import os

import pytest

from quartermaster.nodes import scout_profile


@pytest.fixture
def installed(tmp_path):
    path = tmp_path / scout_profile.MARKER
    path.parent.mkdir(parents=True)
    # Model the helper's protected directories, independently of the test runner's umask.
    (tmp_path / "etc").chmod(0o755)
    path.parent.chmod(0o755)
    path.write_text(json.dumps(scout_profile.PROFILE))
    path.chmod(0o644)
    return tmp_path, path


def read(root, **kwargs):
    return scout_profile.approved(cardputer=True, root=root, owner=os.getuid(), **kwargs)


def test_absent_marker_does_not_enable_scout(tmp_path):
    assert read(tmp_path) is None


@pytest.mark.parametrize("contents", [b"{}", b"not-json"])
def test_companion_approval_blocks_flow2_even_if_malformed(installed, contents):
    root, path = installed
    (path.parent / "scout-companion.json").write_bytes(contents)
    assert read(root) is None


def test_exact_opt_in_enables_only_reviewed_profile(installed):
    root, _ = installed
    value = read(root)
    assert value.accepted and value.firmware == "1.3.2-scout-gpio-exp.3"
    assert value.baudrate == 38400 and value.expected_factory_id is None
    assert value.clock_rate_error_ppm == 10000 and value.allow_historical_placement is True
    assert scout_profile.approved(cardputer=False, root=root, owner=os.getuid()) is None


@pytest.mark.parametrize("change", [dict(schema=True), dict(baudrate=115200), dict(firmware="other"),
                                    dict(profile="generic"), dict(extra=True)])
def test_changed_or_extended_marker_is_refused(installed, change):
    root, path = installed
    path.write_text(json.dumps(dict(scout_profile.PROFILE, **change)))
    assert read(root) is None


@pytest.mark.parametrize("relative", ["", "etc", "etc/quartermaster", scout_profile.MARKER])
def test_writable_marker_or_parent_is_refused(installed, relative):
    root, _ = installed
    path = root / relative
    path.chmod(path.stat().st_mode | 0o020)
    assert read(root) is None


def test_foreign_owner_is_refused(installed):
    root, _ = installed
    assert scout_profile.approved(cardputer=True, root=root, owner=os.getuid() + 1) is None


def test_symlinked_marker_is_refused(installed):
    root, path = installed
    other = root / "other.json"
    path.rename(other)
    path.symlink_to(other)
    assert read(root) is None


def test_symlinked_parent_is_refused(installed):
    root, path = installed
    other = root / "elsewhere"
    path.parent.rename(other)
    path.parent.symlink_to(other, target_is_directory=True)
    assert read(root) is None


def test_hard_link_duplicate_and_truncated_marker_are_refused(installed):
    root, path = installed
    alias = root / "alias.json"
    os.link(path, alias)
    assert read(root) is None
    alias.unlink()
    path.write_text('{"schema":1,"schema":1}')
    assert read(root) is None
    path.write_bytes(b'{"schema":')
    assert read(root) is None


def test_oversized_marker_is_refused(installed):
    root, path = installed
    path.write_text(json.dumps(scout_profile.PROFILE) + " " * 2049)
    assert read(root) is None
