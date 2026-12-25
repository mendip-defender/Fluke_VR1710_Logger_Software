# Changes

## 0.1.1

- A download that keeps failing, or is stopped part-way, is now cancelled properly. The logger was sent a code that made
  it send the same page again.
- Can connect to an emulated logger, for testing without a real one.

**Downloading over USB has still not been tested on a real logger.** Save the logger's data with Power Log Classic before
the first download.

## 0.1.0

First version.

- Opens and saves Fluke `.fpq` files and an open XML format, and exports CSV.
- Keeps every recording in one database, with charts, events and transient waveforms.
- Monthly report as PDF or web page, checked against the UK legal voltage limits.
- Downloads from the logger by itself, once a day unless you change it.
- Emails about power cuts and voltage outside the limits.
- Reads the logger's calibration factors.

**Downloading over USB has only been tested against a simulated logger.** Save the logger's data with Power Log Classic
before the first download.
