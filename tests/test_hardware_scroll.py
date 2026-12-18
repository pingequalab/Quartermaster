"""Hardware focus remains visible without scrolling the last card to an empty page."""

from types import SimpleNamespace

import pytest

from quartermaster.ui import gfx
from quartermaster.ui.keys import Key
from quartermaster.ui.screens.hardware import Hardware


@pytest.fixture
def hardware_list(monkeypatch):
    cards = [{"tag": "USB", "color": gfx.GOLD, "title": "Adapter %d" % i} for i in range(5)]
    cards += [{"tag": "GPS", "color": gfx.GREEN, "title": "GPS locked"},
              {"tag": "BT", "color": gfx.CYAN, "title": "Built-in Bluetooth",
               "radio": {"name": "hci0", "external": False}}]
    screen = Hardware()
    monkeypatch.setattr(screen, "cards", lambda app: cards)
    rectangles = []
    rect = gfx.Canvas.rect

    def record(canvas, box, **kwargs):
        if box[0] == 4 and box[2] == gfx.W - 9:
            rectangles.append((box, kwargs.get("outline")))
        return rect(canvas, box, **kwargs)

    monkeypatch.setattr(gfx.Canvas, "rect", record)

    def render():
        rectangles.clear()
        screen.render(gfx.Canvas(), None)
        return list(rectangles)

    return screen, cards, render


def test_focus_moves_before_the_page_scrolls(hardware_list):
    screen, cards, render = hardware_list
    for index in range(screen.VISIBLE):
        if index:
            screen.handle(Key("DOWN"), None)
        rows = render()
        assert screen.offset == 0
        assert len(rows) == screen.VISIBLE
        assert [i for i, (_, color) in enumerate(rows) if color == gfx.GOLD] == [index]


def test_last_card_keeps_a_full_page_and_correct_action(hardware_list, monkeypatch):
    screen, cards, render = hardware_list
    app = SimpleNamespace(cfg={})
    for _ in range(len(cards) + 5):
        screen.handle(Key("DOWN"), app)
        render()
    rows = render()
    assert len(rows) == screen.VISIBLE
    assert screen.top == len(cards) - 1
    assert screen.offset == len(cards) - screen.VISIBLE
    assert rows[-1][1] == gfx.GOLD
    assert all(color != gfx.GOLD for _, color in rows[:-1])
    chosen = []
    monkeypatch.setattr("quartermaster.ui.screens.radio_assignments.choose_radio",
                        lambda owner, radio: chosen.append((owner, radio)))
    screen.handle(Key("ENTER"), app)
    assert chosen == [(app, cards[-1]["radio"])]
    assert app.cfg == {}
    screen.handle(Key("UP"), app)
    rows = render()
    assert screen.offset == len(cards) - screen.VISIBLE
    assert rows[-2][1] == gfx.GOLD  # GPS is focused even though it has no action.
    assert screen.selectable_radio(app) is None


@pytest.mark.parametrize("remaining", [0, 1, 3, 5, 6])
def test_unplugged_hardware_cannot_leave_an_empty_scrolled_page(hardware_list, remaining):
    screen, cards, render = hardware_list
    screen.top = len(cards) - 1
    render()
    del cards[remaining:]
    rows = render()
    assert len(rows) == min(remaining, screen.VISIBLE)
    assert screen.top == max(0, remaining - 1)
    assert screen.offset == max(0, remaining - screen.VISIBLE)
    if rows:
        assert rows[-1][1] == gfx.GOLD
    else:
        assert screen.selectable_radio(None) is None


def test_up_at_start_does_not_scroll_or_wrap(hardware_list):
    screen, cards, render = hardware_list
    for _ in range(10):
        screen.handle(Key("UP", repeat=True), None)
    rows = render()
    assert screen.top == screen.offset == 0
    assert len(rows) == screen.VISIBLE and rows[0][1] == gfx.GOLD
