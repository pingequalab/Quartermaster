import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from quartermaster import __main__
from quartermaster.lora import sx1262
from quartermaster.online import updates_check
from quartermaster.system import hardware
from tools import build_deb


@pytest.mark.parametrize("profile", ["st7735-128", "st7789-240"])
def test_pi_probe_uses_usb_gps_without_probing_the_hat(profile, monkeypatch, capsys):
    monkeypatch.setattr(__main__.os, "umask", lambda _: None)
    def ports(*, cardputer):
        assert not cardputer
        return [{"path": "/dev/ttyACM0", "label": "USB GPS"}]

    monkeypatch.setattr(hardware, "gps_candidates", ports)
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: [])
    monkeypatch.setattr(hardware, "stalled_usb_adapters", lambda: [])
    monkeypatch.setattr(sx1262, "Cap", lambda: pytest.fail("Pi probe tried to open the Cap"))
    assert __main__.main(["--display", profile, "--probe"]) == 0
    assert capsys.readouterr().out.splitlines() == ["display  " + profile, "gps   /dev/ttyACM0  USB GPS"]


@pytest.mark.parametrize("profile", ["st7735-128", "st7789-240"])
def test_handheld_entry_opens_selected_hat_and_closes_it_on_exit(profile, monkeypatch, tmp_path):
    from unittest.mock import Mock
    from quartermaster.system import config
    from quartermaster.modes import engine
    from quartermaster.logbook.gnss import GPS
    from quartermaster.ui import app, hat

    panel, buttons = Mock(), Mock()
    original_dir = Path.cwd()
    opened_from = []

    def open_panel(selected):
        assert selected == profile
        assert "LG_WD" not in os.environ
        directory = Path.cwd()
        assert directory != original_dir and directory.stat().st_mode & 0o777 == 0o700
        os.mkfifo(directory / ".lgd-nfy0")
        opened_from.append(directory)
        return panel

    monkeypatch.setattr(hat, "HatDisplay", open_panel)
    monkeypatch.setenv("LG_WD", "old-gpio-directory")
    monkeypatch.setattr(hat, "HatInput", lambda: buttons)
    monkeypatch.setattr(__main__.os, "umask", lambda _: None)
    monkeypatch.setattr(__main__.signal, "signal", lambda *_: None)
    monkeypatch.setattr(engine, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setattr(config, "load", lambda: {"gps_source": "/dev/ttyS0"})
    monkeypatch.setattr(GPS, "run", lambda self, stopped: stopped.wait(5))
    ports = [{"path": "/dev/ttyACM0", "label": "USB GPS"}]
    find_ports = Mock(return_value=ports)
    monkeypatch.setattr(hardware, "gps_candidates", find_ports)
    seen = []

    def create(display, keyboard, gps, cfg, *, root, splash, hw, cap, updates, intro):
        assert display is panel and keyboard is buttons
        assert Path.cwd() == original_dir and opened_from[0].is_dir()
        assert gps.mode == "auto" and not gps.rails.paths and not cap.cardputer
        assert gps.candidates is hw._gps_ports
        assert gps.candidates() == ports
        find_ports.assert_called_once_with(cardputer=False)
        assert updates is updates_check.check_pi and not splash and intro is None
        instance = Mock(logs_dir=tmp_path)
        seen.append(instance)
        return instance

    monkeypatch.setattr(app, "App", create)
    assert __main__.main(["--display", profile, "--no-splash"]) == 0
    assert len(opened_from) == 1 and not opened_from[0].exists() and Path.cwd() == original_dir
    assert os.environ["LG_WD"] == "old-gpio-directory"
    seen[0].run.assert_called_once_with()
    buttons.close.assert_called_once_with()
    panel.close.assert_called_once_with()


def test_pi_update_checks_only_releases_with_a_pi_artifact():
    def github(*releases):
        def fetch(url, _):
            assert url == updates_check.PI_RELEASES
            return json.dumps(releases).encode()
        return fetch
    def release(tag, asset, **extra):
        return dict(tag_name=tag, assets=[{"name": asset}], **extra)
    cardputer = release("v2.0.0", "quartermaster.deb")
    missing = release("pi-v2.0.0", "quartermaster-pi_1.9.0_all.deb")
    draft = release("pi-v3.0.0", "quartermaster-pi_3.0.0_all.deb", draft=True)
    pi = release("pi-v1.3.0", "quartermaster-pi_1.3.0_all.deb", prerelease=True)
    older = release("pi-v1.2.5", "quartermaster-pi_1.2.5_all.deb", prerelease=True)
    assert updates_check.check_pi("1.2.5", github(cardputer, missing, draft))[0] == updates_check.UNKNOWN
    assert updates_check.check_pi("1.2.5", github(cardputer, older, pi, missing))[:2] == (updates_check.GITHUB, "1.3.0")
    assert updates_check.check_pi("1.3.0", github(pi))[0] == updates_check.LATEST


@pytest.mark.skipif(not shutil.which("dpkg-deb"), reason="building a Debian package requires dpkg-deb")
def test_pi_installer_contains_both_profiles_and_an_unprivileged_launcher(tmp_path):
    deb = build_deb.build(tmp_path, "pi")
    meta = subprocess.check_output(["dpkg-deb", "-f", str(deb)], text=True)
    assert "Package: quartermaster-pi\n" in meta and "Conflicts: quartermaster\n" in meta
    assert "python3-luma.lcd" in meta and "python3-gpiozero" in meta
    depends = subprocess.check_output(["dpkg-deb", "-f", str(deb), "Depends"], text=True).strip().split(", ")
    assert "python3 (>= 3.11)" in depends
    assert "adduser" in depends  # Both packages create the helper's nonlogin identity.
    assert {"firmware-realtek", "firmware-mediatek", "firmware-atheros"} <= set(depends)
    assert "gh0st-wifi" not in meta
    stage = tmp_path / "unpack"
    subprocess.run(["dpkg-deb", "--raw-extract", str(deb), str(stage)], check=True)
    launcher = stage / "usr/bin/quartermaster"
    assert launcher.stat().st_mode & 0o111
    assert 'quartermaster --display "$display" "$@"' in launcher.read_text()
    assert (stage / "etc/quartermaster/display").read_text().strip() == "st7735-128"
    assert (stage / "DEBIAN/conffiles").read_text().strip() == "/etc/quartermaster/display"
    assert (stage / "usr/lib/quartermaster/app/quartermaster/ui/hat.py").is_file()
    for name in ("ui/orientation.py", "ui/hg_screen.py", "system/hg_hat.py"):
        assert (stage / "usr/lib/quartermaster/app/quartermaster" / name).is_file()
    for name in ("online/stats.py", "online/sitelogos.py", "ui/stats_screen.py", "assets/logos/wardrift.png"):
        assert (stage / "usr/lib/quartermaster/app/quartermaster" / name).is_file(), name
    assert not any(stage.rglob("__pycache__"))
    unit = (stage / "usr/lib/systemd/system/quartermaster@.service").read_text()
    assert "User=%i\n" in unit and "%I" not in unit and "ExecStart=/usr/bin/quartermaster\n" in unit
    doc = stage / "usr/share/doc/quartermaster-pi"
    guide, source = (doc / "diy.md").read_text(encoding="utf-8"), (build_deb.HERE / "docs/diy.md").read_text()
    assert build_deb.LINK.sub("]()", guide) == build_deb.LINK.sub("]()", source)
    version = json.loads((build_deb.HERE / "app-builder.json").read_text())["version"]
    on_github = "%s/blob/pi-v%s/" % (build_deb.HOMEPAGE, version)
    for target in build_deb.LINK.findall(guide) + re.findall(r'<img src="([^"]+)"', guide):
        if target.startswith(on_github):
            path = build_deb.HERE / target[len(on_github):].partition("#")[0]
            assert path.is_file() and path.suffix == ".md", target
        elif not target.startswith(("#", "https://")):
            assert (doc / target).is_file(), target
    assert on_github + "docs/guide/alerts.md#on-a-diy-raspberry-pi" in guide
    assert (doc / "screens/waveshare-preview.png").is_file()
    source, shipped = build_deb.HERE / "docs/screens/diy", stage / "usr/share/doc/quartermaster-pi/screens/diy"
    pictures = sorted(path.relative_to(source) for path in source.rglob("*.png"))
    assert {path.parent.name for path in pictures} == {"128", "240"}
    assert sorted(path.relative_to(shipped) for path in shipped.rglob("*") if path.is_file()) == pictures
    assert all((shipped / path).read_bytes() == (source / path).read_bytes() for path in pictures)
    assert not (stage / "usr/share/APPLaunch").exists()
    assert (stage / "usr/lib/quartermaster/app/quartermaster/ui/hat_link.py").is_file()
    assert not (stage / "usr/lib/tmpfiles.d/quartermaster.conf").exists()


@pytest.mark.parametrize("ending", ["\n", ""])
def test_the_launcher_reads_the_display_setting_with_or_without_a_line_end(tmp_path, ending):
    build_deb.pi_layout(tmp_path / "stage")
    script = (tmp_path / "stage/usr/bin/quartermaster").read_text()
    (tmp_path / "display").write_text("st7789-240" + ending)
    python = tmp_path / "python3"
    python.write_text('#!/bin/sh\necho "$@"\n')
    python.chmod(0o755)
    for path, ours in (("/etc/quartermaster/display", tmp_path / "display"), ("/usr/lib/quartermaster/app", tmp_path),
                       ("/usr/bin/python3", python)):
        assert path in script
        script = script.replace(path, str(ours))
    run = subprocess.run(["sh", "-c", script, "quartermaster", "--no-splash"], capture_output=True, text=True)
    assert (run.returncode, run.stdout) == (0, "-m quartermaster --display st7789-240 --no-splash\n"), run


def maintainer_script(tmp_path, name, app_dir, *args):
    """Run a maintainer script of the package with the system commands it calls standing in, for the app folder
    given. Returns the groups it gave a login user."""
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    added = tmp_path / "usermod.log"
    helper_user, helper_group = tmp_path / "helper-passwd", tmp_path / "helper-group"
    adduser_log = tmp_path / "adduser.log"
    getent = '''files=no
if [ "$1" = -s ]; then files=yes; shift 2; fi
case "$1:$2" in
 passwd:quartermaster-radio-helper)
  if [ "$files" = no ] && [ -f "%(dynamic)s" ]; then cat "%(dynamic)s"; exit 0; fi
  [ -f "%(user)s" ] && cat "%(user)s"; exit $? ;;
 group:quartermaster-radio-helper) [ -f "%(group)s" ] && cat "%(group)s"; exit $? ;;
 passwd:) echo "kal:x:1000:1000::/home/kal:/bin/sh"; [ ! -f "%(user)s" ] || cat "%(user)s" ;;
 group:*) exit 0 ;;
 *) exit 1 ;;
esac
''' % {"user": helper_user, "group": helper_group, "dynamic": tmp_path / "helper-nss-only"}
    adduser = '''printf '%%s\\n' "$*" >> "%s"
printf '%%s\\n' 'quartermaster-radio-helper:x:123:123::/nonexistent:/usr/sbin/nologin' > "%s"
printf '%%s\\n' 'quartermaster-radio-helper:x:123:' > "%s"
''' % (adduser_log, helper_user, helper_group)
    for command, body in (("getent", getent), ("adduser", adduser),
                          ("usermod", 'echo "$2" >> "%s"' % added), ("addgroup", "exit 0"), ("systemctl", "exit 0"),
                          ("udevadm", "exit 0"), ("systemd-tmpfiles", "exit 0")):
        (tools / command).write_text("#!/bin/sh\n%s\n" % body)
        (tools / command).chmod(0o755)
    if not (tools / "python3").exists():
        (tools / "python3").symlink_to(sys.executable)
    script = (build_deb.HERE / "packaging" / name).read_text().replace("/usr/lib/quartermaster/app", str(app_dir))
    env = dict(os.environ, PATH="%s:%s" % (tools, os.environ.get("PATH", "/usr/bin:/bin")))
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    subprocess.run(["sh", "-c", script, name, *args], check=True, env=env)
    groups = added.read_text().split() if added.exists() else []
    added.unlink(missing_ok=True)
    return groups


def test_helper_account_is_created_once_without_login_home_or_extra_groups(tmp_path):
    app_dir = tmp_path / "app"
    maintainer_script(tmp_path, "postinst", app_dir, "configure")
    expected = ("--system --group --no-create-home --home /nonexistent "
                "--shell /usr/sbin/nologin quartermaster-radio-helper")
    assert (tmp_path / "adduser.log").read_text().splitlines() == [expected]
    maintainer_script(tmp_path, "postinst", app_dir, "configure")
    assert (tmp_path / "adduser.log").read_text().splitlines() == [expected]
    # A retained system identity must not be deleted or have its UID recycled by uninstall.
    maintainer_script(tmp_path, "prerm", app_dir, "remove")
    assert (tmp_path / "helper-passwd").is_file()


@pytest.mark.parametrize("uid,gid,home,shell,group", [
    (0, 123, "/nonexistent", "/usr/sbin/nologin", "quartermaster-radio-helper:x:123:"),
    (1000, 123, "/nonexistent", "/usr/sbin/nologin", "quartermaster-radio-helper:x:123:"),
    (123, 0, "/nonexistent", "/usr/sbin/nologin", "quartermaster-radio-helper:x:0:"),
    (123, 123, "/home/other", "/usr/sbin/nologin", "quartermaster-radio-helper:x:123:"),
    (123, 123, "/nonexistent", "/bin/sh", "quartermaster-radio-helper:x:123:"),
    (123, 123, "/nonexistent", "/usr/sbin/nologin", "quartermaster-radio-helper:x:124:"),
    (123, 123, "/nonexistent", "/usr/sbin/nologin", "quartermaster-radio-helper:x:123:other"),
])
def test_helper_account_collision_stops_install_without_adopting_or_modifying_it(tmp_path, uid, gid, home, shell, group):
    account = "quartermaster-radio-helper:x:%s:%s::%s:%s\n" % (uid, gid, home, shell)
    (tmp_path / "helper-passwd").write_text(account)
    (tmp_path / "helper-group").write_text(group + "\n")
    with pytest.raises(subprocess.CalledProcessError):
        maintainer_script(tmp_path, "postinst", tmp_path / "app", "configure")
    assert (tmp_path / "helper-passwd").read_text() == account
    assert not (tmp_path / "adduser.log").exists() and not (tmp_path / "usermod.log").exists()


@pytest.mark.parametrize("existing", ["helper-group", "helper-nss-only"])
def test_helper_group_or_dynamic_name_alone_cannot_be_adopted(tmp_path, existing):
    entry = ("quartermaster-radio-helper:x:123:" if existing == "helper-group" else
             "quartermaster-radio-helper:x:64165:64165::/nonexistent:/usr/sbin/nologin")
    (tmp_path / existing).write_text(entry + "\n")
    with pytest.raises(subprocess.CalledProcessError):
        maintainer_script(tmp_path, "postinst", tmp_path / "app", "configure")
    assert not (tmp_path / "helper-passwd").exists()
    assert not (tmp_path / "adduser.log").exists() and not (tmp_path / "usermod.log").exists()


def test_the_pi_package_gives_only_the_groups_it_uses_and_compiles_its_modules_once_installed(tmp_path):
    app_dir = tmp_path / "app"
    assert {"video", "i2c"} <= set(maintainer_script(tmp_path, "postinst", app_dir, "configure"))
    package = app_dir / "quartermaster" / "ui"
    package.mkdir(parents=True)
    (package.parent / "__init__.py").write_text("")
    (package / "square.py").write_text("SIZE = 128\n")
    groups = maintainer_script(tmp_path, "postinst", app_dir, "configure")
    assert {"input", "gpio", "spi", "dialout", "quartermaster-radio"} <= set(groups)
    assert not {"video", "render", "i2c"} & set(groups)
    assert list(package.glob("__pycache__/square.*.pyc")) and list(package.parent.glob("__pycache__/*.pyc"))
    for action in ("upgrade", "remove"):
        maintainer_script(tmp_path, "prerm", app_dir, action)
        assert not list(app_dir.rglob("__pycache__")) and (package / "square.py").is_file()
        maintainer_script(tmp_path, "postinst", app_dir, "configure")
