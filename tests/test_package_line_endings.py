"""Exercise the bytes and kernel shebangs that text-mode package checks cannot validate."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from tools import build_deb


ROOT = Path(__file__).resolve().parents[1]
BINARY = b"\x00firmware\r\n\xff\x00\r\n"
SUPPORT = ("postinst", "prerm", "quartermaster-radio.service", "quartermaster-radio.socket",
           "quartermaster@.service", "quartermaster.tmpfiles", "70-quartermaster.rules")


@pytest.fixture
def crlf_checkout(tmp_path, monkeypatch):
    """Real package scripts from a Windows checkout, with a small app and untouched binary assets."""
    source = tmp_path / "source"
    source.mkdir()
    shutil.copytree(ROOT / "packaging", source / "packaging")
    for name in SUPPORT:
        path = source / "packaging" / name
        data = path.read_bytes().replace(b"\r\n", b"\n")
        path.write_bytes(data.replace(b"\n", b"\r\n"))
        assert b"\r\n" in path.read_bytes()
    shutil.copy2(ROOT / "app-builder.json", source)
    (source / "LICENSE").write_bytes(b"License\r\n")
    assets = source / "quartermaster/assets"
    assets.mkdir(parents=True)
    (assets.parent / "__init__.py").write_bytes(b'__version__ = "test"\r\n')
    (assets / "node-firmware-notices.txt").write_bytes(b"Notices\r\n")
    (assets / "node.bin").write_bytes(BINARY)
    support = source / "tools"
    support.mkdir()
    for name in ("scout_gpio_setup.py", "scout_gpio_trial.py", "scout_companion_setup.py", "scout_companion_migrate.py"):
        (support / name).write_bytes(b'"""Package fixture."""\r\n')
    (support / "scout_gpio_trial").mkdir()
    (support / "scout_gpio_trial/scout-header-reserve.dtbo").write_bytes(BINARY)
    (support / "scout_gpio_trial/manifest.json").write_bytes(b'{}\r\n')
    pictures = source / "docs/screens/diy"
    pictures.mkdir(parents=True)
    (pictures.parent / "waveshare-preview.png").write_bytes(BINARY)
    (source / "docs/diy.md").write_bytes(b"DIY guide\r\n")
    (source / "docs/Scout-Companion.md").write_bytes(b"Companion guide\r\n")
    (source / "docs/Scout-Companion-Migration.md").write_bytes(b"Migration guide\r\n")
    monkeypatch.setattr(build_deb, "HERE", source)
    return source


def check_stage(stage, target, source):
    pi = target == "pi"
    app = stage / ("usr/lib/quartermaster/app" if pi else "usr/share/APPLaunch/apps/quartermaster")
    assert (app / "quartermaster/assets/node.bin").read_bytes() == BINARY
    text_files = ["DEBIAN/control", "DEBIAN/postinst", "DEBIAN/prerm",
                  "usr/lib/systemd/system/quartermaster-radio.service",
                  "usr/lib/systemd/system/quartermaster-radio.socket", "usr/lib/udev/rules.d/70-quartermaster.rules"]
    if pi:
        text_files += ["usr/bin/quartermaster", "etc/quartermaster/display", "DEBIAN/conffiles",
                       "usr/lib/systemd/system/quartermaster@.service", "usr/share/doc/quartermaster-pi/diy.md"]
        assert (stage / "usr/share/doc/quartermaster-pi/screens/waveshare-preview.png").read_bytes() == BINARY
    else:
        text_files += ["usr/share/APPLaunch/bin/quartermaster", "usr/share/APPLaunch/applications/quartermaster.desktop",
                       "usr/lib/tmpfiles.d/quartermaster.conf"]
        assert (stage / "usr/share/APPLaunch/share/images/quartermaster.png").read_bytes() == \
            (source / "packaging/icon-launcher.png").read_bytes()
        for name in ("scout_gpio_setup.py", "scout_gpio_trial.py", "scout_companion_setup.py", "scout_companion_migrate.py"):
            assert b"\r" not in (app / "tools" / name).read_bytes()
        assert b"\r" not in (stage / "usr/share/doc/quartermaster/Scout-Companion-Migration.md").read_bytes()
        assert (app / "tools/scout_gpio_trial/scout-header-reserve.dtbo").read_bytes() == BINARY
    for name in text_files:
        data = (stage / name).read_bytes()
        assert b"\r" not in data, name
        if name.endswith(("/postinst", "/prerm", "/bin/quartermaster")):
            assert data.startswith(b"#!/bin/sh\n"), name
    # Normalization happens in the package only; the source checkout is not rewritten.
    assert all(b"\r\n" in (source / "packaging" / name).read_bytes() for name in SUPPORT)


@pytest.mark.parametrize("target", ["cardputer", "pi"])
def test_staging_from_crlf_checkout_uses_linux_text_and_preserves_binary_bytes(tmp_path, monkeypatch,
                                                                            crlf_checkout, target):
    staged = tmp_path / "staged"

    def pack(args, **kwargs):
        assert args[0] == "dpkg-deb"
        shutil.copytree(args[-2], staged)
        Path(args[-1]).write_bytes(b"package stand-in")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(build_deb.subprocess, "run", pack)
    build_deb.build(tmp_path / "out", target)
    check_stage(staged, target, crlf_checkout)


@pytest.mark.skipif(os.name != "posix" or not shutil.which("dpkg-deb"), reason="Linux dpkg-deb is needed")
@pytest.mark.parametrize("target", ["cardputer", "pi"])
def test_crlf_checkout_package_scripts_execute_directly_without_changing_the_host(tmp_path, crlf_checkout, target):
    package = build_deb.build(tmp_path / "out", target)
    stage = tmp_path / "unpacked"
    subprocess.run(["dpkg-deb", "--raw-extract", str(package), str(stage)], check=True)
    check_stage(stage, target, crlf_checkout)
    commands = tmp_path / "commands"
    commands.mkdir()
    # Every external command in these real scripts is inert, including the Pi bytecode-removal path.
    for name in ("getent", "awk", "addgroup", "usermod", "python3", "systemd-tmpfiles", "systemctl",
                 "udevadm", "find", "rm"):
        command = commands / name
        command.write_bytes(b"#!/bin/sh\nexit 0\n")
        command.chmod(0o755)
    env = dict(os.environ, PATH=str(commands))
    for name, action in (("postinst", "configure"), ("prerm", "upgrade"), ("prerm", "remove")):
        script = stage / "DEBIAN" / name
        assert script.stat().st_mode & 0o111
        # Invoke the script itself so a bad /bin/sh\r interpreter cannot be hidden by `sh -c` or read_text().
        subprocess.run([str(script), action], check=True, env=env, timeout=10)


@pytest.mark.skipif(not shutil.which("dpkg-deb"), reason="dpkg-deb is needed to inspect the supplied artifact")
def test_supplied_store_artifact_has_untranslated_linux_maintainer_script_bytes(tmp_path):
    package = os.environ.get("QUARTERMASTER_STORE_DEB")
    if not package:
        pytest.skip("No store artifact supplied")
    stage = tmp_path / "control"
    subprocess.run(["dpkg-deb", "-e", package, str(stage)], check=True)
    for name in ("postinst", "prerm"):
        data = (stage / name).read_bytes()
        assert data.startswith(b"#!/bin/sh\n") and b"\r" not in data, name
