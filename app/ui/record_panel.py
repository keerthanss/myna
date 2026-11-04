"""The Record box: pick a source, record, and pick from recent recordings."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QFileSystemWatcher, QMimeData, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from ..core import recorder as rec
from ..core.app_windows import list_app_windows
from ..core.paths import recordings_dir, set_recordings_dir

log = logging.getLogger(__name__)

_HINTS = {
    rec.SOURCE_MIC: "Records the chosen microphone.",
    rec.SOURCE_SYSTEM: (
        "Everything playing through this output, as one mix. Apps muted in "
        "the Volume Mixer are left out."
    ),
    rec.SOURCE_APP: (
        "Only this app's sound, taken from the app itself: the system volume, "
        "mute and other apps' sounds don't affect it."
    ),
}
_RECENT_ROWS = 4  # visible at once; the list scrolls beyond that
_APP_UNSUPPORTED = "Recording a single app needs Windows 11."

_TRANSCRIPT_SUFFIXES = (".srt", ".vtt", ".txt")


def _when(moment: datetime) -> str:
    today = datetime.now().date()
    if moment.date() == today:
        return f"today {moment:%H:%M}"
    if (today - moment.date()).days == 1:
        return f"yesterday {moment:%H:%M}"
    return f"{moment:%d %b %H:%M}"


class RefreshingComboBox(QComboBox):
    """Re-reads its items each time it opens, so the list is never stale."""

    def __init__(self, refresh: Callable[[], None]) -> None:
        super().__init__()
        self._refresh = refresh

    def showPopup(self) -> None:  # noqa: N802
        self._refresh()
        super().showPopup()


class RecentList(QListWidget):
    """Recent recordings; can be dragged onto the file queue."""

    def __init__(self) -> None:
        super().__init__()
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setAlternatingRowColors(True)

    def mimeData(self, items) -> QMimeData:  # noqa: N802
        data = QMimeData()
        data.setUrls(
            [QUrl.fromLocalFile(str(item.data(Qt.UserRole))) for item in items]
        )
        return data


class RecordPanel(QGroupBox):
    add_to_queue = Signal(list)       # list[Path]
    log_message = Signal(str)
    recording_changed = Signal(bool)  # True while capturing

    def __init__(
        self,
        settings,
        output_dir: Callable[[], Path | None],
    ) -> None:
        super().__init__("Record")
        # Never squeezed by the queue below: everything here must stay legible.
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._settings = settings
        self._output_dir = output_dir
        self._recorder: rec.Recorder | None = None
        self._targets_kind: str | None = None   # which source the 2nd list shows

        self._build()

        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._tick)

        # Rescan when files appear, vanish or are transcribed, debounced
        # because one recording touches the folder several times.
        self._rescan = QTimer(self)
        self._rescan.setSingleShot(True)
        self._rescan.setInterval(400)
        self._rescan.timeout.connect(self.refresh_recent)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(lambda _: self._rescan.start())

        self._restore()
        rec.remove_partial_files()
        self._watch_folder()
        self.refresh_recent()

    # ------------------------------------------------------------ layout

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(6)

        source_row = QHBoxLayout()
        self.source_combo = QComboBox()
        self.source_combo.addItem("Microphone", rec.SOURCE_MIC)
        self.source_combo.addItem("Speaker output (everything you hear)", rec.SOURCE_SYSTEM)
        self.source_combo.addItem("One app's audio", rec.SOURCE_APP)
        model = self.source_combo.model()
        if not rec.app_capture_available() and isinstance(model, QStandardItemModel):
            model.item(2).setEnabled(False)
            model.item(2).setToolTip(_APP_UNSUPPORTED)
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        source_row.addWidget(QLabel("Source"))
        source_row.addWidget(self.source_combo, 1)
        layout.addLayout(source_row)

        target_row = QHBoxLayout()
        self.target_label = QLabel("Device")
        self.target_label.setMinimumWidth(QLabel("Source").sizeHint().width())
        self.target_combo = RefreshingComboBox(self._refresh_targets)
        self.target_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.target_combo.setMinimumContentsLength(20)
        self.target_combo.currentIndexChanged.connect(self._on_target_changed)
        target_row.addWidget(self.target_label)
        target_row.addWidget(self.target_combo, 1)
        layout.addLayout(target_row)

        control_row = QHBoxLayout()
        self.record_button = QPushButton("●  Record")
        self.record_button.setObjectName("record")
        self.record_button.clicked.connect(self.toggle_recording)
        self.time_label = QLabel("0:00")
        self.time_label.setObjectName("recordTime")
        self.time_label.setMinimumWidth(64)
        self.level_bar = QProgressBar()
        self.level_bar.setObjectName("level")
        self.level_bar.setRange(0, 100)
        self.level_bar.setTextVisible(False)
        self.level_bar.setFixedHeight(8)
        control_row.addWidget(self.record_button)
        control_row.addWidget(self.time_label)
        control_row.addWidget(self.level_bar, 1)
        layout.addLayout(control_row)

        self.hint_label = QLabel()
        self.hint_label.setObjectName("hint")
        self.hint_label.setWordWrap(True)
        layout.addWidget(self.hint_label)

        recent_header = QHBoxLayout()
        recent_title = QLabel("Recent recordings")
        recent_title.setObjectName("subhead")
        recent_header.addWidget(recent_title)
        recent_header.addStretch(1)
        self.auto_queue_check = QCheckBox("Queue new recordings")
        self.auto_queue_check.setChecked(True)
        self.auto_queue_check.setToolTip(
            "Add each recording to the files to process as soon as it is saved."
        )
        recent_header.addWidget(self.auto_queue_check)
        layout.addLayout(recent_header)

        self.recent_list = RecentList()
        self.recent_list.itemDoubleClicked.connect(lambda _: self.queue_selected())
        self.recent_list.itemSelectionChanged.connect(self._sync_recent_buttons)
        layout.addWidget(self.recent_list)

        self.recent_empty = QLabel("Nothing recorded yet.")
        self.recent_empty.setObjectName("hint")
        layout.addWidget(self.recent_empty)

        buttons = QHBoxLayout()
        self.queue_button = QPushButton("Add to queue")
        self.queue_button.setToolTip("Or double-click a recording, or drag it to the queue.")
        self.queue_button.clicked.connect(self.queue_selected)
        open_button = QPushButton("Open folder")
        open_button.clicked.connect(self.open_folder)
        change_button = QPushButton("Change folder…")
        change_button.clicked.connect(self.choose_folder)
        buttons.addWidget(self.queue_button)
        buttons.addStretch(1)
        buttons.addWidget(open_button)
        buttons.addWidget(change_button)
        layout.addLayout(buttons)

        if not rec.available():
            for widget in (self.source_combo, self.target_combo, self.record_button):
                widget.setEnabled(False)

    # ------------------------------------------------------- source choice

    def _kind(self) -> str:
        return self.source_combo.currentData()

    @Slot()
    def _on_source_changed(self) -> None:
        kind = self._kind()
        self.target_label.setText("App" if kind == rec.SOURCE_APP else "Device")
        self._refresh_targets()
        self._show_hint()
        self._save()

    @Slot()
    def _on_target_changed(self) -> None:
        data = self.target_combo.currentData()
        if data is not None:
            self._settings.setValue(f"record/target_{self._kind()}", data)
        self._update_record_enabled()

    def _show_hint(self) -> None:
        if not rec.available():
            self.hint_label.setText("Recording is only available on Windows.")
            return
        if self._kind() == rec.SOURCE_APP and not rec.app_capture_available():
            self.hint_label.setText(_APP_UNSUPPORTED)
            return
        self.hint_label.setText(_HINTS[self._kind()])

    def _refresh_targets(self) -> None:
        """Fill the second dropdown, keeping the current choice if it still exists."""
        if self._recorder is not None and self._recorder.state == "recording":
            return
        kind = self._kind()
        previous = self.target_combo.currentData() if self._targets_kind == kind else None
        if previous is None:
            previous = self._settings.value(f"record/target_{kind}", "", str)
        self._targets_kind = kind
        combo = self.target_combo
        combo.blockSignals(True)
        combo.clear()
        try:
            if kind == rec.SOURCE_APP:
                self._fill_windows(previous)
            else:
                self._fill_devices(kind, previous)
        except Exception as exc:  # noqa: BLE001 - shown, never fatal
            log.exception("Listing recording sources failed")
            combo.clear()
            combo.addItem(f"Could not list sources: {exc}", None)
        finally:
            combo.blockSignals(False)
        self._update_record_enabled()

    def _fill_devices(self, kind: str, previous) -> None:
        devices = rec.list_devices(kind) if rec.available() else []
        default = next((d for d in devices if d.is_default), None)
        self.target_combo.addItem(
            f"Default — {default.name}" if default else "Windows default", ""
        )
        for device in devices:
            self.target_combo.addItem(device.name, device.id)
        index = self.target_combo.findData(previous)
        self.target_combo.setCurrentIndex(max(0, index))

    def _fill_windows(self, previous) -> None:
        windows = list_app_windows() if rec.app_capture_available() else []
        for window in windows:
            # The data is "pid:exe" so the choice survives a title change.
            self.target_combo.addItem(window.label, f"{window.pid}:{window.app_name}")
            self.target_combo.setItemData(
                self.target_combo.count() - 1, window.title, Qt.ToolTipRole
            )
        if not windows:
            self.target_combo.addItem("No app windows are open", None)
            return
        index = self.target_combo.findData(previous)
        if index < 0 and isinstance(previous, str) and ":" in previous:
            # Same app, new process (it was restarted): match on the name.
            wanted = previous.split(":", 1)[1]
            index = next(
                (i for i in range(self.target_combo.count())
                 if str(self.target_combo.itemData(i)).endswith(f":{wanted}")),
                -1,
            )
        self.target_combo.setCurrentIndex(max(0, index))

    def _current_source(self) -> rec.Source | None:
        kind = self._kind()
        data = self.target_combo.currentData()
        if kind == rec.SOURCE_APP:
            if not data:
                return None
            pid_text, name = str(data).split(":", 1)
            return rec.Source(kind, pid=int(pid_text), name=name)
        if data is None:
            return None
        name = "Microphone" if kind == rec.SOURCE_MIC else "Speakers"
        return rec.Source(kind, device_id=data, name=name)

    def _update_record_enabled(self) -> None:
        busy = self._recorder is not None
        if busy:
            # Recording: the button is Stop. Saving: wait for it to finish.
            self.record_button.setEnabled(self._recorder.state == "recording")
            return
        possible = rec.available() and self._current_source() is not None
        if self._kind() == rec.SOURCE_APP and not rec.app_capture_available():
            possible = False
        self.record_button.setEnabled(possible)

    # --------------------------------------------------------- recording

    def is_recording(self) -> bool:
        return self._recorder is not None and self._recorder.state == "recording"

    def is_saving(self) -> bool:
        return self._recorder is not None and self._recorder.state == "saving"

    @Slot()
    def toggle_recording(self) -> None:
        if self._recorder is not None:
            if self._recorder.state == "recording":
                self._recorder.stop()
                self.record_button.setEnabled(False)
                self.record_button.setText("Saving…")
            return

        source = self._current_source()
        if source is None:
            return
        try:
            folder = recordings_dir()
        except OSError as exc:
            QMessageBox.warning(self, "No recordings folder", str(exc))
            return
        recorder = rec.Recorder(source, rec.new_recording_path(source, folder))
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            recorder.start()
        except rec.RecorderError as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Could not record", str(exc))
            return
        QGuiApplication.restoreOverrideCursor()

        self._recorder = recorder
        self._save()
        self.record_button.setText("■  Stop")
        self.record_button.setProperty("active", True)
        self._restyle(self.record_button)
        for widget in (self.source_combo, self.target_combo):
            widget.setEnabled(False)
        self.log_message.emit(
            f"Recording {source.describe()} to {recorder.wav_path.name}"
        )
        self._timer.start()
        self.recording_changed.emit(True)
        self._update_record_enabled()

    @Slot()
    def _tick(self) -> None:
        recorder = self._recorder
        if recorder is None:
            self._timer.stop()
            return
        for note in recorder.take_notes():
            self.log_message.emit(note)

        state = recorder.state
        if state == "recording":
            self.time_label.setText(rec.format_duration(recorder.elapsed))
            level = recorder.take_level()
            # A square-root curve, so ordinary speech moves the meter visibly.
            self.level_bar.setValue(int(min(1.0, level) ** 0.5 * 100))
            return

        self.level_bar.setValue(0)
        if state == "saving":
            if self.record_button.text() != "Saving…":
                self.record_button.setText("Saving…")
                self.record_button.setEnabled(False)
                self.recording_changed.emit(False)
            self.time_label.setText(f"{recorder.save_progress:.0%}")
            return

        if state in ("done", "failed"):
            self._timer.stop()
            self._recorder = None
            self._reset_controls()
            self.recording_changed.emit(False)
            if state == "failed":
                self.log_message.emit(f"Recording failed: {recorder.error}")
                QMessageBox.warning(self, "Recording failed", recorder.error)
            else:
                path = recorder.result_path
                self.log_message.emit(
                    f"Saved recording {path.name} "
                    f"({rec.format_duration(recorder.recorded_seconds)})"
                )
                self.refresh_recent(select=path)
                if self.auto_queue_check.isChecked() and path is not None:
                    self.add_to_queue.emit([path])

    def _reset_controls(self) -> None:
        self.record_button.setText("●  Record")
        self.record_button.setProperty("active", False)
        self._restyle(self.record_button)
        self.time_label.setText("0:00")
        self.level_bar.setValue(0)
        self.source_combo.setEnabled(rec.available())
        self.target_combo.setEnabled(rec.available())
        self._refresh_targets()

    @staticmethod
    def _restyle(widget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def shutdown(self) -> None:
        """Called when the window closes. Stops quickly, keeping a WAV."""
        recorder = self._recorder
        if recorder is None:
            return
        if recorder.state == "recording":
            # Compressing an hour of audio takes about a minute; nobody wants
            # to wait that long for a window to close. The WAV is a complete
            # recording and shows up in the list next time.
            recorder.compress = False
            recorder.stop()
            for _ in range(200):  # 10 s at most; the file is safe either way
                if recorder.wait(0.05):
                    break
                QApplication.processEvents()
        # If it was already compressing, the WAV is only deleted once the
        # .m4a is complete, so quitting part-way loses nothing.

    # --------------------------------------------------- recent recordings

    def _watch_folder(self) -> None:
        for path in self._watcher.directories():
            self._watcher.removePath(path)
        try:
            self._watcher.addPath(str(recordings_dir()))
        except OSError:
            pass

    @Slot()
    def refresh_recent(self, select: Path | None = None) -> None:
        exclude = set()
        if self._recorder is not None:
            exclude.add(self._recorder.wav_path)
            exclude.add(self._recorder.wav_path.with_suffix(".m4a"))
        selected = {
            item.data(Qt.UserRole) for item in self.recent_list.selectedItems()
        }
        if select is not None:
            selected = {select}
        self.recent_list.clear()
        try:
            folder = recordings_dir()
        except OSError:
            folder = None
        recordings = rec.recent_recordings(folder, exclude=exclude) if folder else []
        for info in recordings:
            item = QListWidgetItem(self._describe(info))
            item.setData(Qt.UserRole, info.path)
            item.setToolTip(str(info.path))
            self.recent_list.addItem(item)
            if info.path in selected:
                item.setSelected(True)
        self.recent_list.setVisible(bool(recordings))
        self.recent_empty.setVisible(not recordings)
        if recordings:
            rows = min(len(recordings), _RECENT_ROWS)
            # The stylesheet pads each row 5 px top and bottom and the list 4 px;
            # sizeHintForRow does not always include that before first paint.
            row_height = max(
                self.recent_list.sizeHintForRow(0),
                self.recent_list.fontMetrics().height() + 12,
            )
            frame = self.recent_list.frameWidth() * 2 + 10
            self.recent_list.setFixedHeight(rows * row_height + frame)
        self._sync_recent_buttons()
        self.updateGeometry()

    def _describe(self, info: rec.RecordingInfo) -> str:
        # Recordings are named by date already; a file put here by hand is not,
        # so it gets its modified time instead.
        parts = [info.path.stem]
        if not info.path.stem[:4].isdigit():
            parts.append(_when(info.modified))
        parts += [rec.format_duration(info.duration), rec.format_size(info.size_bytes)]
        if self._has_transcript(info.path):
            parts.append("transcribed ✓")
        return "   ·   ".join(parts)

    def _has_transcript(self, path: Path) -> bool:
        folders = [path.parent]
        custom = self._output_dir()
        if custom is not None:
            folders.append(custom)
        return any(
            (folder / f"{path.stem}{suffix}").exists()
            for folder in folders
            for suffix in _TRANSCRIPT_SUFFIXES
        )

    def _sync_recent_buttons(self) -> None:
        self.queue_button.setEnabled(bool(self.recent_list.selectedItems()))

    @Slot()
    def queue_selected(self) -> None:
        paths = [
            Path(item.data(Qt.UserRole)) for item in self.recent_list.selectedItems()
        ]
        paths = [p for p in paths if p.exists()]
        if paths:
            self.add_to_queue.emit(paths)

    @Slot()
    def open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(recordings_dir())))

    @Slot()
    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Where should recordings be saved?", str(recordings_dir())
        )
        if not folder:
            return
        set_recordings_dir(Path(folder))
        self._watch_folder()
        self.refresh_recent()
        self.log_message.emit(f"Recordings will be saved in {folder}")

    # --------------------------------------------------------- settings

    def _restore(self) -> None:
        get = self._settings.value
        index = self.source_combo.findData(get("record/source", rec.SOURCE_MIC, str))
        if index == 2 and not rec.app_capture_available():
            index = 0
        self.source_combo.blockSignals(True)
        self.source_combo.setCurrentIndex(max(0, index))
        self.source_combo.blockSignals(False)
        self.auto_queue_check.setChecked(get("record/auto_queue", True, bool))
        self._on_source_changed()

    def _save(self) -> None:
        kind = self._kind()
        self._settings.setValue("record/source", kind)
        data = self.target_combo.currentData()
        if data is not None:
            self._settings.setValue(f"record/target_{kind}", data)
        self._settings.setValue("record/auto_queue", self.auto_queue_check.isChecked())

    def save_settings(self) -> None:
        self._save()
