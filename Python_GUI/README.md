# Gamma sensor interface

Standalone Python GUI for the **old firmware used by `piezo_worker.py` in [cosmiclab-unige/cartesian-loadcell-gui](https://github.com/cosmiclab-unige/cartesian-loadcell-gui)**.
Acquires only the sensor board. Requires Python 3.10 or later and the four packages
below; there are no NI-DAQ, load-cell, or Cartesian robot dependencies.

From this directory:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py
```

Preview without a board:

```bash
.venv/bin/python main.py --simulate
```

1. Select or type the sensor board's serial port. Refresh ports after plugging it in.
2. Choose channels, such as `1-8`, `1,6`, or `1-4,8,12`. Blank selects all 64.
3. Press **Connect / Start**. Valid packets enable recording; the plot shows input
   voltage against MCU elapsed seconds. The plot window is adjustable from 1–30 s.
4. Choose a save folder and press **Record CSV**. Duration `0` means manual stop;
   a positive duration stops recording automatically. Acquisition and plots continue.
5. **Stop / Disconnect** stops the board and closes any active recording. Closing
   the window also waits for acquisition to stop and closes the files.

Simulation creates legacy binary packets and runs them through the same decoder
and recording path. Clear Simulation to use hardware.

## Compatibility

Uses exactly the legacy start commands (`start\n` for all channels or
`start,<selection>\n`) and `stop\n`, at **3,000,000 baud, 8N1**. It sends STOP
and clears stale input before START. Only the explicitly selected serial port is
opened; ports are not probed with START commands.

| Bytes | Meaning |
|---|---|
| 0–2 | `3C 3E 00` header |
| 3 | Channel count, 1–64 |
| 4–7 | uint32 timestamp, microseconds, little endian |
| 8 onward | One unsigned uint16 per selected channel, big endian |

The conversion matches the old Python reader: `volts = raw * 4.09 / 65535`.
Channel labels assume the firmware transmits selected channels in ascending order,
matching the old reader. Channel-count mismatches stop acquisition to avoid
mislabeling data. uint32 timestamp rollover is handled; duplicate or backward
MCU timestamps stop acquisition and report an error. Forward gaps remain visible.
The legacy protocol has no CRC or channel identifiers, so it cannot reliably detect
all corrupted data or verify channel identity. This GUI does not configure the
firmware sampling frequency or implement the newer Odino protocol.

## Saved data

Each recording creates a new `acquisition_0001/`, `acquisition_0002/`, etc. under
`data/` by default, alongside this program. Existing acquisitions are preserved.

- `sensors.csv`: original MCU timestamp, MCU elapsed seconds since acquisition
  started (with rollover handling), host receipt seconds relative to Record,
  unsigned raw values, and voltages for each selected channel.
- `metadata.json`: channels, port, baud rate, conversion, simulation flag,
  requested duration, UTC start/end, sample count, and time definitions.

All decoded frames in the recording window are written in the acquisition thread;
plot updates run at about 20 Hz and retain at most 60,000 frames. Recording duration
selects frames by host receipt time, including serial buffering latency; it does
not request an exact hardware sample count. MCU elapsed time starts when acquisition
starts, rather than when Record is pressed. No baseline subtraction is applied.
Storage errors are shown in the GUI and stop acquisition.

## Checks without hardware

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
```

Tests cover fragmented packets, unsigned conversion, rollover, invalid channel
counts, recording limits, serial commands, simulated GUI recording, restart, and
shutdown. Physical board compatibility and serial throughput require a hardware run.
