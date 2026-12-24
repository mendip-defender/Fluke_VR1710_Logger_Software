# Mains Logger

Modern software for the Fluke VR1710 voltage logger, replacing Power Log Classic. It has a desktop app and a
command line, for Windows and Linux.

- Opens and saves Fluke `.fpq` files, and an open [XML format](docs/xml-format.md). Also exports CSV.
- Keeps every recording in one database, and recognises readings it already has.
- Charts of voltage, neutral to earth, frequency, harmonics and flicker; events with transient waveforms.
- Monthly report as PDF or web page, checked against the UK legal voltage limits and EN 50160.
- Downloads from the logger on a schedule while it stays plugged in.
- Emails you about power cuts, voltage outside the limits and the monthly report.

> **Independent software.** This project is not made, endorsed or supported by Fluke Corporation. "Fluke", "VR1710" and
> "Power Log" are trademarks of their owner. The software comes with no warranty. Its readings, reports and alerts are
> for information only: they are not a certified measurement, and must not be relied on for safety.

> **Status:** reading `.fpq` files is tested on real recordings. **Downloading over USB has only been tested against a
> simulated logger.** Before the first download, save the logger's data with Power Log Classic.

## Install

**Ready-made programs:** from the [latest release](../../releases/latest), download the file ending in `windows.zip` or
`linux.tar.gz`, unpack it and start `mains-logger-gui`. You do not need the `sources` files to use the program. The
programs are not signed, so Windows may ask you to confirm.

**With Python 3.11 or later:**

```
pip install ".[gui,keyring]"
mains-logger-gui
```

Leave out `[gui,keyring]` on a machine that only needs the command line.

**USB driver:** on Windows the driver that came with Power Log is used. On Linux, copy
[`packaging/99-vr1710.rules`](packaging/99-vr1710.rules) to `/etc/udev/rules.d/`, run
`sudo udevadm control --reload`, and plug the logger in again.

## Command line

```
mains-logger import *.fpq                      add files to the database
mains-logger list                              show the recordings
mains-logger convert old.fpq new.xml           convert between .fpq, .xml, .xml.gz and .csv
mains-logger events --month 2026-06            list events
mains-logger report --month 2026-06            make the monthly report

mains-logger device status                     read the logger's settings
mains-logger device download                   copy its memory into the database (nothing is erased)
mains-logger device thresholds --swell 253     change what counts as an event
mains-logger device calibration                read the calibration factors (needs its mains switched off and on)
mains-logger device erase                      empty its memory (asks first)

mains-logger monitor                           automatic downloads, alerts and reports, until stopped
mains-logger service install                   run that automatically from now on
```

`mains-logger COMMAND --help` explains the options.

## Leaving it running

Reading the logger pauses its recording for up to a few minutes, so by default it is read once a day. Between
downloads the software only watches whether the logger is still on USB and whether the computer, or a UPS it can see,
has switched to battery. That gives two kinds of news:

- **At once:** the computer went on to battery, or the logger vanished from USB.
- **After the next download:** exactly when power was lost and for how long.

For an email during a power cut, the computer and the router both need battery backup. Without it, the message is
kept and sent when they are back.

## Email

Fill in Settings > Email in the app, or:

```
mains-logger config set email.host smtp.example.com
mains-logger config set email.username me@example.com
mains-logger config set email.recipients me@example.com
mains-logger email password
mains-logger email test
mains-logger config set email.enabled true
```

Gmail and Outlook need an app password. The password goes in the system keyring; the
`MAINS_LOGGER_SMTP_PASSWORD` variable overrides it on machines without one.

## Developing

```
pip install -e ".[gui,keyring,dev]"
pytest
MAINS_LOGGER_SAMPLES=/folder/with/fpq/files pytest      also checks your own recordings
```

**Releasing:** change `__version__` in `src/mainslogger/__init__.py` and add a section for it to
[CHANGELOG.md](CHANGELOG.md). When that reaches `main` and the tests pass, the release is published by itself.

[How it works](docs/how-it-works.md) covers the design and what is still unconfirmed.
Recordings are ignored by git because they can identify a site.

## Credits

This software builds on [fluke-fpq](https://github.com/mmiller7/fluke-fpq) by mmiller7 and contributors, who worked out
and documented the `.fpq` file format and the VR1710's USB protocol. The reader, the writer and the USB download here
follow that documentation, with changes for 50 Hz mains. fluke-fpq is MIT licensed; its notice is in [NOTICE](NOTICE).

## Licence

[MIT](LICENSE): anyone may use, change and share this software, including commercially, if they keep the copyright
notice. It comes with no warranty.

The ready-made programs also contain other people's libraries under their own licences, including Qt and PySide6 under
the LGPL version 3. `THIRD-PARTY.txt` and the `licenses` folder inside each download list them. If you pass a
ready-made program on, pass on those files and the matching `sources` file too.
