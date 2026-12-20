"""Settings > Theme: Dark is the look the app has always had, and Light, BWM and WDGWars draw the same screens in
their own colors."""

import json
import time

from PIL import ImageDraw
import pytest

from quartermaster.system import config
from quartermaster.ui import gfx, icons, screens, splash
from tests.fakes import Display
from tests.test_ui import make_app, press
from tools import render_screens

OTHERS = ("light", "bwm", "wdgwars")
PALETTE = ("BG", "SURFACE", "SURFACE_2", "LINE", "GREEN", "TEXT", "MUTED", "FAINT", "AMBER", "RED", "CYAN", "GOLD",
           "GOLD_DIM", "GOLD_INK", "VIOLET", "PINK", "HACKER", "ROSE", "ALARM_FILL", "WATCH_FILL", "GLASS_FILL",
           "BANNER_TEXT")
# Drawn as written in every theme: white on the red marks, the red of those marks, and the white card on About with
# its black and gray words.
SAME_IN_EVERY_THEME = {gfx.WHITE, (150, 24, 28), (0, 0, 0), (90, 90, 90)}


def luminance(color):
    def linear(value):
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    return 0.2126 * linear(color[0]) + 0.7152 * linear(color[1]) + 0.0722 * linear(color[2])


def contrast(one, other):
    high, low = sorted((luminance(one), luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class Seen(dict):
    """A theme that changes no color and notes every color it is asked for."""

    def __init__(self):
        super().__init__((color, color) for color in gfx.LIGHT)
        self.asked = set()

    def get(self, color, default=None):
        self.asked.add(color)
        return super().get(color, default)


def test_the_setting_lists_four_themes_and_dark_is_the_one_a_new_install_has(tmp_path):
    choices = next(choices for key, _, choices, _ in config.SETTINGS if key == "theme")
    assert choices == [("dark", "Dark"), ("light", "Light"), ("bwm", "BWM"), ("wdgwars", "WDGWars")]
    assert [value for value, _ in choices] == list(gfx.THEMES)
    assert config.load(tmp_path / "none.json")["theme"] == "dark"
    (tmp_path / "odd.json").write_text(json.dumps({"theme": "neon"}), encoding="utf-8")
    assert config.load(tmp_path / "odd.json")["theme"] == "dark"
    (tmp_path / "set.json").write_text(json.dumps({"theme": "bwm"}), encoding="utf-8")
    assert config.load(tmp_path / "set.json")["theme"] == "bwm"


def test_dark_draws_every_color_as_written_with_pillows_own_pen(tmp_path):
    app = make_app(tmp_path)
    assert app.cfg["theme"] == "dark" and gfx.THEMES["dark"] is None
    c = gfx.Canvas()
    assert c.plain and type(c.draw) is ImageDraw.ImageDraw
    assert c.image.getpixel((0, 0)) == gfx.BG
    for name in PALETTE:
        color = getattr(gfx, name)
        assert gfx.themed(color) == color and c.hue(color) == color
    c.rect((0, 0, 9, 9), fill=gfx.GOLD)
    assert c.image.getpixel((4, 4)) == gfx.GOLD == (245, 179, 1)
    assert c.art("biscuitshop-logo.png", (24, 24)) is gfx.image("biscuitshop-logo.png", (24, 24))
    assert c.art("quartermaster-logo-dark.png", (22, 16)) is gfx.image("quartermaster-logo-dark.png", (22, 16))


@pytest.mark.parametrize("name", OTHERS)
def test_a_theme_has_its_own_color_for_every_color_of_the_palette(name):
    theme = gfx.THEMES[name]
    for constant in PALETTE:
        assert getattr(gfx, constant) in theme, constant
    for derived in (gfx.dim(gfx.RED), gfx.dim(gfx.AMBER), gfx.lift(gfx.ALARM_FILL), gfx.lift(gfx.WATCH_FILL),
                    gfx.lift(gfx.GLASS_FILL)):
        assert derived in theme
    assert set(theme) == set(gfx.LIGHT)
    for color in theme.values():
        assert len(color) == 3 and all(type(part) is int and 0 <= part <= 255 for part in color)
        assert theme.get(color, color) == color, "a color drawn twice must not change twice"
    assert not SAME_IN_EVERY_THEME & set(theme)


@pytest.mark.parametrize("name", OTHERS)
def test_a_theme_keeps_its_words_and_marks_easy_to_read(name):
    theme = gfx.THEMES[name]

    def shown(color):
        return theme.get(color, color)
    for ground in (gfx.BG, gfx.SURFACE, gfx.SURFACE_2):
        assert contrast(shown(gfx.TEXT), shown(ground)) >= 12
        assert contrast(shown(gfx.MUTED), shown(ground)) >= 4.5
        for ink in (gfx.GOLD, gfx.GREEN, gfx.AMBER, gfx.RED, gfx.CYAN, gfx.VIOLET, gfx.PINK, gfx.HACKER, gfx.ROSE):
            assert contrast(shown(ink), shown(ground)) >= 4.2, (ink, ground)
    for fill in (gfx.GOLD, gfx.RED):
        assert contrast(shown(gfx.GOLD_INK), shown(fill)) >= 5
    for tag in (gfx.GREEN, gfx.CYAN, gfx.VIOLET, gfx.AMBER, gfx.RED, gfx.GOLD, gfx.MUTED, gfx.PINK, gfx.HACKER,
                gfx.ROSE):
        assert contrast(shown(gfx.BG), shown(tag)) >= 4.5, tag
    for fill, edge in ((gfx.ALARM_FILL, gfx.RED), (gfx.WATCH_FILL, gfx.AMBER), (gfx.WATCH_FILL, gfx.GOLD),
                       (gfx.GLASS_FILL, gfx.VIOLET)):
        assert contrast(shown(edge), shown(fill)) >= 4.2
        assert contrast(shown(gfx.TEXT), shown(fill)) >= 10 and contrast(shown(gfx.BANNER_TEXT), shown(fill)) >= 7


def test_the_themes_are_what_their_names_say():
    light, bwm, wdgwars = (gfx.THEMES[name] for name in OTHERS)
    assert luminance(light[gfx.BG]) > 0.85 and luminance(light[gfx.TEXT]) < 0.02
    assert bwm[gfx.BG] == (0, 0, 0) and wdgwars[gfx.BG] == (0, 0, 0)
    red, green, blue = bwm[gfx.GOLD]
    assert red > 240 and green < 20 and blue < 20
    for color in (bwm[gfx.SURFACE], bwm[gfx.SURFACE_2], bwm[gfx.LINE], bwm[gfx.GOLD_DIM]):
        assert color[0] > color[1] and color[0] > color[2]
    assert wdgwars[gfx.GOLD] == (0, 229, 255) and wdgwars[gfx.CYAN] == (168, 85, 247)
    assert wdgwars[gfx.VIOLET] == (255, 45, 149) and wdgwars[gfx.RED] == (255, 0, 77)
    assert wdgwars[gfx.GREEN] == (0, 228, 54) and wdgwars[gfx.AMBER] == (251, 191, 36)


@pytest.mark.parametrize("name", OTHERS)
def test_a_theme_colors_the_ground_shapes_words_and_icons(name):
    theme = gfx.THEMES[name]
    assert gfx.set_theme(name) == name
    c = gfx.Canvas()
    assert not c.plain and c.image.getpixel((0, 0)) == theme[gfx.BG]
    c.rect((0, 0, 9, 9), fill=gfx.GOLD, outline=gfx.LINE)
    assert c.image.getpixel((4, 4)) == theme[gfx.GOLD] and c.image.getpixel((0, 4)) == theme[gfx.LINE]
    c.rect((20, 0, 39, 19), fill=gfx.SURFACE_2, radius=4)
    assert c.image.getpixel((30, 10)) == theme[gfx.SURFACE_2]
    c.draw.ellipse((40, 0, 59, 19), fill=gfx.GREEN)
    assert c.image.getpixel((50, 10)) == theme[gfx.GREEN]
    c.line((0, 30, 60, 30), fill=gfx.RED)
    assert c.image.getpixel((30, 30)) == theme[gfx.RED]
    c.rect((0, 40, 80, 70), fill=gfx.BG)
    c.text((2, 42), "MMMM", gfx.font("bold", 16), gfx.TEXT)
    assert theme[gfx.TEXT] in {c.image.getpixel((x, y)) for x in range(2, 60) for y in range(42, 62)}
    c.put((2.5, 80.5), "MMMM", gfx.font("bold", 16), gfx.AMBER)
    assert theme[gfx.AMBER] in {c.image.getpixel((x, y)) for x in range(2, 60) for y in range(80, 100)}
    icons.draw(c, "record", 100, 0, 18, gfx.CYAN)
    assert c.image.getpixel((109, 9)) == theme[gfx.CYAN]
    c.tag(130, 0, "5", gfx.CYAN)
    assert c.image.getpixel((131, 5)) == theme[gfx.CYAN]
    c.rect((160, 0, 179, 19), fill=gfx.WHITE)
    c.rect((180, 0, 199, 19), fill=(150, 24, 28))
    assert c.image.getpixel((170, 10)) == gfx.WHITE and c.image.getpixel((190, 10)) == (150, 24, 28)


def test_every_color_a_screen_draws_has_a_place_in_the_themes(tmp_path, monkeypatch):
    """Every screen of the screenshots is drawn, on the Cardputer and on both HATs, and each color it asks for is
    one the themes know or one that is the same in all of them. A color written straight into a screen would stay
    as it is on a light ground."""
    seen = Seen()
    monkeypatch.setitem(gfx.THEMES, "seen", seen)
    monkeypatch.setattr(render_screens.tones, "find_player", lambda: None)
    render_screens.old_logs(tmp_path)
    app = render_screens.build(tmp_path, theme="seen")
    render_screens.tour(app, tmp_path, lambda name: render_screens.steady(app))
    app.shutdown()
    for profile, size in render_screens.HATS:
        home = tmp_path / profile
        render_screens.old_logs(home)
        app = render_screens.build(home, render_screens.Hat(profile, size), theme="seen")
        render_screens.tour(app, home, lambda name: render_screens.steady(app))
        app.shutdown()
    colors = {color for color in seen.asked if isinstance(color, tuple)}
    assert len(colors) > 20 and {gfx.GOLD, gfx.TEXT, gfx.SURFACE, gfx.ALARM_FILL, gfx.BANNER_TEXT} <= colors
    assert colors - set(gfx.LIGHT) <= SAME_IN_EVERY_THEME, sorted(colors - set(gfx.LIGHT) - SAME_IN_EVERY_THEME)


def test_the_theme_changes_at_once_from_settings_and_is_there_at_the_next_start(tmp_path):
    app = make_app(tmp_path)
    before = app.compose()
    assert before.getpixel((160, 8)) == gfx.SURFACE and before.getpixel((2, 100)) == gfx.BG
    press(app, "S")
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "theme")
    assert app.screen.value(app, "theme") == "Dark"
    picture = press(app, "RIGHT")
    assert app.cfg["theme"] == "light" and app.screen.value(app, "theme") == "Light"
    assert picture.getpixel((160, 8)) == gfx.LIGHT[gfx.SURFACE]
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["theme"] == "light"
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Picker)
    assert [label for _, label, _ in app.screen.options] == ["Dark", "Light", "BWM", "WDGWars"]
    press(app, "DOWN", "DOWN", "ENTER")
    assert app.cfg["theme"] == "wdgwars"
    press(app, "ESC")
    app.toast_until = 0
    picture = app.compose()
    assert picture.getpixel((2, 100)) == (0, 0, 0)
    assert gfx.WDGWARS[gfx.GOLD] in {picture.getpixel((x, y)) for x in range(28, 150) for y in range(2, 16)}
    again = make_app(tmp_path)
    again.screen.index = app.screen.index
    assert again.cfg["theme"] == "wdgwars" and again.compose().tobytes() == picture.tobytes()
    press(again, "S")
    again.screen.index = next(i for i, item in enumerate(again.screen.items) if item[0] == "theme")
    press(again, "RIGHT")
    assert again.cfg["theme"] == "dark"
    press(again, "ESC")
    again.screen.index, again.toast_until = 0, 0
    assert again.compose().tobytes() == before.tobytes()


@pytest.mark.parametrize("size", [128, 240])
def test_the_square_screens_of_the_hats_follow_the_theme(size, tmp_path, monkeypatch):
    monkeypatch.setattr(Display, "profile", {128: "st7735-128", 240: "st7789-240"}[size], raising=False)
    monkeypatch.setattr(Display, "width", size, raising=False)
    monkeypatch.setattr(Display, "height", size, raising=False)
    dark = make_app(tmp_path / "dark").compose()
    center = size // 2, size // 2
    assert dark.getpixel(center) == gfx.SURFACE
    light = make_app(tmp_path / "light", theme="light").compose()
    assert light.getpixel(center) == gfx.LIGHT[gfx.SURFACE]
    assert luminance(light.getpixel(center)) > luminance(dark.getpixel(center))
    app = make_app(tmp_path / "bwm", theme="bwm")
    picture = app.compose()
    assert picture.size == (size, size) and picture.tobytes() != dark.tobytes()
    assert picture.getpixel(center) == gfx.BWM[gfx.SURFACE]
    assert picture.getpixel((size - 2, 2)) == gfx.BWM[gfx.SURFACE]
    assert picture.getpixel((1, app.square.bottom - 3)) == (0, 0, 0)
    assert gfx.BWM[gfx.GOLD] in {picture.getpixel((x, y)) for x in range(size) for y in range(app.square.top)}
    press(app, "ENTER")
    assert app.wardriving
    # Sample one frame so the whole palette comes from the same instant.
    picture = app.compose()
    colors = {picture.getpixel((x, y)) for x in range(size) for y in range(size)}
    assert gfx.BWM[gfx.GOLD] in colors and gfx.GOLD not in colors and gfx.BG not in colors
    app.drive.write_fault = "readonly"
    app.step(0)
    picture = app.compose()
    colors = {picture.getpixel((x, y)) for x in range(size) for y in range(app.square.top, app.square.bottom)}
    assert gfx.BWM[gfx.ALARM_FILL] in colors and gfx.BWM[gfx.RED] in colors


def test_the_boot_animation_is_the_same_picture_in_every_theme(tmp_path, monkeypatch):
    frames = [splash.frame(at).tobytes() for at in (0.2, 0.62, 1.0)]
    for name in OTHERS:
        gfx.set_theme(name)
        assert [splash.frame(at).tobytes() for at in (0.2, 0.62, 1.0)] == frames
    monkeypatch.setattr(Display, "profile", "st7789-240", raising=False)
    monkeypatch.setattr(Display, "width", 240, raising=False)
    monkeypatch.setattr(Display, "height", 240, raising=False)
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    shown = []
    for name in ("dark", "light"):
        app = make_app(tmp_path / name, splash=True, theme=name)
        assert isinstance(app.screen, screens.Splash)
        shown.append(app.compose().tobytes())
    assert shown[0] == shown[1]


def test_on_a_light_ground_the_pictures_are_the_ones_that_read_on_it():
    gfx.set_theme("light")
    c = gfx.Canvas()
    mark = c.art("biscuitshop-logo.png", (24, 24))
    white = gfx.image("biscuitshop-logo.png", (24, 24))
    assert mark.size == white.size and mark.getchannel("A").tobytes() == white.getchannel("A").tobytes()
    assert {color for _, color in mark.convert("RGB").getcolors(100000)} == {gfx.LIGHT[gfx.TEXT]}
    assert c.art("quartermaster-logo-dark.png", (22, 16)) is gfx.image("quartermaster-logo.png", (22, 16))
    assert c.art("bwm-logo.png", (28, 28)) is gfx.image("bwm-logo.png", (28, 28))
    for name in ("bwm", "wdgwars"):
        gfx.set_theme(name)
        assert gfx.Canvas().art("biscuitshop-logo.png", (24, 24)) is white
    plain = gfx.Canvas(plain=True)
    assert plain.art("biscuitshop-logo.png", (24, 24)) is white and plain.hue(gfx.GOLD) == gfx.GOLD
    assert plain.image.getpixel((0, 0)) == gfx.BG


def test_a_pillow_that_does_not_recolor_leaves_the_dark_theme_on(monkeypatch):
    monkeypatch.setattr(gfx, "_ThemeDraw", ImageDraw.ImageDraw)
    assert gfx.set_theme("light") == "dark"
    assert gfx.themed(gfx.GOLD) == gfx.GOLD and gfx.Canvas().plain
    assert gfx.set_theme("neon") == "dark" and gfx.set_theme(None) == "dark"
