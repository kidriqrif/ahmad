"""Drawing for the window, with Windows' own GDI+ through ctypes: photos, and panes of smoked glass over them.
A `Picture` is drawn into and then handed to Tk as PPM bytes. Colours are '#rrggbb' with a separate alpha."""

from __future__ import annotations

import ctypes
import weakref
from ctypes import byref, c_float, c_int, c_uint, c_void_p, c_wchar_p

_gdi = ctypes.WinDLL("gdiplus")
_P, _F, _C = c_void_p, c_float, c_uint
_OUT = ctypes.POINTER(_P)
_SIGNATURES = {
    "GdiplusStartup": (_OUT, _P, _P),
    "GdipCreateBitmapFromScan0": (c_int, c_int, c_int, c_int, _P, _OUT),
    "GdipLoadImageFromFile": (c_wchar_p, _OUT),
    "GdipGetImageWidth": (_P, ctypes.POINTER(_C)),
    "GdipGetImageHeight": (_P, ctypes.POINTER(_C)),
    "GdipGetImageGraphicsContext": (_P, _OUT),
    "GdipSetSmoothingMode": (_P, c_int),
    "GdipSetInterpolationMode": (_P, c_int),
    "GdipGraphicsClear": (_P, _C),
    "GdipDrawImageRect": (_P, _P, _F, _F, _F, _F),
    "GdipCreatePen1": (_C, _F, c_int, _OUT),
    "GdipCreateSolidFill": (_C, _OUT),
    "GdipCreatePath": (c_int, _OUT),
    "GdipAddPathArc": (_P, _F, _F, _F, _F, _F, _F),
    "GdipClosePathFigure": (_P,),
    "GdipSetClipPath": (_P, _P, c_int),
    "GdipResetClip": (_P,),
    "GdipFillPath": (_P, _P, _P),
    "GdipDrawPath": (_P, _P, _P),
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


class Photo:
    """An image file."""

    def __init__(self, path: str):
        self.image = _make("GdipLoadImageFromFile", path)
        weakref.finalize(self, _gdi.GdipDisposeImage, self.image)
        w, h = _C(), _C()
        _call("GdipGetImageWidth", self.image, byref(w))
        _call("GdipGetImageHeight", self.image, byref(h))
        self.w, self.h = w.value, h.value


def _release(g: c_void_p, image: c_void_p, _pixels) -> None:  # the pixels must outlive the image
    _gdi.GdipDeleteGraphics(g)
    _gdi.GdipDisposeImage(image)


class Picture:
    """A w by h canvas, cleared to `bg`, whose pixel (0, 0) is at (left, top) of the drawing coordinates."""

    def __init__(self, w: int, h: int, bg: str, left: float = 0, top: float = 0):
        self.w, self.h, self.left, self.top = w, h, left, top
        self.pixels = ctypes.create_string_buffer(w * h * 4)  # BGRA, ours, so GDI+ draws straight into it
        self.image = _make("GdipCreateBitmapFromScan0", w, h, w * 4, 0x26200A, self.pixels)
        self.g = _make("GdipGetImageGraphicsContext", self.image)
        weakref.finalize(self, _release, self.g, self.image, self.pixels)
        _call("GdipSetSmoothingMode", self.g, 4)
        _call("GdipSetInterpolationMode", self.g, 7)  # high quality, both smaller and larger
        _call("GdipGraphicsClear", self.g, argb(bg))

    def photo(self, source: Photo | Picture, x: float, y: float, w: float, h: float) -> None:
        """All of `source`, stretched over the given rectangle."""
        _call("GdipDrawImageRect", self.g, source.image, x - self.left, y - self.top, w, h)

    def glass(self, under: Picture, box: tuple, r: float, colour: str, alpha: float, edge: float) -> None:
        """A pane with round corners: `under` (the softened page) shows through a dark tint, inside a fine
        light edge."""
        x1, y1 = box[0] - self.left + 0.5, box[1] - self.top + 0.5
        x2, y2 = box[2] - self.left - 1.5, box[3] - self.top - 1.5
        d = min(2 * r, x2 - x1, y2 - y1)
        path = _make("GdipCreatePath", 0)
        for x, y, start in ((x1, y1, 180), (x2 - d, y1, 270), (x2 - d, y2 - d, 0), (x1, y2 - d, 90)):
            _call("GdipAddPathArc", path, x, y, d, d, start, 90)
        _call("GdipClosePathFigure", path)
        _call("GdipSetClipPath", self.g, path, 0)
        self.photo(under, 0, 0, under.w, under.h)
        _call("GdipResetClip", self.g)
        brush = _make("GdipCreateSolidFill", argb(colour, alpha))
        _call("GdipFillPath", self.g, brush, path)
        _call("GdipDeleteBrush", brush)
        pen = _make("GdipCreatePen1", argb("#ffffff", edge), 1, 2)
        _call("GdipDrawPath", self.g, pen, path)
        _call("GdipDeletePen", pen)
        _call("GdipDeletePath", path)

    def ppm(self) -> bytes:
        """The pixels as PPM bytes for `tk.PhotoImage`."""
        raw = self.pixels.raw
        rgb = bytearray(self.w * self.h * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
        return b"P6 %d %d 255\n" % (self.w, self.h) + bytes(rgb)
