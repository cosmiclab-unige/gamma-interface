"""Gamma sensor GUI. Run python main.py, or python main.py --simulate."""
import argparse
from collections import deque
from pathlib import Path
import sys
import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox,
                               QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QMainWindow, QMessageBox, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)
from serial.tools import list_ports

from acquisition import Acquisition, BAUDRATE, parse_channel_selection
from recording import Recorder


class Window(QMainWindow):
    def __init__(self, simulate=False):
        super().__init__()
        self.setWindowTitle('Gamma • Sensor acquisition')
        self.resize(1200, 780)
        self.worker = None
        self.ready = self.closing = self.dirty = False
        self.channels = []
        self.times = deque(maxlen=60000)
        self.values = deque(maxlen=60000)
        self.recorder = Recorder()
        self.directory = Path(__file__).resolve().parent / 'data'
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        title = QLabel('GAMMA  |  Sensor acquisition')
        title.setStyleSheet('font-size: 22px; font-weight: bold; padding: 8px 0;')
        layout.addWidget(title)
        layout.addWidget(QLabel(f'Legacy firmware • {BAUDRATE:,} baud • Channels 1–64 • Voltage in V'))
        connection = QHBoxLayout()
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.setMinimumWidth(200)
        self.refresh = QPushButton('Refresh ports')
        self.refresh.clicked.connect(self.refresh_ports)
        self.selection = QLineEdit('1-8')
        self.selection.setPlaceholderText('1-8, 1,6 or blank for all 64')
        self.selection.setMaximumWidth(200)
        self.simulate = QCheckBox('Simulation')
        self.simulate.setChecked(simulate)
        self.start = QPushButton('Connect / Start')
        self.start.clicked.connect(self.toggle_connection)
        self.stop = QPushButton('Stop / Disconnect')
        self.stop.setStyleSheet('background: #a83232; color: white; padding: 6px;')
        self.stop.clicked.connect(self.stop_acquisition)
        for widget in (QLabel('Port'), self.port, self.refresh, QLabel('Channels'), self.selection,
                       self.simulate, self.start, self.stop):
            connection.addWidget(widget)
        layout.addLayout(connection)
        controls = QHBoxLayout()
        self.folder = QPushButton('Save folder…')
        self.folder.clicked.connect(self.choose_folder)
        self.duration = QDoubleSpinBox()
        self.duration.setRange(0, 86400)
        self.duration.setSuffix(' s recording (0 = manual)')
        self.duration.setMinimumWidth(230)
        self.record = QPushButton('Record CSV')
        self.record.clicked.connect(self.toggle_recording)
        self.window_seconds = QSpinBox()
        self.window_seconds.setRange(1, 30)
        self.window_seconds.setValue(5)
        self.window_seconds.setSuffix(' s plot window')
        self.window_seconds.valueChanged.connect(lambda: setattr(self, 'dirty', True))
        for widget in (self.folder, self.duration, self.record, self.window_seconds):
            controls.addWidget(widget)
        controls.addStretch()
        layout.addLayout(controls)
        self.plot = pg.PlotWidget()
        self.plot.setLabel('left', 'Sensor voltage', units='V')
        self.plot.setLabel('bottom', 'MCU elapsed time', units='s')
        self.plot.showGrid(x=True, y=True, alpha=.2)
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.addLegend()
        layout.addWidget(self.plot, 1)
        self.status = QLabel('Select the sensor board port and channels, then press Connect / Start.')
        self.stats = QLabel('Frames: 0')
        self.record_status = QLabel(f'Save folder: {self.directory}')
        self.record_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.record_status.setWordWrap(True)
        for widget in (self.status, self.stats, self.record_status):
            layout.addWidget(widget)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.render)
        self.timer.start(50)
        self.refresh_ports()
        self.update_controls()

    def refresh_ports(self):
        previous = self.port.currentText()
        self.port.clear()
        for port in list_ports.comports():
            if not port.device.startswith('/dev/ttyS'):
                self.port.addItem(port.device)
        if previous:
            self.port.setCurrentText(previous)

    def update_controls(self):
        connected = self.worker is not None
        stopping = connected and self.worker.stop_event.is_set()
        for widget in (self.port, self.refresh, self.selection, self.simulate, self.start):
            widget.setEnabled(not connected)
        self.stop.setEnabled(connected and not stopping)
        self.stop.setText('Stopping…' if stopping else 'Stop / Disconnect')
        self.record.setEnabled((self.ready and not stopping) or self.recorder.active)
        self.record.setText('Stop recording' if self.recorder.active else 'Record CSV')
        self.folder.setEnabled(not self.recorder.active)
        self.duration.setEnabled(not self.recorder.active)

    def toggle_connection(self):
        if self.worker:
            return
        try:
            self.channels = parse_channel_selection(self.selection.text())
            if not self.simulate.isChecked() and not self.port.currentText().strip():
                raise ValueError('Select or type the sensor board serial port.')
        except ValueError as exc:
            self.show_error(str(exc))
            return
        self.times.clear()
        self.values.clear()
        self.plot.clear()
        self.plot.plotItem.legend.clear()
        self.curves = []
        for index, channel in enumerate(self.channels):
            curve = self.plot.plot(name=f'CH{channel}', pen=pg.mkPen(pg.intColor(index, hues=len(self.channels)), width=1.3))
            curve.setDownsampling(auto=True, method='peak')
            curve.setClipToView(True)
            self.curves.append(curve)
        self.worker = Acquisition(self.port.currentText().strip(), self.selection.text(), self.recorder, self.simulate.isChecked())
        self.worker.batch_ready.connect(self.receive)
        self.worker.status.connect(self.status.setText)
        self.worker.error.connect(self.show_error)
        self.worker.ready.connect(self.acquisition_ready)
        self.worker.finished.connect(self.acquisition_finished)
        self.ready = False
        self.status.setText('Connecting…')
        self.worker.start()
        self.update_controls()

    def acquisition_ready(self):
        self.ready = True
        self.update_controls()

    def receive(self, times, values):
        self.times.extend(times)
        self.values.extend(values)
        self.dirty = True

    def render(self):
        if self.dirty and self.times:
            times = np.asarray(self.times)
            values = np.asarray(self.values)
            left = max(0, times[-1] - self.window_seconds.value())
            mask = times >= left
            for index, curve in enumerate(self.curves):
                curve.setData(times[mask], values[mask, index])
            self.plot.setXRange(left, max(self.window_seconds.value(), times[-1]), padding=0)
            self.plot.enableAutoRange(axis='y')
            self.dirty = False
        if self.worker:
            self.stats.setText(f'Frames: {self.worker.frames:,}  |  Channels: {len(self.channels)}  |  Discarded bytes: {self.worker.parser.discarded:,}  |  Recorded: {self.recorder.count:,}')
        if self.recorder.active and self.recorder.deadline is not None and time.monotonic() >= self.recorder.deadline:
            self.finish_recording()

    def choose_folder(self):
        directory = QFileDialog.getExistingDirectory(self, 'Sensor recording folder', str(self.directory))
        if directory:
            self.directory = Path(directory)
            self.record_status.setText(f'Save folder: {self.directory}')

    def toggle_recording(self):
        if self.recorder.active:
            self.finish_recording()
            return
        if not self.ready or self.worker is None or self.worker.stop_event.is_set():
            return
        try:
            path = self.recorder.start(self.directory, self.channels, self.worker.port,
                                       self.worker.selection, self.duration.value(), self.worker.simulate)
            self.record_status.setText(f'Recording: {path}')
        except Exception as exc:
            self.show_error(f'Cannot start recording: {exc}')
        self.update_controls()

    def finish_recording(self):
        try:
            path = self.recorder.stop()
            self.record_status.setText(f'Saved {self.recorder.count:,} sensor frames: {path}')
        except Exception as exc:
            self.show_error(f'Cannot finish recording: {exc}')
        self.update_controls()

    def stop_acquisition(self):
        if self.worker:
            self.worker.request_stop()
            self.update_controls()

    def acquisition_finished(self):
        self.worker.wait()
        self.worker.deleteLater()
        self.worker = None
        self.ready = False
        if self.recorder.active:
            self.finish_recording()
        self.update_controls()
        if self.closing:
            self.close()

    def show_error(self, message):
        self.status.setText(message)
        QMessageBox.warning(self, 'Gamma acquisition', message)

    def closeEvent(self, event):
        if self.worker:
            self.closing = True
            self.stop_acquisition()
            event.ignore()
        else:
            event.accept()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--simulate', action='store_true', help='Preview with simulated legacy sensor packets')
    args = parser.parse_args()
    app = QApplication(sys.argv)
    window = Window(simulate=args.simulate)
    window.show()
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
