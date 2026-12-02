"""
Calibration window for the sampler: Home -> Waste bottle (X/Z) -> tray well A1 (X/Y/Z).

The window is application-modal, so the main window is locked while it is open.
All device work happens in SampleExtractionWorker; this dialog only emits requests
and reacts to the worker's results.

Project: EvoFlow Innosuisse
"""

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QDialog, QGridLayout, QLabel, QMessageBox,
                               QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from controlEntity.utils import resource_path
from evoflow.protocol import CalAxis, CalResult, CalTarget, CAL_MAX_XY_JOG_AWAY_FROM_Z_HOME_MM

XY_JOG_STEPS_MM = (50.0, 10.0, 5.0, 1.0)
Z_JOG_STEPS_MM = (10.0, 5.0, 1.0)

AXIS_NAMES = {CalAxis.X: "X", CalAxis.Y: "Y", CalAxis.Z: "Z"}

# Arrow shown for a positive / negative move of each axis, as seen on the sampler
AXIS_ARROWS = {
    CalAxis.X: {+1: "←", -1: "→"},   # X+ = left,  X- = right
    CalAxis.Y: {+1: "↓", -1: "↑"},   # Y+ = down,  Y- = up
    CalAxis.Z: {+1: "↓", -1: "↑"},   # Z+ = down (needle into the vial), Z- = up
}

# Button order per axis: the sign whose arrow points left/up comes first
AXIS_FIRST_SIGN = {CalAxis.X: +1, CalAxis.Y: -1, CalAxis.Z: -1}

# One colour per direction (axis, sign). Use the same colours for the arrows on the sampler picture.
DIRECTION_COLORS = {
    (CalAxis.X, +1): "#e53935",   # X+ ← left   red
    (CalAxis.X, -1): "#fb8c00",   # X- → right  orange
    (CalAxis.Y, -1): "#fdd835",   # Y- ↑ up     yellow
    (CalAxis.Y, +1): "#43a047",   # Y+ ↓ down   green
    (CalAxis.Z, -1): "#1e88e5",   # Z- ↑ up     blue
    (CalAxis.Z, +1): "#8e24aa",   # Z+ ↓ down   purple
}

# Optional picture of the sampler with the axis arrows drawn in DIRECTION_COLORS; shown above
# the jog buttons once the file exists in controlEntity/assets
SAMPLER_AXES_PICTURE = "sampler_axes.png"


def _mix_with_white(color: str, fraction: float) -> str:
    """Blend a #rrggbb colour with white (fraction 0 = colour, 1 = white)"""
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    r, g, b = (round(v + (255 - v) * fraction) for v in (r, g, b))
    return f"#{r:02x}{g:02x}{b:02x}"


def direction_button_style(axis: int, sign: int) -> str:
    strong = DIRECTION_COLORS[(axis, sign)]
    return f"""QPushButton {{
                    background-color: {_mix_with_white(strong, 0.6)};
                    color: black;
                    border: 2px solid {strong};
                    border-radius: 4px;
                    padding: 3px 6px;
                    font-weight: bold; }}
                QPushButton:hover {{
                    background-color: {_mix_with_white(strong, 0.35)}; }}
                QPushButton:pressed {{
                    background-color: {strong};
                    color: black; }}
                QPushButton:disabled {{
                    background-color: #d9d9d9;
                    border: 2px solid #9e9e9e;
                    color: #888888; }}
                """

RESULT_TEXT = {
    CalResult.OK: "OK",
    CalResult.NOT_HOMED: "Sampler is not homed",
    CalResult.BUSY: "Sampler is busy or did not answer",
    CalResult.Z_NOT_AT_HOME: f"Needle must be at Z home for X/Y moves over {CAL_MAX_XY_JOG_AWAY_FROM_Z_HOME_MM:g} mm",
    CalResult.OUT_OF_WORKSPACE: "Target is outside the workspace",
    CalResult.FLASH_ERROR: "Could not store the position",
}

BUTTON_STYLE = """QPushButton {
                    background-color: LightBlue;
                    color: black;
                    border: 1px solid #5aa9c9;
                    border-radius: 4px;
                    padding: 3px 6px; }
                QPushButton:hover {
                    background-color: #5dc9ff; }
                QPushButton:pressed {
                    background-color: #007cba; }
                QPushButton:disabled {
                    background-color: #d9d9d9;
                    color: #888888; }
                """

PAGE_HOME, PAGE_WASTE, PAGE_A1 = range(3)


class SamplerCalibrationDialog(QDialog):
    """Step-by-step calibration of the Waste bottle and tray A1 positions"""

    home_requested = Signal()
    jog_requested = Signal(int, float)     # axis, signed distance mm
    save_requested = Signal(int)           # CalTarget

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Sampler Calibration")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setObjectName("calibration_dialog")
        self.setStyleSheet("#calibration_dialog { background-color: #252525; } QLabel { color: lightblue; }")

        self._status = None          # latest SamplerMotionStatus
        self._jogging = {}           # axis -> distance of the jog in flight
        self._saving = False
        self._homing = False
        self._finished = False
        self._jog_buttons = {PAGE_WASTE: [], PAGE_A1: []}  # page -> [(button, axis, distance)]

        self._setup_ui()
        self._refresh_enabled()

    # ===============================
    # UI
    # ===============================

    def _setup_ui(self):
        layout = QVBoxLayout(self)

        self.title_label = QLabel(self)
        self.title_label.setStyleSheet("font-weight: bold; font-size: 14px;")
        layout.addWidget(self.title_label)

        self.pages = QStackedWidget(self)
        self.pages.addWidget(self._build_home_page())
        self.pages.addWidget(self._build_jog_page(PAGE_WASTE, (CalAxis.X, CalAxis.Z),
                                                  "Save Waste Position", CalTarget.WASTE))
        self.pages.addWidget(self._build_jog_page(PAGE_A1, (CalAxis.X, CalAxis.Y, CalAxis.Z),
                                                  "Save A1 Position", CalTarget.A1))
        layout.addWidget(self.pages)

        self.position_label = QLabel("X: -   Y: -   Z: -", self)
        layout.addWidget(self.position_label)

        self.message_label = QLabel("", self)
        self.message_label.setStyleSheet("color: orange;")
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)

        self._show_page(PAGE_HOME)

    def _build_home_page(self) -> QWidget:
        page = QWidget(self)
        page_layout = QVBoxLayout(page)
        page_layout.addWidget(QLabel("Home the sampler before calibrating.", page))
        self.home_button = QPushButton("Home", page)
        self.home_button.setStyleSheet(BUTTON_STYLE)
        self.home_button.clicked.connect(self._on_home_clicked)
        page_layout.addWidget(self.home_button)
        return page

    def _build_jog_page(self, page_index: int, axes, save_text: str, target: CalTarget) -> QWidget:
        page = QWidget(self)
        grid = QGridLayout(page)
        row = 0

        picture = QPixmap(str(resource_path("assets", SAMPLER_AXES_PICTURE)))
        if not picture.isNull():
            picture_label = QLabel(page)
            picture_label.setPixmap(picture.scaledToWidth(400, Qt.TransformationMode.SmoothTransformation))
            picture_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(picture_label, row, 0, 1, 9)
            row += 1

        for axis in axes:
            axis_label = QLabel(AXIS_NAMES[axis], page)
            axis_label.setStyleSheet("color: white; font-weight: bold; font-size: 16px;")
            axis_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(axis_label, row, 0)

            steps = Z_JOG_STEPS_MM if axis == CalAxis.Z else XY_JOG_STEPS_MM
            first, second = AXIS_FIRST_SIGN[axis], -AXIS_FIRST_SIGN[axis]
            # Large steps on the outside, e.g. X: ←50 ←10 ←5 ←1 | →1 →5 →10 →50
            distances = [first * d for d in steps] + [second * d for d in reversed(steps)]
            # Shorter rows (Z) are centred, so equal steps line up (Z ↑10 under X ←10)
            first_col = 1 + len(XY_JOG_STEPS_MM) - len(steps)
            for col, distance in enumerate(distances, start=first_col):
                sign = 1 if distance > 0 else -1
                button = QPushButton(f"{AXIS_ARROWS[axis][sign]} {abs(distance):g}", page)
                button.setStyleSheet(direction_button_style(axis, sign))
                button.setToolTip(f"{AXIS_NAMES[axis]} {distance:+g} mm")
                button.clicked.connect(lambda _=False, a=axis, d=distance: self._on_jog_clicked(a, d))
                grid.addWidget(button, row, col)
                self._jog_buttons[page_index].append((button, axis, distance))
            row += 1

        save_button = QPushButton(save_text, page)
        save_button.setStyleSheet(BUTTON_STYLE)
        save_button.clicked.connect(lambda: self._on_save_clicked(target))
        grid.addWidget(save_button, row, 0, 1, 9)
        if page_index == PAGE_WASTE:
            self.save_waste_button = save_button
        else:
            self.save_a1_button = save_button
        return page

    def _show_page(self, page_index: int):
        self.pages.setCurrentIndex(page_index)
        titles = {
            PAGE_HOME: "Step 1/3: Homing",
            PAGE_WASTE: "Step 2/3: Jog the needle into the Waste bottle and save",
            PAGE_A1: "Step 3/3: Jog the needle into well A1 and save",
        }
        self.title_label.setText(titles[page_index])
        self.message_label.setText("")
        self._refresh_enabled()

    # ===============================
    # Enable rules
    # ===============================

    def _any_motion(self) -> bool:
        return bool(self._jogging) or (self._status is not None and self._status.is_moving())

    def _refresh_enabled(self):
        """Apply all locking rules for the current page"""
        self.home_button.setEnabled(not self._homing)

        page = self.pages.currentIndex()
        if page == PAGE_HOME:
            return

        s = self._status
        homed = s is not None and s.homed and not s.sampler_busy
        z_busy = CalAxis.Z in self._jogging or (s is not None and s.busy_z)
        z_at_home = s is not None and s.z_at_home and not z_busy
        large_xy_running = any(axis != CalAxis.Z and abs(d) > CAL_MAX_XY_JOG_AWAY_FROM_Z_HOME_MM
                               for axis, d in self._jogging.items())

        for button, axis, distance in self._jog_buttons[page]:
            axis_busy = axis in self._jogging or (s is not None and s.is_axis_busy(axis))
            if not homed or self._saving or axis_busy:
                enabled = False
            elif axis == CalAxis.Z:
                enabled = not large_xy_running          # no Z move while a large X/Y move runs
            elif abs(distance) > CAL_MAX_XY_JOG_AWAY_FROM_Z_HOME_MM:
                enabled = z_at_home                     # large X/Y moves only with the needle up
            else:
                enabled = True
            button.setEnabled(enabled)

        save_button = self.save_waste_button if page == PAGE_WASTE else self.save_a1_button
        save_button.setEnabled(homed and not self._saving and not self._any_motion())

    # ===============================
    # User actions
    # ===============================

    def _on_home_clicked(self):
        self._homing = True
        self.message_label.setText("Homing...")
        self._refresh_enabled()
        self.home_requested.emit()

    def _on_jog_clicked(self, axis: int, distance: float):
        self._jogging[axis] = distance
        self.message_label.setText("")
        self._refresh_enabled()
        self.jog_requested.emit(int(axis), float(distance))

    def _on_save_clicked(self, target: CalTarget):
        self._saving = True
        self.message_label.setText("Saving...")
        self._refresh_enabled()
        self.save_requested.emit(int(target))

    # ===============================
    # Worker results
    # ===============================

    @Slot(object)
    def on_motion_status(self, status):
        self._status = status
        self.position_label.setText(f"X: {status.x:7.2f} mm   Y: {status.y:7.2f} mm   Z: {status.z:7.2f} mm"
                                    f"   {'(Z at home)' if status.z_at_home else ''}")
        self._refresh_enabled()

    @Slot(bool)
    def on_homing_finished(self, ok: bool):
        self._homing = False
        if ok:
            self._show_page(PAGE_WASTE)
        else:
            self.message_label.setText("Homing failed or timed out. Check the sampler and try again.")
            self._refresh_enabled()

    @Slot(int, bool, int)
    def on_jog_finished(self, axis: int, ok: bool, result: int):
        self._jogging.pop(axis, None)
        if not ok:
            self.message_label.setText(f"Jog {AXIS_NAMES.get(axis, axis)} rejected: "
                                       f"{RESULT_TEXT.get(result, f'error {result}')}")
        self._refresh_enabled()

    @Slot(int, bool, int)
    def on_calibration_saved(self, target: int, ok: bool, result: int):
        self._saving = False
        if not ok:
            self.message_label.setText(f"Saving failed: {RESULT_TEXT.get(result, f'error {result}')}")
            self._refresh_enabled()
            return
        if target == CalTarget.WASTE:
            self._show_page(PAGE_A1)
        else:
            self._finished = True
            QMessageBox.information(self, "Sampler Calibration", "Waste and A1 positions saved.")
            self.accept()

    # ===============================
    # Closing
    # ===============================

    def reject(self):
        """Ask before aborting (window X button or Esc)"""
        if not self._finished:
            answer = QMessageBox.question(
                self, "Abort calibration",
                "Abort the calibration? Positions that were already saved stay saved.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        super().reject()
