import csv
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QCoreApplication, QEvent

from acquisition import Acquisition, HEADER, PacketParser, VREF, build_start_command, parse_channel_selection
from main import Window
from recording import Recorder


def packet(timestamp, raw=(0, 65535)):
    return HEADER + bytes([len(raw)]) + struct.pack('<I', timestamp) + np.asarray(raw, dtype='>u2').tobytes()


class ProtocolTests(unittest.TestCase):
    def test_matches_legacy_commands(self):
        self.assertEqual(parse_channel_selection('1-4,8,12,2'), [1, 2, 3, 4, 8, 12])
        self.assertEqual(parse_channel_selection(''), list(range(1, 65)))
        self.assertEqual(build_start_command('1,6'), 'start,1,6\n')
        self.assertEqual(build_start_command(''), 'start\n')
        for selection in ('0', '65', '8-1', '1,,2', '1-2-3'):
            with self.assertRaises(ValueError):
                parse_channel_selection(selection)

    def test_fragmented_unsigned_packets_and_rollover(self):
        parser = PacketParser([1, 6])
        payload = b'junk' + packet(0xffffff00) + packet(244, (32768, 50000))
        frames = []
        for i in range(0, len(payload), 3):
            frames.extend(parser.feed(payload[i:i + 3]))
        self.assertEqual(len(frames), 2)
        np.testing.assert_allclose(frames[0][3], [0, VREF])
        self.assertAlmostEqual(frames[1][1], .0005)
        self.assertEqual(frames[1][2].tolist(), [32768, 50000])
        self.assertEqual(parser.discarded, 4)

    def test_invalid_header_count_resynchronizes(self):
        parser = PacketParser([1, 6])
        frames = parser.feed(HEADER + b'\0junk' + packet(100))
        self.assertEqual(len(frames), 1)

    def test_mismatch_and_timestamp_reset_fail(self):
        with self.assertRaisesRegex(ValueError, 'count mismatch'):
            PacketParser([1]).feed(packet(100))
        for timestamp in (100, 99):
            parser = PacketParser([1, 6])
            parser.feed(packet(100))
            with self.assertRaisesRegex(ValueError, 'timestamp'):
                parser.feed(packet(timestamp))

    def test_recording_window_and_non_overwrite(self):
        recorder = Recorder()
        with tempfile.TemporaryDirectory() as directory:
            path = recorder.start(directory, [1, 6], 'fake', '1,6', 1)
            raw = np.asarray([0, 65535])
            volts = np.asarray([0, VREF])
            recorder.write(100, 0, raw, volts, recorder.started - .01)
            recorder.write(600, .0005, raw, volts, recorder.started + .1)
            recorder.write(1100, .001, raw, volts, recorder.deadline)
            recorder.stop()
            with (path / 'sensors.csv').open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['CH6_raw'], '65535')
            self.assertEqual(json.loads((path / 'metadata.json').read_text())['samples'], 1)
            path2 = recorder.start(directory, [1, 6], 'fake', '1,6')
            recorder.stop()
            self.assertNotEqual(path, path2)
            self.assertTrue((path / 'sensors.csv').exists())

    def test_serial_start_stop_and_record_all_frames(self):
        worker = Acquisition('fake', '1,6', Recorder())
        errors, commands = [], []
        worker.error.connect(errors.append)

        class FakeSerial:
            in_waiting = 24

            def __init__(self, *args, **kwargs):
                self.reads = 0

            def write(self, data):
                commands.append(data)

            def reset_input_buffer(self):
                pass

            def read(self, count):
                self.reads += 1
                if self.reads == 2:
                    worker.request_stop()
                return packet(self.reads * 500)

            def close(self):
                commands.append('closed')

        with tempfile.TemporaryDirectory() as directory:
            path = worker.recorder.start(directory, [1, 6], 'fake', '1,6')
            with patch('acquisition.serial.Serial', FakeSerial):
                worker.run()
            worker.recorder.stop()
            self.assertEqual(worker.frames, 2)
            self.assertEqual(worker.recorder.count, 2)
            self.assertEqual(commands, [b'stop\n', b'start,1,6\n', b'stop\n', 'closed'])
            self.assertFalse(errors)


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def pump_until(self, predicate, timeout=4):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(.01)
        self.fail('Timed out waiting for GUI state')

    def test_simulation_record_timer_restart_and_close(self):
        window = Window(simulate=True)
        errors = []
        window.show_error = errors.append
        try:
            with tempfile.TemporaryDirectory() as directory:
                window.directory = Path(directory)
                window.selection.setText('1,6')
                window.duration.setValue(.2)
                window.start.click()
                self.pump_until(lambda: window.ready and len(window.times) > 0)
                window.record.click()
                self.pump_until(lambda: not window.recorder.active)
                self.assertGreater(window.recorder.count, 0)
                path = window.recorder.path
                with (path / 'sensors.csv').open() as stream:
                    rows = list(csv.DictReader(stream))
                self.assertEqual(len(rows), window.recorder.count)
                self.assertIn('CH6_V', rows[0])
                self.assertTrue(window.worker.isRunning())
                window.stop.click()
                self.pump_until(lambda: window.worker is None)
                window.start.click()
                self.pump_until(lambda: window.ready)
                window.record.click()
                self.pump_until(lambda: window.recorder.count > 0)
                window.close()
                self.pump_until(lambda: window.worker is None)
                self.assertFalse(window.recorder.active)
                self.assertFalse(errors)
        finally:
            window.close()
            self.pump_until(lambda: window.worker is None)
            window.timer.stop()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == '__main__':
    unittest.main()
