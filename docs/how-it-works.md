# How it works

| File | Job |
|---|---|
| `model.py` | A recording in memory. Every format and driver converts to and from this |
| `fpq.py`, `xmlfile.py`, `files.py` | File formats |
| `usb.py`, `wire.py` | Talking to the logger, and decoding what it sends |
| `db.py`, `merge.py` | SQLite storage, and recognising readings that were already stored |
| `analysis.py`, `charts.py`, `report.py` | Statistics, checks and the monthly report |
| `alerts.py`, `monitor.py`, `service.py` | Email, unattended running, starting automatically |
| `cli.py`, `gui/` | Command line and desktop app |

## Things that are easy to get wrong

- **The logger cannot record and talk at once.** Any command pauses recording until `E` is sent. `usb.connect` always
  sends it, also after an error. Nothing polls the logger; the monitor only looks at the list of USB devices.
- **The logger has no calendar the computer can read.** A download is dated backwards from the computer's clock, so
  the same reading comes back with a slightly different time in each download. `merge.py` treats a reading within half
  an interval of a stored one as the same reading.
- **Autumn clock change.** Times are local, so the repeated hour in October overlaps itself and only one of the two
  hours is kept.
- **Power Log writes impossible dates** in some files. `fpq.py` moves or merges those records and says so.
- **Swells and dips in .fpq files are stamped with their end**, interruptions with their start.
- **Mail is queued in the database**, because the router is usually off in a power cut.

## .fpq files

The layout is documented by [fluke-fpq](https://github.com/mmiller7/fluke-fpq/blob/main/docs/format.md). Differences
found in 50 Hz files:

- The header is made of strings with a length in front, so its size varies. Find its end by the text `678901234`.
- Transient waveforms are sampled at 32 kHz (640 points per cycle).
- Dip and swell durations are multiples of 1/200 s.
- Firmware 1.24 adds a 45-byte record, type `0x97`, to every row. Its meaning is unknown. It is skipped, and is not in
  files saved by this software.

## USB

The protocol is documented by [fluke-fpq](https://github.com/mmiller7/fluke-fpq/blob/main/docs/serial.md). That
project worked at 60 Hz with firmware 1.15. Not yet confirmed on a real logger at 50 Hz:

- frequency = 50 + code / 1080 Hz
- dip and swell durations in units of 1/200 s
- the clock marks being a packed date (7 bits of 1/128 s, 6 of seconds, 6 of minutes, 5 of hours, 5 of day, 3 of month).
  This explains every jump that project describes. If the marks do not decode this way, the software says that gaps may
  be wrong.
- dips, swells and transients are only placed to within one recording interval.

The last ten downloads are kept untouched in the data folder under `raw`, so they can be decoded again if any of this
needs correcting.

To stop a download part-way, the software sends the byte `18` (hex). The logger answers any byte other than `06` or `18`
by sending the same page again.

### Testing with an emulated logger

Give a network address in place of a serial port, on the command line or in Settings > Automatic downloads:

```
mains-logger device status --port socket://127.0.0.1:1710
mains-logger device download --port socket://127.0.0.1:1710
```

The emulator must offer the logger's serial line as a plain TCP connection. Its data is stored under the name "Emulator",
apart from any real logger's. Automatic downloads and alerts ignore it. No emulator is included with this software.

### Calibration factors

No command is known that asks for these. fluke-fpq saw the logger print them as text when its mains power comes on:

```
Calibracion OK
Offs=0016275,0016282 Coefs=0009009,0009008 Ruido=0000000,0000000
Using > 1.13 calibration
```

`mains-logger device calibration` downloads the data, then opens the port and listens, sending nothing, while the mains is
switched off and on. The text is kept word for word, with its date, in the `calibrations` table. Nothing here can write
calibration. Two things are not known: what the numbers mean ("Ruido" is Spanish for noise), and whether the USB port
stays open, or comes back soon enough, to catch the text on every computer.
