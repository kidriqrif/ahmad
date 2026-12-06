"""The buffer handling in ahmad.voice.winmm, against a fake driver. No audio device is opened: the one call
to the real winmm.dll only asks whether a format is supported."""

import ctypes
import gc
import weakref

import pytest

from ahmad.voice import winmm


class FakeDriver:
    """Records calls and lets the test fill or finish the buffers the code queued."""

    def __init__(self, fail: str = ""):
        self.fail, self.calls, self.queued = fail, [], []

    def __getattr__(self, name):
        def call(*args):
            self.calls.append(name)
            if name in ("waveInAddBuffer", "waveOutWrite"):
                header = args[1]._obj
                header.dwFlags &= ~winmm.WHDR_DONE
                self.queued.append(header)
            return 7 if name == self.fail else 0

        return call

    def finish(self, data: bytes = b""):
        """The device is done with the oldest buffer."""
        header = self.queued.pop(0)
        if data:
            ctypes.memmove(header.lpData, data, len(data))
        header.dwBytesRecorded = len(data)
        header.dwFlags |= winmm.WHDR_DONE


def test_recorder_returns_buffers_in_order_and_requeues_them():
    driver = FakeDriver()
    mic = winmm.Recorder(16000, 4, 2, dll=driver)
    assert mic.read() is None
    for n in range(5):  # more than the ring holds
        driver.finish(bytes([n]) * 8)
        assert mic.read() == bytes([n]) * 8
        assert mic.read() is None
    mic.close()
    mic.close()  # twice is fine
    assert driver.calls.count("waveInUnprepareHeader") == 2 and driver.calls.count("waveInClose") == 1


def test_recorder_that_cannot_start_closes_what_it_opened():
    driver = FakeDriver(fail="waveInStart")
    with pytest.raises(OSError, match="waveInStart"):
        winmm.Recorder(16000, 4, 2, dll=driver)
    assert driver.calls.count("waveInClose") == 1


def test_player_keeps_buffers_until_the_device_is_done():
    driver = FakeDriver()
    speaker = winmm.Player(24000, dll=driver)
    speaker.write(b"\x01\x00" * 4)
    speaker.write(b"\x02\x00" * 4)
    assert speaker.pending() == 2
    assert ctypes.string_at(driver.queued[0].lpData, 8) == b"\x01\x00" * 4
    driver.finish()
    assert speaker.pending() == 1
    speaker.close()  # barge-in: stop at once
    assert driver.calls.index("waveOutReset") < driver.calls.index("waveOutClose")
    assert driver.calls.count("waveOutUnprepareHeader") == 2


def test_the_real_driver_accepts_our_formats():
    dll = winmm.load()
    if not (dll.waveOutGetNumDevs() and dll.waveInGetNumDevs()):
        pytest.skip("this machine has no audio devices")
    query = 0x1  # WAVE_FORMAT_QUERY: check only, open nothing
    for opener, rate in ((dll.waveInOpen, 16000), (dll.waveOutOpen, 24000)):
        assert opener(None, winmm.WAVE_MAPPER, ctypes.byref(winmm.mono16(rate)), 0, 0, query) == 0


def test_a_header_keeps_its_audio_alive():
    buffer = winmm._Buffer(b"abcd")
    audio = weakref.ref(buffer.data)
    args = buffer.args()  # all the driver is handed: the _Buffer itself may be gone by the time it runs
    del buffer
    gc.collect()
    assert audio() is not None and args
