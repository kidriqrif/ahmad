"""Windows waveform audio (winmm) through ctypes: just enough to record one mono 16-bit stream and to play
another. Everything runs on the caller's thread and is polled, so there are no callbacks from the driver."""

from __future__ import annotations

import ctypes
from collections import deque
from ctypes import wintypes as wt

WAVE_MAPPER = 0xFFFFFFFF  # the default device
WHDR_DONE = 0x1
_PCM = 1
_CALLBACK_NULL = 0


class WaveFormat(ctypes.Structure):
    _pack_ = 1  # the multimedia headers pack to one byte
    _fields_ = [
        ("wFormatTag", wt.WORD),
        ("nChannels", wt.WORD),
        ("nSamplesPerSec", wt.DWORD),
        ("nAvgBytesPerSec", wt.DWORD),
        ("nBlockAlign", wt.WORD),
        ("wBitsPerSample", wt.WORD),
        ("cbSize", wt.WORD),
    ]


class WaveHeader(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wt.DWORD),
        ("dwBytesRecorded", wt.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wt.DWORD),
        ("dwLoops", wt.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


def mono16(rate: int) -> WaveFormat:
    return WaveFormat(_PCM, 1, rate, rate * 2, 2, 16, 0)


def load():
    """winmm.dll with its signatures declared."""
    dll = ctypes.WinDLL("winmm")
    handle, header, size = ctypes.c_void_p, ctypes.POINTER(WaveHeader), wt.UINT
    for prefix in ("waveIn", "waveOut"):
        opener = getattr(dll, f"{prefix}Open")
        opener.argtypes = [
            ctypes.POINTER(handle), wt.UINT, ctypes.POINTER(WaveFormat), ctypes.c_size_t, ctypes.c_size_t,
            wt.DWORD,
        ]  # fmt: skip
        opener.restype = wt.UINT
        for name in ("PrepareHeader", "UnprepareHeader"):
            getattr(dll, prefix + name).argtypes = [handle, header, size]
        for name in ("Reset", "Close"):
            getattr(dll, prefix + name).argtypes = [handle]
    dll.waveInAddBuffer.argtypes = [handle, header, size]
    dll.waveInStart.argtypes = [handle]
    dll.waveOutWrite.argtypes = [handle, header, size]
    return dll


def _call(dll, name: str, *args) -> None:
    if code := getattr(dll, name)(*args):
        raise OSError(f"{name} failed (multimedia error {code}): check the default audio device")


class _Buffer:
    def __init__(self, data: bytes | int):
        self.data = ctypes.create_string_buffer(data, data if isinstance(data, int) else len(data))
        self.header = WaveHeader(ctypes.addressof(self.data), ctypes.sizeof(self.data))
        self.header.audio = self.data  # lpData is a bare address, and args() hands out only the header

    @property
    def done(self) -> bool:
        return bool(self.header.dwFlags & WHDR_DONE)

    def args(self) -> tuple:
        return ctypes.byref(self.header), ctypes.sizeof(self.header)


class Recorder:
    """The default recording device, from construction until close()."""

    def __init__(self, rate: int, samples: int, buffers: int, dll=None):
        self.dll = dll or load()
        self.handle = ctypes.c_void_p()
        _call(
            self.dll, "waveInOpen", ctypes.byref(self.handle), WAVE_MAPPER, ctypes.byref(mono16(rate)), 0, 0,
            _CALLBACK_NULL,
        )  # fmt: skip
        self.ring: deque[_Buffer] = deque()
        try:
            for _ in range(buffers):
                b = _Buffer(samples * 2)
                _call(self.dll, "waveInPrepareHeader", self.handle, *b.args())
                self.ring.append(b)
                _call(self.dll, "waveInAddBuffer", self.handle, *b.args())
            _call(self.dll, "waveInStart", self.handle)
        except OSError:
            self.close()
            raise

    def read(self) -> bytes | None:
        """The next full buffer, oldest first, or None if the device is still filling it."""
        b = self.ring[0]
        if not b.done:
            return None
        data = ctypes.string_at(b.data, b.header.dwBytesRecorded)
        self.ring.rotate(-1)
        _call(self.dll, "waveInAddBuffer", self.handle, *b.args())  # back to the end of the device's queue
        return data

    def close(self) -> None:
        if self.handle is None:
            return
        self.dll.waveInReset(self.handle)  # hands every buffer back
        while self.ring:
            self.dll.waveInUnprepareHeader(self.handle, *self.ring.pop().args())
        self.dll.waveInClose(self.handle)
        self.handle = None


class Player:
    """The default playback device. Writes queue up and play back to back."""

    def __init__(self, rate: int, dll=None):
        self.dll = dll or load()
        self.handle = ctypes.c_void_p()
        _call(
            self.dll, "waveOutOpen", ctypes.byref(self.handle), WAVE_MAPPER, ctypes.byref(mono16(rate)), 0, 0,
            _CALLBACK_NULL,
        )  # fmt: skip
        self.queue: deque[_Buffer] = deque()  # the device reads these: keep them alive until it is done

    def write(self, pcm: bytes) -> None:
        self._reap()
        b = _Buffer(pcm)
        _call(self.dll, "waveOutPrepareHeader", self.handle, *b.args())
        self.queue.append(b)
        _call(self.dll, "waveOutWrite", self.handle, *b.args())

    def _reap(self) -> None:
        while self.queue and self.queue[0].done:
            self.dll.waveOutUnprepareHeader(self.handle, *self.queue.popleft().args())

    def pending(self) -> int:
        """Writes not yet heard in full."""
        self._reap()
        return len(self.queue)

    def close(self) -> None:
        """Stops at once, whatever is still queued."""
        if self.handle is None:
            return
        self.dll.waveOutReset(self.handle)
        while self.queue:
            self.dll.waveOutUnprepareHeader(self.handle, *self.queue.popleft().args())
        self.dll.waveOutClose(self.handle)
        self.handle = None
