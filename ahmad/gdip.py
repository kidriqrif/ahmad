"""Anti-aliased drawing for the window, with Windows' own GDI+ through ctypes. A `Picture` is drawn into and
then handed to Tk as PPM bytes. Colours are '#rrggbb' with a separate alpha; angles are degrees, clockwise
from 3 o'clock."""

from __future__ import annotations

import ctypes
from ctypes import byref, c_float, c_int, c_uint, c_void_p

_gdi = ctypes.WinDLL("gdiplus")
_P, _F, _C = c_void_p, c_float, c_uint
_OUT = ctypes.POINTER(_P)
_SIGNATURES = {
    "GdiplusStartup": (_OUT, _P, _P),
    "GdipCreateBitmapFromScan0": (c_int, c_int, c_int, c_int, _P, _OUT),
    "GdipGetImageGraphicsContext": (_P, _OUT),
    "GdipSetSmoothingMode": (_P, c_int),
    "GdipGraphicsClear": (_P, _C),
    "GdipCreatePen1": (_C, _F, c_int, _OUT),
    "GdipCreateSolidFill": (_C, _OUT),
    "GdipDrawArc": (_P, _P, _F, _F, _F, _F, _F, _F),
    "GdipDrawLine": (_P, _P, _F, _F, _F, _F),
    "GdipFillEllipse": (_P, _P, _F, _F, _F, _F),
    "GdipCreatePath": (c_int, _OUT),
    "GdipAddPathEllipse": (_P, _F, _F, _F, _F),
    "GdipCreatePathGradientFromPath": (_P, _OUT),
    "GdipSetPathGradientCenterColor": (_P, _C),
    "GdipSetPathGradientSurroundColorsWithCount": (_P, ctypes.POINTER(_C), ctypes.POINTER(c_int)),
    "GdipFillPath": (_P, _P, _P),
    "GdipDeletePen": (_P,),
    "GdipDeleteBrush": (_P,),
    "GdipDeletePath": (_P,),
    "GdipDeleteGraphics": (_P,),
    "GdipDisposeImage": (_P,),
}
for _name, _args in _SIGNATURES.items():
    getattr(_gdi, _name).argtypes = _args


class _Startup(ctypes.Structure):
    _fields_ = [("version", c_uint), ("debug", _P), ("no_thread", c_int), ("no_codecs", c_int)]


_token = _P()
_gdi.GdiplusStartup(byref(_token), byref(_Startup(1, None, 0, 0)), None)


def _call(name: str, *args) -> None:
    if status := getattr(_gdi, name)(*args):
        raise OSError(f"{name} failed with GDI+ status {status}")


def _make(name: str, *args) -> c_void_p:
    out = _P()
    _call(name, *args, byref(out))
    return out


def argb(colour: str, alpha: float = 1.0) -> int:
    return int(max(0, min(alpha, 1)) * 255) << 24 | int(colour[1:], 16)


class Picture:
    """A w by h canvas, cleared to `bg`, whose pixel (0, 0) is at (left, top) of the drawing coordinates."""

    def __init__(self, w: int, h: int, bg: str, left: float = 0, top: float = 0):
        self.w, self.h, self.left, self.top = w, h, left, top
        self.pixels = ctypes.create_string_buffer(w * h * 4)  # BGRA, ours, so GDI+ draws straight into it
        self.image = _make("GdipCreateBitmapFromScan0", w, h, w * 4, 0x26200A, self.pixels)
        self.g = _make("GdipGetImageGraphicsContext", self.image)
        _call("GdipSetSmoothingMode", self.g, 4)
        _call("GdipGraphicsClear", self.g, argb(bg))

    def arc(self, x, y, r, start, sweep, colour, alpha=1.0, width=1.0) -> None:
        pen = _make("GdipCreatePen1", argb(colour, alpha), width, 2)
        x, y = x - self.left, y - self.top
        _call("GdipDrawArc", self.g, pen, x - r, y - r, 2 * r, 2 * r, start, sweep)
        _call("GdipDeletePen", pen)

    def line(self, x1, y1, x2, y2, colour, alpha=1.0, width=1.0) -> None:
        pen = _make("GdipCreatePen1", argb(colour, alpha), width, 2)
        dx, dy = self.left, self.top
        _call("GdipDrawLine", self.g, pen, x1 - dx, y1 - dy, x2 - dx, y2 - dy)
        _call("GdipDeletePen", pen)

    def dot(self, x, y, r, colour, alpha=1.0) -> None:
        brush = _make("GdipCreateSolidFill", argb(colour, alpha))
        _call("GdipFillEllipse", self.g, brush, x - r - self.left, y - r - self.top, 2 * r, 2 * r)
        _call("GdipDeleteBrush", brush)

    def glow(self, x, y, r, colour, alpha) -> None:
        """Light that is strongest at the centre and gone at radius r."""
        path = _make("GdipCreatePath", 0)
        _call("GdipAddPathEllipse", path, x - r - self.left, y - r - self.top, 2 * r, 2 * r)
        brush = _make("GdipCreatePathGradientFromPath", path)
        _call("GdipSetPathGradientCenterColor", brush, argb(colour, alpha))
        _call(
            "GdipSetPathGradientSurroundColorsWithCount", brush, byref(_C(argb(colour, 0))), byref(c_int(1))
        )
        _call("GdipFillPath", self.g, brush, path)
        _call("GdipDeleteBrush", brush)
        _call("GdipDeletePath", path)

    def ppm(self) -> bytes:
        """The pixels as PPM bytes for `tk.PhotoImage`, and the GDI+ objects freed."""
        _call("GdipDeleteGraphics", self.g)
        _call("GdipDisposeImage", self.image)
        raw = self.pixels.raw
        rgb = bytearray(self.w * self.h * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
        return b"P6 %d %d 255\n" % (self.w, self.h) + bytes(rgb)
