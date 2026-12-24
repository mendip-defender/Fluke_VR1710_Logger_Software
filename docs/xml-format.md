# XML recording format

One recording per file, extension `.xml`, or `.xml.gz` when compressed. The schema is
[`src/mainslogger/recording.xsd`](../src/mainslogger/recording.xsd).

```xml
<recording xmlns="urn:mains-logger:recording:1" start="2026-06-01T00:00:30" end="2026-06-03T00:00:00" interval-ms="30000">
  <instrument model="FLUKE VR1710" serial="1234567" firmware="1.15"/>
  <settings nominal-voltage="230.0" nominal-frequency="50.0" dip-threshold="207" swell-threshold="253" transient-threshold="20.0"/>
  <site>Workshop</site>
  <trend columns="l1n_min l1n_max l1n_avg ng_min ng_max ng_avg freq_min freq_max freq_avg">
    <r t="2026-06-01T00:00:30">239.5 240.75 240.0 0.25 0.75 0.5 49.95 50.05 50.0</r>
  </trend>
  <quality columns="thd pst plt h3 h5 h7">
    <r t="2026-06-01T00:10:00">2.1 0.25 NaN 0.78 1.95 0.1</r>
  </quality>
  <events>
    <event kind="dip" start="2026-06-01T01:00:00" duration-ms="1000" value="195.5" channel="L1N"/>
    <event kind="transient" start="2026-06-01T05:00:00" value="325.0" channel="L1N">
      <waveform step-us="31.25">0.0 3.1 6.4</waveform>
    </event>
  </events>
</recording>
```

- Times are the logger's local time and have no time zone.
- `trend` holds one row per recording interval: phase voltage (`l1n`), neutral to earth (`ng`) in volts, and
  frequency in Hz. The time is the end of the interval.
- `quality` holds ten-minute values: harmonics `h2` to `h50` and `thd` in % of the fundamental, flicker `pst` and
  `plt`. A harmonic that was zero throughout is left out.
- `NaN` means not measured.
- `kind` is `dip`, `swell`, `interruption`, `transient` or `gap`. `value` is the most extreme voltage.
- Numbers are written with just enough digits to read back as the same 32-bit value.
