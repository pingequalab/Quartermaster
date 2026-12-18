"""Display shortening must not change direct versus managed scan decisions."""

from types import SimpleNamespace

import pytest

from quartermaster.radio import wifi


@pytest.mark.parametrize("before", [None, True])
@pytest.mark.parametrize("error,kind", [
    ("command failed: Operation not permitted (-1)", "permission"),
    ("Operation not permitted (-1)\ncommand failed: Device or resource busy (-16)", "permission"),
    ("diagnostic " * 20 + "Operation not permitted (-1)", "permission"),
    ("permission refused (-1)\n" + "trailing diagnostic " * 20, "permission"),
    ("OPERATION NOT PERMITTED\ntrailing diagnostic", "permission"),
    ("command failed: Device or resource busy (-16)", "busy"),
    ("Device or resource busy (-16)\n" + "trailing diagnostic " * 20, "busy"),
    ("diagnostic " * 20 + "Device or resource busy (-16)", "busy"),
    ("DEVICE IS BUSY\ntrailing diagnostic", "busy"),
    ("command failed: No buffer space available (-105)", "other"),
    ("unknown failure\n" + "trailing diagnostic " * 20, "other"),
    ("", "other"),
    (None, "other"),
])
def test_full_diagnostic_controls_future_direct_attempts(monkeypatch, before, error, kind):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    commands, managed = [], []

    def run(args, **kwargs):
        commands.append(args)
        return SimpleNamespace(returncode=1, stdout="", stderr=error)

    scanner = wifi.AdapterScanner({"interface": "wlan1"}, runner=run, clock=lambda: 12.0)
    scanner.direct = before
    scanner._managed_sweep = lambda started: managed.append(started) or ""
    expected = False if kind == "permission" or kind == "other" and before is None else before
    for _ in range(2):
        assert scanner.scan() == []
        assert scanner.direct is expected and scanner.method == "nm+iw"
    assert commands == [["iw", "dev", "wlan1", "scan"]] * (1 if expected is False else 2)
    assert managed == [12.0, 12.0]
    assert scanner.sweeps == 2 and scanner.last_sweep_seconds == 0
    display = ((error or "").strip() or "direct scan failed").splitlines()[-1][:80]
    assert scanner._direct_error == display and len(scanner._direct_error) <= 80


def test_selected_frequency_failure_keeps_only_the_short_display_detail(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: name)
    detail = "trailing diagnostic " * 20
    scanner = wifi.AdapterScanner(
        {"interface": "wlan1", "scan_freqs": [5180]},
        runner=lambda *a, **kw: SimpleNamespace(
            returncode=1, stdout="", stderr="Operation not permitted (-1)\n" + detail))
    with pytest.raises(wifi.ScanUnavailable) as caught:
        scanner.scan()
    assert str(caught.value) == detail[:80]
    assert scanner.direct is False and scanner.sweeps == 0


def test_successful_direct_auto_scan_still_returns_without_managed_fallback(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: name)
    now, commands = [3.0], []
    text = "BSS 02:00:00:00:00:01(on wlan1)\n\tfreq: 5180\n\tsignal: -50.00 dBm\n\tSSID: test\n"

    def run(args, **kwargs):
        commands.append(args)
        now[0] += 0.25
        return SimpleNamespace(returncode=0, stdout=text, stderr="")

    scanner = wifi.AdapterScanner({"interface": "wlan1"}, runner=run, clock=lambda: now[0])
    scanner._managed_sweep = lambda started: pytest.fail("A successful direct sweep needs no fallback")
    for _ in range(2):
        found = scanner.scan()
        assert len(found) == 1 and found[0]["frequency"] == 5180
        assert scanner.last_sweep_seconds == 0.25
        assert scanner.direct is True and scanner.method == "iw"
    assert commands == [["iw", "dev", "wlan1", "scan"]] * 2
