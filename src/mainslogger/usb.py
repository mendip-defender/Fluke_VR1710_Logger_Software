"""Talks to a VR1710 over its USB serial port.

The logger can either record or talk. Anything sent to it, even a request for a setting, stops the
recording until it is told to resume. So every public function here ends by resuming, also after an error,
and nothing in this software polls the logger.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass

import serial
from serial.tools import list_ports

from . import wire
from .fpq import threshold_to_volts, volts_to_threshold

USB_ID = (0x0F7E, 0x9003)
BAUD = 500_000
MEMORY_UNITS = 1 << 21
_ACK, _NAK, _CANCEL, _END = b"\x06", b"\x15", b"\x18", 0x04
EMULATOR = "socket://"

Progress = Callable[[float, str], None]


class LoggerError(Exception):
    """A problem the person can act on; the message says what to do."""


@dataclass
class Status:
    banner: str
    firmware: str
    interval_s: int
    dip_v: int
    swell_v: int
    transient_v: float | None
    memory_used: float
    circular: bool


@dataclass
class Download:
    data: bytes
    stopped_at: float
    status: Status


def is_emulator(port: str) -> bool:
    """Whether this is the address of an emulated logger, such as socket://127.0.0.1:1710, and not a serial port."""
    return port.lower().startswith(EMULATOR)


def find_ports() -> list[str]:
    """Serial ports that belong to a VR1710. Only looks at the USB list, so it does not disturb recording."""
    found = []
    for port in list_ports.comports():
        if (port.vid, port.pid) == USB_ID or "VR1710" in f"{port.description} {port.product}":
            found.append(port.device)
    return sorted(found)


class Link:
    """The command exchange. Timings are those Power Log and the logger were observed to need."""

    byte_gap = 0.15
    exchange_gap = 1.45
    settle = 3.0

    def __init__(self, port):
        self.port = port
        self._last = 0.0

    def send(self, data: bytes) -> None:
        for byte in data:  # the logger loses bytes that arrive less than 0.1 s apart
            self.port.write(bytes([byte]))
            self.port.flush()
            time.sleep(self.byte_gap)

    def receive(self, first: float, quiet: float = 0.1) -> bytes:
        out = bytearray()
        self.port.timeout = first
        while chunk := self.port.read(max(1, self.port.in_waiting)):
            out += chunk
            self.port.timeout = quiet
        return bytes(out)

    def wake(self) -> None:
        self.send(b" . . ")
        time.sleep(self.settle)
        self.port.reset_input_buffer()

    def _pause(self) -> None:
        time.sleep(max(0.0, self._last + self.exchange_gap - time.monotonic()))

    def command(self, text: str) -> bytes:
        """Send once and return whatever comes back. Never repeated: some commands step a setting."""
        self._pause()
        self.send(b"?" + text.encode())
        reply = self.receive(1.0)
        self._last = time.monotonic()
        return reply

    def ask(self, text: str, pattern: bytes) -> re.Match:
        """Read a value, repeating the question if the logger misses it."""
        for _ in range(3):
            reply = self.command(text)
            if found := re.search(pattern, reply, re.S):
                return found
        raise LoggerError(
            "The logger did not answer. Unplug its USB cable, wait ten seconds, plug it back in and try again."
        )

    def resume(self) -> None:
        self.command("E")


@contextmanager
def connect(port: str = "") -> Iterator[Link]:
    """Open the logger, and always set it recording again afterwards."""
    handle = _open(port)
    link = Link(handle)
    try:
        link.wake()
        try:
            yield link
        finally:
            link.resume()
    except (serial.SerialException, OSError) as error:
        raise LoggerError(f"The connection to the logger was lost: {error}") from error
    finally:
        handle.close()


def _open(port: str) -> serial.Serial:
    if not port:
        ports = find_ports()
        if not ports:
            raise LoggerError("No VR1710 was found. Check the USB cable, and that its driver is installed.")
        if len(ports) > 1:
            raise LoggerError(f"More than one logger is connected ({', '.join(ports)}). Choose a port in the settings.")
        port = ports[0]
    if is_emulator(port):
        try:
            return serial.serial_for_url(port, BAUD, timeout=1, write_timeout=5)
        except (serial.SerialException, OSError, ValueError) as error:
            raise LoggerError(f"Could not reach the emulator at {port}: {error}. Check that it is running.") from error
    try:
        return serial.Serial(port, BAUD, timeout=1, write_timeout=5, exclusive=True)
    except (serial.SerialException, OSError) as error:
        raise LoggerError(
            f"Could not open {port}: {error}. Close Power Log Classic if it is running. On Linux, check that you "
            "have permission to use the port."
        ) from error


def read_status(link: Link) -> Status:
    banner = link.ask("X0", rb"(FLUKE[ -~]*)").group(1).decode()
    minutes = link.ask("I", rb"\xb0([0-9])(.)")
    seconds = int(link.ask("J", rb"(\d{3})\s*$").group(1))
    interval = 60 * (10 * int(minutes.group(1)) + (minutes.group(2)[0] & 15)) + seconds
    if not 1 <= interval <= 1200:
        raise LoggerError(f"The logger reported an impossible recording interval ({interval} s). Try again.")
    dip, swell, raw = (int(link.ask(c + "1", rb"(\d{3})\s*$").group(1)) for c in "ijr")
    counter = link.ask("v", rb"([p\d])(\d{6})\s*$")
    used = int(counter.group(2)) if counter.group(1) == b"p" else int(counter.group(1) + counter.group(2))
    firmware = re.search(r"V(\d+\.\d+)", banner)
    return Status(
        banner=banner.strip(),
        firmware=firmware.group(1) if firmware else "",
        interval_s=interval,
        dip_v=dip,
        swell_v=swell,
        transient_v=threshold_to_volts(raw),
        memory_used=min(1.0, used / MEMORY_UNITS),
        circular=counter.group(1) != b"p",
    )


def _read_page(link: Link) -> bytes:
    link.port.timeout = 2.0
    out = bytearray()
    while len(out) < wire.PAGE_SIZE:
        chunk = link.port.read(wire.PAGE_SIZE - len(out))
        if not chunk or (not out and chunk[0] == _END):
            return bytes(out + chunk)
        out += chunk
    return bytes(out)


def _cancel(link: Link) -> None:
    """Stop a download part-way. The logger answers any other byte by sending the page again."""
    link.port.write(_CANCEL)
    link.port.flush()
    time.sleep(1.0)
    link.port.reset_input_buffer()


def download(link: Link, progress: Progress = lambda share, text: None) -> Download:
    """Copy the logger's memory. Nothing is erased."""
    progress(0.0, "Reading settings")
    status = read_status(link)
    link._pause()
    link.port.reset_input_buffer()
    stopped_at = time.time()
    link.send(b"?V")
    reply = link.receive(1.5, 0.3)
    size = int.from_bytes(reply[-4:], "little") if len(reply) >= 4 else -1
    if not 0 < size < 1 << 28:
        link.send(b"C")  # with data in memory, only this gets the logger to where it can be told to cancel
        time.sleep(1.0)
        link.port.reset_input_buffer()
        if size == 0:
            return Download(b"", stopped_at, status)
        _cancel(link)
        raise LoggerError("The logger did not start the download. Try again; if it repeats, unplug its USB cable.")

    try:
        link.send(b"C")
        data = _read_pages(link, min(size, MEMORY_UNITS), progress)
    except BaseException:
        with suppress(serial.SerialException, OSError):  # the first error is the one to report
            _cancel(link)
        raise
    progress(1.0, "Downloaded")
    return Download(data, stopped_at, status)


def _read_pages(link: Link, expected: int, progress: Progress) -> bytes:
    data = bytearray()
    tries = 0
    while True:
        page = _read_page(link)
        if page[:1] == bytes([_END]) and len(page) == 1:
            link.port.write(_ACK)
            link.port.flush()
            return bytes(data)
        if wire.page_ok(page):
            data += page[3:-2]
            tries = 0
            link.port.write(_ACK)
            progress(min(0.99, len(data) / expected), "Downloading")
        else:
            tries += 1
            if tries > 5:
                raise LoggerError("The download kept failing its checks. Try another USB port or cable.")
            link.receive(0.5, 0.3)  # let the damaged page finish, then ask for it again
            link.port.write(_NAK)
        link.port.flush()


def listen_for_start_up(port: str = "", seconds: float = 300, progress: Progress = lambda share, text: None) -> str:
    """Wait for the text the logger prints when mains power returns, which includes its calibration factors.

    No command is known that asks for them. This only listens and never sends anything, so it cannot change them.
    """
    handle = _open(port)  # report a wrong port or missing permission now, not after the wait
    heard = bytearray()
    began = time.monotonic()
    last_byte = began
    try:
        while (now := time.monotonic()) < began + seconds:
            progress((now - began) / seconds, "Now switch the logger's mains off, wait ten seconds, and switch it on")
            try:
                if handle is None:
                    handle = _open(port)
                chunk = handle.read(max(1, handle.in_waiting))
            except (serial.SerialException, OSError, LoggerError):
                # The port can vanish while the logger has no power, so keep looking for it
                if handle is not None:
                    handle.close()
                    handle = None
                time.sleep(0.05)
                continue
            if chunk:
                heard += chunk
                last_byte = now
            text = start_up_text(bytes(heard))
            # The logger sends dots for ever afterwards, so silence alone does not mark the end
            if re.search(r"Using[^\n]*calibration", text) or ("Coefs=" in text and now - last_byte > 3):
                return text
    finally:
        if handle is not None:
            handle.close()
    text = start_up_text(bytes(heard))
    if "Coefs=" in text or "Offs=" in text:
        return text
    raise LoggerError(
        "The logger did not send its calibration factors. "
        + (f"It sent this instead: {text!r}" if text else "Nothing was heard from it.")
    )


def start_up_text(data: bytes) -> str:
    """The readable lines, without the dots the logger sends while idle."""
    lines = re.split(r"[\r\n]+", re.sub(rb"[^\r\n -~]", b"", data).decode("ascii"))
    return "\n".join(line.strip().lstrip(". ") for line in lines if line.strip(" ."))


def calibration_factors(text: str) -> dict[str, list[int]]:
    """The numbers after Offs, Coefs and Ruido (Spanish for noise). What they mean is not known."""
    return {
        name: [int(v) for v in values.split(",")]
        for name, values in re.findall(r"\b(Offs|Coefs|Ruido)=([-+]?\d+(?:,[-+]?\d+)*)", text)
    }


def erase(link: Link) -> None:
    """Delete everything in the logger's memory. This cannot be undone."""
    link.command("B")
    time.sleep(1.0)
    left = int(link.ask("v", rb"[p\d](\d{6})\s*$").group(1))
    if left:
        raise LoggerError("The logger did not confirm that its memory is empty.")


def _step(link: Link, current: int, target: int, up: str, down: str) -> None:
    for _ in range(abs(target - current)):
        link.command(up if target > current else down)


def set_thresholds(link: Link, dip_v: int, swell_v: int, transient_v: float | None) -> Status:
    if not (0 <= dip_v <= 300 and 0 <= swell_v <= 300 and swell_v >= dip_v + 5):
        raise LoggerError("Dip and swell must be 0 to 300 V, with swell at least 5 V above dip.")
    if transient_v is not None and not 2 <= transient_v <= 20:
        raise LoggerError("Transient sensitivity must be 2 to 20 V, or off.")
    now = read_status(link)
    # Move the threshold that is getting out of the way first, so they never cross
    dips = (now.dip_v, dip_v, "P1", "p1")
    swells = (now.swell_v, swell_v, "Q1", "q1")
    for change in (swells, dips) if swell_v > now.swell_v else (dips, swells):
        _step(link, *change)
    _step(link, volts_to_threshold(now.transient_v), volts_to_threshold(transient_v), "K1", "k1")
    after = read_status(link)
    if (after.dip_v, after.swell_v) != (dip_v, swell_v) or volts_to_threshold(after.transient_v) != volts_to_threshold(
        transient_v
    ):
        raise LoggerError("The logger did not take all the new settings. Read them again and check.")
    return after
