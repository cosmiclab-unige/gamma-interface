"""Write every decoded sensor frame in the acquisition thread."""
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time

from acquisition import BAUDRATE, VREF


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class Recorder:
    def __init__(self):
        self.lock = threading.Lock()
        self.file = None
        self.count = 0
        self.path = None
        self.error = None

    @property
    def active(self):
        with self.lock:
            return self.file is not None

    def start(self, directory, channels, port, selection, duration=0, simulate=False):
        with self.lock:
            if self.file is not None:
                raise RuntimeError('Recording already active.')
            root = Path(directory)
            root.mkdir(parents=True, exist_ok=True)
            number = 1
            while True:
                self.path = root / f'acquisition_{number:04d}'
                try:
                    self.path.mkdir()
                    break
                except FileExistsError:
                    number += 1
            self.count, self.error = 0, None
            self.started = time.monotonic()
            self.deadline = self.started + duration if duration else None
            self.last_flush = self.started
            self.metadata = dict(status='recording', started_utc=utc_now(), channels=list(channels),
                                 port=port, baudrate=BAUDRATE, channel_selection=selection,
                                 reference_voltage=VREF, simulation=simulate,
                                 requested_duration_s=duration,
                                 voltage_conversion='raw_uint16 * 4.09 / 65535',
                                 time_basis='MCU elapsed starts at acquisition; host_received_s is relative to Record. Duration selects frames by host receipt time.',
                                 protocol='legacy: 3C 3E 00, channel count, uint32 LE microseconds, uint16 BE samples; no CRC')
            self.first_device = self.last_device = None
            try:
                self._save_metadata()
                self.file = (self.path / 'sensors.csv').open('x', newline='')
                self.writer = csv.writer(self.file)
                self.writer.writerow(['timestamp_us', 'device_elapsed_s', 'host_received_s'] +
                                     [f'CH{ch}_raw' for ch in channels] + [f'CH{ch}_V' for ch in channels])
            except Exception:
                if self.file:
                    self.file.close()
                self.file = None
                raise
            return self.path

    def _save_metadata(self):
        temporary = self.path / 'metadata.json.tmp'
        temporary.write_text(json.dumps(self.metadata, indent=2) + '\n')
        temporary.replace(self.path / 'metadata.json')

    def write(self, timestamp, elapsed, raw, volts, received):
        with self.lock:
            if self.file is None or received < self.started:
                return
            if self.deadline is not None and received >= self.deadline:
                return
            try:
                self.writer.writerow([timestamp, elapsed, received - self.started, *raw.tolist(), *volts.tolist()])
                self.count += 1
                if self.first_device is None:
                    self.first_device = elapsed
                self.last_device = elapsed
                if received - self.last_flush >= 1:
                    self.file.flush()
                    self.last_flush = received
            except Exception as exc:
                self.error = str(exc)
                raise

    def stop(self):
        with self.lock:
            if self.file is None:
                return self.path
            stream, self.file = self.file, None
            try:
                stream.close()
            except Exception as exc:
                self.error = str(exc)
                raise
            self.metadata.update(ended_utc=utc_now(), samples=self.count,
                                 status='error' if self.error else 'complete',
                                 first_device_elapsed_s=self.first_device,
                                 last_device_elapsed_s=self.last_device,
                                 host_recording_duration_s=time.monotonic() - self.started,
                                 error=self.error)
            self._save_metadata()
            return self.path
