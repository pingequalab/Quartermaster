"""Framebuffer ABI and cleanup regressions without opening a real display."""

import ctypes
import os
import struct
from types import SimpleNamespace

from PIL import Image
import pytest

from quartermaster.ui import display


class Mapping:
    def __init__(self, size):
        self.data = bytearray(b"\xcc" * size)
        self.position, self.closes, self.fail = 0, 0, False

    def seek(self, position):
        assert 0 <= position <= len(self.data)
        self.position = position

    def write(self, data):
        if self.fail:
            raise OSError("display write failed")
        end = self.position + len(data)
        assert end <= len(self.data), "write outside framebuffer mapping"
        self.data[self.position:end] = data
        self.position = end

    def close(self):
        self.closes += 1


def fake_device(monkeypatch, word_bytes, *, stride=8, size=24, var_changes=None, fix_changes=None,
                fail_ioctl=None, fail_map=False):
    # Independent literal offsets from linux/fb.h, not the production unpack format.
    length, size_at, type_at, visual_at, stride_at = {4: (68, 20, 24, 32, 44), 8: (80, 24, 28, 36, 48)}[word_bytes]
    fixed = bytearray(b"\x7f" * length)
    for offset, value in ((size_at, size), (type_at, 0), (visual_at, 2), (stride_at, stride)):
        struct.pack_into("=I", fixed, offset, value)
    for offset, value in (fix_changes or {}).items():
        struct.pack_into("=I", fixed, offset, value)
    var = [4, 3, 4, 3, 0, 0, 16, 0, 11, 5, 0, 5, 6, 0, 0, 5, 0, 0, 0, 0] + [0] * 20
    for index, value in (var_changes or {}).items():
        var[index] = value
    variable = struct.pack("=40I", *var)
    opened, closed, ioctls, mappings = [], [], [], []

    def open_device(path, flags):
        opened.append((path, flags))
        return 91

    def ioctl(fd, request, buf):
        assert fd == 91 and isinstance(buf, bytearray)
        expected = fixed if request == display.FBIOGET_FSCREENINFO else variable
        ioctls.append((request, len(buf)))
        assert len(buf) == len(expected), "ioctl buffer must fit the entire kernel record"
        if fail_ioctl == request:
            raise SystemError("buffer overflow")
        buf[:] = expected
        return 0

    def mmap(fd, mapped_size, flags, protection):
        assert (fd, mapped_size, flags, protection) == (91, size, 1, 6)
        if fail_map:
            raise OSError("cannot map framebuffer")
        item = Mapping(mapped_size)
        mappings.append(item)
        return item

    monkeypatch.setattr(display, "os", SimpleNamespace(open=open_device, close=closed.append,
                                                      environ={"APPLAUNCH_LINUX_FBDEV_DEVICE": "/dev/fb_lcd"}, O_RDWR=2))
    monkeypatch.setattr(display, "fcntl", SimpleNamespace(ioctl=ioctl))
    monkeypatch.setattr(display, "mmap", SimpleNamespace(mmap=mmap, MAP_SHARED=1, PROT_READ=2, PROT_WRITE=4))
    monkeypatch.setattr(display, "_fixed_layout", lambda: display._FIXED_LAYOUTS[word_bytes])
    return SimpleNamespace(opened=opened, closed=closed, ioctls=ioctls, mappings=mappings)


@pytest.mark.parametrize("word_bytes", [4, 8])
def test_complete_kernel_records_have_correct_field_offsets_and_draw_rgb565(monkeypatch, word_bytes):
    fake = fake_device(monkeypatch, word_bytes)
    screen = display.FramebufferDisplay()
    assert fake.opened == [("/dev/fb_lcd", 2)]
    assert fake.ioctls == [(display.FBIOGET_VSCREENINFO, 160),
                           (display.FBIOGET_FSCREENINFO, 68 if word_bytes == 4 else 80)]
    assert (screen.width, screen.height, screen.stride, screen.size) == (4, 3, 8, 24)
    screen.show(Image.new("RGB", (4, 3), "red"))
    assert fake.mappings[0].data == b"\x00\xf8" * 12
    screen.close()
    screen.close()
    assert fake.closed == [91] and fake.mappings[0].closes == 1
    assert fake.mappings[0].data == bytes(24)
    with pytest.raises(OSError, match="closed"):
        screen.show(Image.new("RGB", (4, 3)))


def test_native_layout_matches_c_structure_alignment():
    class Fixed(ctypes.Structure):
        _fields_ = [("id", ctypes.c_char * 16), ("smem_start", ctypes.c_ulong),
                    ("smem_len", ctypes.c_uint32), ("type", ctypes.c_uint32),
                    ("type_aux", ctypes.c_uint32), ("visual", ctypes.c_uint32),
                    ("xpanstep", ctypes.c_uint16), ("ypanstep", ctypes.c_uint16),
                    ("ywrapstep", ctypes.c_uint16), ("line_length", ctypes.c_uint32),
                    ("mmio_start", ctypes.c_ulong), ("mmio_len", ctypes.c_uint32),
                    ("accel", ctypes.c_uint32), ("capabilities", ctypes.c_uint16),
                    ("reserved", ctypes.c_uint16 * 2)]

    value = Fixed(smem_len=123456, type=0, visual=2, line_length=640)
    layout = display._fixed_layout()
    assert layout.size == ctypes.sizeof(value)
    fields = layout.unpack_from(bytes(value))
    assert (fields[2], fields[3], fields[5], fields[9]) == (123456, 0, 2, 640)


@pytest.mark.parametrize("word_bytes", [4, 8])
def test_stride_is_the_complete_unsigned_32_bit_field(monkeypatch, word_bytes):
    fake = fake_device(monkeypatch, word_bytes, stride=0x12345, size=8, var_changes={1: 1, 3: 1})
    screen = display.FramebufferDisplay()
    assert screen.stride == 0x12345  # The old partial layout read only the low 16 bits.
    assert screen.size == 8  # A one-row viewport needs no large allocation to check stride decoding.
    screen.close()
    assert fake.closed == [91] and fake.mappings[0].closes == 1


@pytest.mark.parametrize("word_bytes", [4, 8])
@pytest.mark.parametrize("offsets", [False, True])
def test_padding_and_visible_offsets_are_respected_and_only_visible_pixels_cleared(monkeypatch, word_bytes, offsets):
    var = {2: 6, 3: 5, 4: 1, 5: 1} if offsets else {}
    fake = fake_device(monkeypatch, word_bytes, stride=12, size=60, var_changes=var)
    screen = display.FramebufferDisplay("/dev/custom-lcd")
    assert fake.opened[0][0] == "/dev/custom-lcd"
    screen.show(Image.new("RGB", (2, 2), "blue"))
    expected = bytearray(b"\xcc" * 60)
    start = 14 if offsets else 0
    for row in range(3):
        expected[start + row * 12:start + row * 12 + 8] = b"\x1f\x00" * 4
    assert fake.mappings[0].data == expected
    screen.close()
    for row in range(3):
        expected[start + row * 12:start + row * 12 + 8] = bytes(8)
    assert fake.mappings[0].data == expected


@pytest.mark.parametrize("word_bytes", [4, 8])
@pytest.mark.parametrize("changes,reason", [
    ({0: 0}, "bounds"), ({1: 0}, "bounds"), ({2: 3}, "bounds"), ({3: 2}, "bounds"),
    ({4: 1}, "bounds"), ({5: 1}, "bounds"), ({6: 32}, "16-bit"),
    ({7: 1}, "RGB565"), ({8: 0, 14: 11}, "RGB565"), ({9: 4}, "RGB565"),
    ({10: 1}, "RGB565"), ({18: 1}, "RGB565"), ({20: 1}, "RGB565"),
])
def test_unsupported_or_invalid_variable_geometry_fails_before_mapping(monkeypatch, word_bytes, changes, reason):
    fake = fake_device(monkeypatch, word_bytes, var_changes=changes)
    with pytest.raises(OSError, match=reason):
        display.FramebufferDisplay()
    assert fake.closed == [91] and not fake.mappings


@pytest.mark.parametrize("word_bytes", [4, 8])
@pytest.mark.parametrize("field,value", [("size", 0), ("size", 23), ("stride", 0), ("stride", 7),
                                         ("type", 1), ("visual", 3)])
def test_invalid_fixed_format_or_memory_fails_before_mapping(monkeypatch, word_bytes, field, value):
    offsets = {4: {"type": 24, "visual": 32}, 8: {"type": 28, "visual": 36}}
    kwargs = {field: value} if field in ("size", "stride") else {"fix_changes": {offsets[word_bytes][field]: value}}
    fake = fake_device(monkeypatch, word_bytes, **kwargs)
    with pytest.raises(OSError):
        display.FramebufferDisplay()
    assert fake.closed == [91] and not fake.mappings


@pytest.mark.parametrize("ioctl_request", [display.FBIOGET_VSCREENINFO, display.FBIOGET_FSCREENINFO])
def test_ioctl_failure_is_actionable_and_closes_the_descriptor(monkeypatch, ioctl_request):
    fake = fake_device(monkeypatch, 8, fail_ioctl=ioctl_request)
    with pytest.raises(OSError, match="Framebuffer ioctl 0x%04x failed: buffer overflow" % ioctl_request):
        display.FramebufferDisplay()
    assert fake.closed == [91] and not fake.mappings


def test_mmap_failure_closes_the_descriptor(monkeypatch):
    fake = fake_device(monkeypatch, 8, fail_map=True)
    with pytest.raises(OSError, match="cannot map"):
        display.FramebufferDisplay()
    assert fake.closed == [91]


def test_clear_failure_still_closes_mapping_and_descriptor_once(monkeypatch):
    fake = fake_device(monkeypatch, 8)
    screen = display.FramebufferDisplay()
    fake.mappings[0].fail = True
    with pytest.raises(OSError, match="display write failed"):
        screen.close()
    screen.close()
    assert fake.mappings[0].closes == 1 and fake.closed == [91]


def test_entry_reports_ioctl_error_and_returns_failure_without_starting_controls(monkeypatch, capsys):
    from quartermaster import __main__ as entry
    from quartermaster.system import config
    from quartermaster.ui import keys

    fake = fake_device(monkeypatch, 8, fail_ioctl=display.FBIOGET_FSCREENINFO)
    monkeypatch.setattr(config, "load", lambda: dict(config.DEFAULTS))
    monkeypatch.setattr(keys, "EvdevInput", lambda: pytest.fail("Controls must not open after framebuffer failure"))
    previous_umask = os.umask(0o077)
    try:
        assert entry.main(["--no-splash"], scout_profile=object()) == 2
    finally:
        os.umask(previous_umask)
    assert "Cannot open cardputer display or controls: Framebuffer ioctl 0x4602 failed: buffer overflow" in capsys.readouterr().err
    assert fake.closed == [91]
