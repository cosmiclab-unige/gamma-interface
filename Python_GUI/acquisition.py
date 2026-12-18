"""Sensor-only acquisition for the legacy firmware used by Load_cell_Python."""
import struct
import threading
import time

import numpy as np
import serial
from PySide6.QtCore import QThread, Signal

HEADER = b'\x3c\x3e\x00'
BAUDRATE = 3_000_000
VREF = 4.09


def parse_channel_selection(selection):
    if not selection.strip():
        return list(range(1, 65))
    channels = set()
    for token in selection.split(','):
        parts = token.strip().split('-')
        if len(parts) == 1:
            first = last = int(parts[0])
        elif len(parts) == 2:
            first, last = map(int, parts)
        else:
            raise ValueError('Use channels such as 1-8 or 1,6,12-16.')
        if not 1 <= first <= last <= 64:
            raise ValueError('Channels must be between 1 and 64, with ascending ranges.')
        channels.update(range(first, last + 1))
    return sorted(channels)


def build_start_command(selection):
    parse_channel_selection(selection)
    return f'start,{selection.strip()}\n' if selection.strip() else 'start\n'


class PacketParser:
    def __init__(self, channels):
        self.channels = channels
        self.buffer = bytearray()
        self.first = self.last = None
        self.extended = 0
        self.discarded = 0

    def feed(self, chunk):
        self.buffer.extend(chunk)
        frames = []
        while len(self.buffer) >= 8:
            pos = self.buffer.find(HEADER)
            if pos < 0:
                self.discarded += len(self.buffer) - 2
                del self.buffer[:-2]
                break
            if pos:
                self.discarded += pos
                del self.buffer[:pos]
            if len(self.buffer) < 8:
                break
            count = self.buffer[3]
            if not 1 <= count <= 64:
                self.discarded += 1
                del self.buffer[0]
                continue
            size = 8 + 2 * count
            if len(self.buffer) < size:
                break
            if count != len(self.channels):
                raise ValueError(f'Channel count mismatch: selected {len(self.channels)}, received {count}.')
            timestamp = struct.unpack_from('<I', self.buffer, 4)[0]
            raw = np.frombuffer(bytes(self.buffer[8:size]), dtype='>u2').astype(np.uint16)
            del self.buffer[:size]
            if self.last is None:
                self.first = timestamp
                self.extended = timestamp
            else:
                delta = (timestamp - self.last) & 0xffffffff
                if delta == 0 or delta >= 2**31:
                    raise ValueError('MCU timestamp repeated or moved backwards; restart acquisition.')
                self.extended += delta
            self.last = timestamp
            frames.append((timestamp, (self.extended - self.first) / 1e6, raw, raw.astype(float) * VREF / 65535.0))
        return frames


class Acquisition(QThread):
    batch_ready = Signal(object, object)
    status = Signal(str)
    error = Signal(str)
    ready = Signal()

    def __init__(self, port, selection, recorder, simulate=False):
        super().__init__()
        self.port, self.selection = port, selection
        self.channels = parse_channel_selection(selection)
        self.recorder = recorder
        self.simulate = simulate
        self.stop_event = threading.Event()
        self.frames = 0
        self.parser = PacketParser(self.channels)

    def request_stop(self):
        self.stop_event.set()

    def run(self):
        connection = None
        times, values = [], []
        last_display = last_data = time.monotonic()
        silent = False
        simulated_index = 0
        try:
            if not self.simulate:
                connection = serial.Serial(self.port, BAUDRATE, timeout=.05, write_timeout=.2)
                connection.write(b'stop\n')
                if self.stop_event.wait(.05):
                    return
                connection.reset_input_buffer()
                connection.write(build_start_command(self.selection).encode('ascii'))
            self.status.emit('Simulation running' if self.simulate else f'Connected to {self.port}; waiting for sensor packets…')
            while not self.stop_event.is_set():
                if self.simulate:
                    packets = []
                    for i in range(simulated_index, simulated_index + 100):
                        raw = (32768 + 6000 * np.sin(i * .0005 * 2 * np.pi * (np.asarray(self.channels) * .2 + 1))).astype('>u2')
                        packets.append(HEADER + bytes([len(self.channels)]) + struct.pack('<I', (i * 500) & 0xffffffff) + raw.tobytes())
                    simulated_index += 100
                    chunk = b''.join(packets)
                    self.stop_event.wait(.05)
                else:
                    chunk = connection.read(min(max(connection.in_waiting, 1), 65536))
                now = time.monotonic()
                decoded = self.parser.feed(chunk)
                if decoded:
                    if not self.frames:
                        self.ready.emit()
                    if silent or not self.frames:
                        self.status.emit('Receiving sensor data' + (' (simulation)' if self.simulate else ''))
                    last_data, silent = now, False
                    for timestamp, elapsed, raw, volts in decoded:
                        self.recorder.write(timestamp, elapsed, raw, volts, now)
                        times.append(elapsed)
                        values.append(volts)
                    self.frames += len(decoded)
                if times and now - last_display >= .05:
                    self.batch_ready.emit(np.asarray(times), np.asarray(values))
                    times, values = [], []
                    last_display = now
                if not silent and now - last_data > 1:
                    self.status.emit('No valid sensor data for over 1 s; waiting for packets…')
                    silent = True
        except Exception as exc:
            self.error.emit(f'{type(exc).__name__}: {exc}')
        finally:
            if connection is not None:
                try:
                    connection.write(b'stop\n')
                except Exception:
                    pass
                connection.close()
            if times:
                self.batch_ready.emit(np.asarray(times), np.asarray(values))
