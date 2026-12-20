"""One local name history follows normal navigation without controlling any radio."""

import pytest

from quartermaster.logbook.wifi_names import NameHistory
from quartermaster.system import config
from quartermaster.ui.app import App
from quartermaster.ui.keys import ScriptedInput
from tests.fakes import Boards, Display, Gps
from tests.test_core import NOW
from tests.test_recon import wifi


def app_with_history(tmp_path):
    history = NameHistory(tmp_path, clock=lambda: NOW)
    app = App(Display(), ScriptedInput(), Gps(), config.load(tmp_path / "config.json"),
              root=tmp_path, hw=Boards(), splash=False, wifi_names=history,
              accounts_path=tmp_path / "accounts.json", config_path=tmp_path / "config.json")
    return app, history


def test_default_modes_share_memory_without_starting_another_radio(tmp_path):
    app, history = app_with_history(tmp_path)
    try:
        drive = app.wardrive_factory(app.cfg, app.gps)
        assert drive.wifi_names is app.recon.wifi_names is history
        net = dict(wifi("02:00:00:00:01:23", "Earlier name"), capabilities="[WPA2-PSK-CCMP][ESS]")
        drive._wifi_seen(net, NOW, None, -100)
        app.recon.observe("wifi", dict(net, ssid=""), now=NOW + 1)
        result = app.recon.devices[("wifi", net["bssid"])]
        assert result["name"] == ""
        assert result["previous_name"] == "Earlier name"
        assert result["category"] is None
        assert drive.fleet is app.recon.fleet is None
        assert not (tmp_path / "wifi-names.json").exists()
    finally:
        app.shutdown()


def test_history_closes_even_if_another_shutdown_step_fails(tmp_path, monkeypatch):
    app, history = app_with_history(tmp_path)
    closed = []
    monkeypatch.setattr(history, "close", lambda: closed.append("history"))
    monkeypatch.setattr(app.top_board, "close", lambda: closed.append("board"))
    monkeypatch.setattr(app.launcher, "close", lambda **kwargs: closed.append("launcher"))

    def fail():
        raise RuntimeError("shutdown fixture")

    monkeypatch.setattr(app, "_shutdown", fail)
    with pytest.raises(RuntimeError, match="shutdown fixture"):
        app.shutdown()
    assert closed == ["history", "board", "launcher"]
