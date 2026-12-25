"""A stand-in for the logger's serial port, and an encoder for its memory format."""

import binascii
from datetime import datetime, timedelta

import numpy as np

from mainslogger.wire import PAGE_DATA


def clock(when: datetime) -> int:
    """The logger's packed calendar clock."""
    seconds = when.second | when.minute << 6 | when.hour << 12 | when.day << 17 | (when.month & 7) << 22
    return seconds << 7


def mark(kind: int, when: datetime) -> bytes:
    return bytes((kind, 2)) + clock(when).to_bytes(4, "big")


def triple(kind: int, group: int, low: int, high: int, average: int) -> bytes:
    a, b, c = high & 0xFFF, average & 0xFFF, low & 0xFFF
    return bytes((kind, group << 4 | a >> 8, a & 255, b >> 4, (b & 15) << 4 | c >> 8, c & 255))


def reading(volts: float, hz_code: int = 0) -> bytes:
    v = round(volts * 8)
    return (
        triple(0x12, 0, v - 4, v + 5, v) + triple(0x12, 1, 2, 6, 4) + triple(0x17, 0, hz_code - 9, hz_code + 9, hz_code)
    )


def block(pst: float, codes: list[int]) -> bytes:
    """codes: harmonics 2 to 9."""
    out = b"\x0b" + round(pst * 256).to_bytes(2, "big") + b"\0\0\0"
    out += bytes((1, 0, *codes[1::2]))  # odd positions first
    return out + bytes((1, 1, *codes[0::2]))


def dip(volts: float, quarter_cycles: int, quarters: int = 0) -> bytes:
    code = round(volts * 8)
    low = quarters & 255 | (code >> 8) << 8 | (quarters >> 8 & 15) << 12
    return b"\x04" + low.to_bytes(2, "little") + bytes((code & 255,)) + quarter_cycles.to_bytes(2, "big")


def swell(volts: float, quarter_cycles: int) -> bytes:
    return b"\x10\0" + round(volts * 8).to_bytes(2, "big") + quarter_cycles.to_bytes(2, "big")


def capture(codes: np.ndarray, when: datetime) -> bytes:
    codes = [*codes.tolist(), int(codes[0])]
    out = b"\x15\x02" + clock(when).to_bytes(4, "big")
    for a, b, c in zip(codes[0::3], codes[1::3], codes[2::3], strict=True):
        a, b, c = a & 0xFFF, b & 0x3FFF, c & 0xFFF
        high = b >> 2
        out += bytes((0xD4 if a & 0x800 else 0x14, a >> 4, (a & 15) << 4 | high >> 8, high & 255,
                      (b & 3) << 6 | c >> 8, c & 255))  # fmt: skip
    return out


def recording(start: datetime, count: int, interval: int, extras: dict[int, bytes] | None = None,
              pauses: dict[int, tuple[int, bool]] | None = None) -> bytes:  # fmt: skip
    """Memory holding `count` readings. pauses: row -> (seconds lost before it, whether it was timed)."""
    extras, pauses = extras or {}, pauses or {}
    out = b""
    now = start
    for i in range(count):
        if i in pauses:
            lost, timed = pauses[i]
            if timed:
                out += mark(0x09, now)
            now += timedelta(seconds=lost)
            out += mark(0x0A, now)
        if i % 14 == 0 or i in pauses:
            out += mark(0x06, now)
        now += timedelta(seconds=interval)
        out += extras.get(i, b"") + reading(240 + i % 40 / 8, i % 50 - 25)
    return out


class FakeLogger:
    """Behaves like serial.Serial connected to a VR1710."""

    def __init__(self, memory: bytes, interval: int = 10, corrupt: set[int] | None = None):
        self.memory = memory
        self.interval = interval
        self.settings = {"i": 207, "j": 253, "r": 290}
        self.corrupt = corrupt or set()
        self.recording = True
        self.log: list[str] = []
        self.timeout = 1.0
        self.closed = False
        self._out = bytearray()
        self._in = b""
        self._page: int | None = None
        self._armed = False

    # the parts of serial.Serial that are used
    @property
    def in_waiting(self):
        return len(self._out)

    def read(self, n=1):
        data, self._out = bytes(self._out[:n]), self._out[n:]
        return data

    def flush(self):
        pass

    def close(self):
        self.closed = True

    def reset_input_buffer(self):
        self._out.clear()

    def write(self, data):
        for b in data:
            self._byte(b)
        return len(data)

    def _pages(self):
        size = PAGE_DATA
        return [self.memory[i : i + size].ljust(size, b"\0") for i in range(0, len(self.memory), size)]

    def _send_page(self):
        k = (self._page + 1) & 255
        data = self._pages()[self._page]
        page = bytes((2, k, k ^ 255)) + data + binascii.crc_hqx(data, 0).to_bytes(2, "big")
        if self._page in self.corrupt:
            self.corrupt.discard(self._page)
            page = page[:500] + bytes((page[500] ^ 1,)) + page[501:]
        self._out += page

    def _byte(self, b):
        self.recording = False
        if self._page is not None:
            if b == 0x18:
                self.log.append("CANCEL")
                self._page = None
                self.recording = True
            elif b != 0x06:  # the firmware sends the page again after any other byte
                self.log.append("NAK")
                self._send_page()
            else:
                self._page += 1
                if self._page < len(self._pages()):
                    self._send_page()
                else:
                    self._out.append(4)
                    self._page = None
            return
        c = chr(b)
        if self._armed and c == "C":
            self._armed = False
            self.log.append("C")
            if self.memory:
                self._page = 0
                self._send_page()
            return
        if c in "? .\x06":
            self._in = c if c == "?" else ""
            return
        self._in += c
        command = self._in[1:]
        if command in ("X", "i", "j", "r", "P", "p", "Q", "q", "K", "k"):
            return
        self._in = ""
        self.log.append(command)
        reply = {
            "X0": b"\r\nFLUKE 1710 V1.15 25/06/2009\r\n",
            "I": b"\xb0" + bytes((0x30 + self.interval // 600, 0xB0 | self.interval // 60 % 10)),
            "J": b"%03d" % (self.interval % 60),
            "v": b"p%06d" % len(self.memory),
        }.get(command, b"")
        if command == "V":
            self._armed = True
            reply = len(self.memory).to_bytes(4, "little")
        elif command[0] in "ijr":
            reply = b"?" + command.encode() + b"%03d" % self.settings[command[0]]
        elif command in ("P1", "p1", "Q1", "q1", "K1", "k1"):
            key = {"p": "i", "q": "j", "k": "r"}[command[0].lower()]
            self.settings[key] += 1 if command[0].isupper() else -1
        elif command == "B":
            self.memory = b""
        elif command == "E":
            self.recording = True
        self._out += reply
