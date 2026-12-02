"""
Main UI for the EvoFlow control entity application

Project: EvoFlow Innosuisse
Author: Patipol Thanuphol, Scientific Researcher at ZHAW — thau@zhaw.ch | patipol.thanuphol@zhaw.ch
Created: April 2026
"""

import time
import os
import sys
import configparser
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox, QWidget, QVBoxLayout, QLCDNumber, QLineEdit, QComboBox, QCalendarWidget, QTextEdit, QTimeEdit
from PySide6.QtWidgets import QPushButton, QGroupBox, QTabWidget, QTableView, QMenuBar, QStatusBar, QLabel, QCheckBox, QColorDialog, QHBoxLayout, QSizePolicy
from PySide6.QtUiTools import QUiLoader
from PySide6.QtCore import Qt, QFile, QTimer, QDate, QTime, QIODeviceBase, QEvent, QMetaObject
from PySide6.QtGui import QKeyEvent, QTextCharFormat, QStandardItemModel, QStandardItem, QWheelEvent, QCloseEvent, QAction, QPixmap
from controlEntity.widgets.evoflowWidget import EvoFlowWidget
from controlEntity.widgets.sampleExtractionWidget import SampleExtractionWidget
from controlEntity.widgets.samplerCalibrationDialog import SamplerCalibrationDialog
from controlEntity.widgets.PlotWidget import PlotWidget
from controlEntity.logic.ntfy_worker import NtfyWorker

from controlEntity.logic.logic import Logic


prog_size_width = 1800
prog_size_height = 900

class MainUI(QMainWindow):
    """Main UI class for the EvoFlow control entity application"""

    def __init__(self):
        super().__init__()

        self.setWindowTitle("EvoFlow Control Entity")
        self.setGeometry(0, 60, prog_size_width, prog_size_height)
        self.setMinimumSize(prog_size_width, prog_size_height)

        self.logic = Logic()

        self.setup_ui()
        self.connect_signals()

    def setup_ui(self):
        """Set up the UI components"""
        central_widget = QWidget(self)
        central_widget.setObjectName("central_widget")
        central_widget.setStyleSheet("#central_widget { background-color: '#252525'; }")

        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)

        self.evoflow_widget = EvoFlowWidget(1800, 450)
        self.sample_extraction_widget = SampleExtractionWidget(560, 225)
        self.plot_widget = PlotWidget(self)
        self.plot_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        main_layout.addWidget(self.evoflow_widget, alignment=Qt.AlignmentFlag.AlignHCenter)
        main_layout.addWidget(self.plot_widget, stretch=1)

        self.setCentralWidget(central_widget)

        # Overlay the sample extraction widget on top of the EvoFlow widget.
        self.sample_extraction_widget.setParent(self.evoflow_widget)
        self.sample_extraction_widget.move(1218, 45)
        self.sample_extraction_widget.raise_()
        self.sample_extraction_widget.show()

    def connect_signals(self):
        """Connect signals to their respective slots"""
        # =====================================
        # Evoflow signals
        # =====================================

        # Telemetry
        self.logic.evoflow_worker.telemetry_updated.connect(self.evoflow_widget.update_telemetry,Qt.ConnectionType.QueuedConnection,)
        self.logic.evoflow_worker.telemetry_updated.connect(self.logic.data_logging_worker.update_evoflow_telemetry)
        self.logic.evoflow_worker.telemetry_updated.connect(self.logic.ODController_bioreactor_worker.update_telemetry)
        self.logic.evoflow_worker.evoflow_status_updated.connect(self.evoflow_widget.update_evoflow_status,Qt.ConnectionType.QueuedConnection,)
        self.logic.evoflow_worker.evoflow_comm_status_updated.connect(self.evoflow_widget.update_evoflow_comm_status,Qt.ConnectionType.QueuedConnection,)
        self.logic.evoflow_worker.rpi_temp_updated.connect(self.evoflow_widget.update_rpi_temp,Qt.ConnectionType.QueuedConnection,)
        self.logic.evoflow_worker.no_of_evoflow_reset.connect(self.evoflow_widget.update_no_of_evoflow_reset,Qt.ConnectionType.QueuedConnection,)

        self.logic.evoflow_worker.safety_guard_requested.connect(self.evoflow_widget.handle_reset_all_slideswitches)
        self.logic.evoflow_worker.safety_guard_requested.connect(self.evoflow_widget.handle_od_control_bioreactor_toggle_from_safety_guard)

        # Controller
        self.logic.ODController_bioreactor_worker.controller_command_updated.connect(self.logic.evoflow_worker.handle_controller_command)
        self.logic.ODController_bioreactor_worker.od_running_updated.connect(self.evoflow_widget.handle_od_running_state_changed)
        self.logic.ODController_bioreactor_worker.medium_consumption_updated.connect(self.evoflow_widget.update_medium_consumption,Qt.ConnectionType.QueuedConnection,)

        # Notifications
        self.logic.evoflow_worker.ntfy_notification_requested.connect(self.logic.ntfy_worker.send_notification)
        self.logic.ntfy_worker.ntfy_hold_status_updated.connect(self.evoflow_widget.handle_reset_ntfy_btn_state,Qt.ConnectionType.QueuedConnection,)

        # Switches
        self.evoflow_widget.pump_on_off_requested.connect(self.logic.evoflow_worker.set_on_off_pumps)
        self.evoflow_widget.magneticStirrer_on_off_requested.connect(self.logic.evoflow_worker.set_on_off_magnetic_stirrers)
        self.evoflow_widget.od_on_off_requested.connect(self.logic.evoflow_worker.set_on_off_od_ctrls)
        self.evoflow_widget.tempCtrl_on_off_requested.connect(self.logic.evoflow_worker.set_on_off_temp_ctrls)
        self.evoflow_widget.valve_on_off_requested.connect(self.logic.evoflow_worker.set_on_off_valves)
        self.evoflow_widget.phtCount_on_off_requested.connect(self.logic.evoflow_worker.set_on_off_pht_count)

        # Buttons
        self.evoflow_widget.pump_sp_update_requested.connect(self.logic.evoflow_worker.set_setpoint_pumps)
        self.evoflow_widget.pump_4_flow_for_sample_update_requested.connect(self.logic.sampling_policy_worker.handle_pump_4_flow_rate)
        self.evoflow_widget.magneticStirrer_sp_update_requested.connect(self.logic.evoflow_worker.set_setpoint_magnetic_stirrers)
        self.evoflow_widget.tempCtrl_sp_update_requested.connect(self.logic.evoflow_worker.set_setpoint_temp_ctrls)
        self.evoflow_widget.od_control_bioreactor_customized_btn_requested.connect(self.logic.ODController_bioreactor_worker.set_od_control_enabled)
        self.evoflow_widget.od_control_bioreactor_initial_od_update_requested.connect(self.logic.ODController_bioreactor_worker.set_A0)
        self.evoflow_widget.od_control_bioreactor_setpoint_od_update_requested.connect(self.logic.ODController_bioreactor_worker.set_A_setpoint)

        self.evoflow_widget.reset_evoflow_requested.connect(self.logic.evoflow_worker.reset_evoflow)
        self.evoflow_widget.level_sensor_customized_btn_status_updated.connect(self.logic.evoflow_worker.update_level_sensor_status)
        self.evoflow_widget.reset_ntfy_requested.connect(self.logic.ntfy_worker.clear_hold_status)

        # =====================================
        # Sample Extraction signals
        # =====================================

        self.sample_extraction_widget.start_manual_sample_extraction_requested.connect(self.logic.sampling_policy_worker.start_manual_sample_extraction)
        self.sample_extraction_widget.start_auto_sample_extraction_requested.connect(self.logic.sampling_policy_worker.start_auto_sample_extraction)
        self.sample_extraction_widget.stop_auto_sample_extraction_requested.connect(self.logic.sampling_policy_worker.stop_auto_sample_extraction)

        self.sample_extraction_widget.sample_extraction_auto_mode_changed.connect(self.logic.sampling_policy_worker.handle_sample_extraction_auto_mode)
        self.sample_extraction_widget.auto_mode_start_position_changed.connect(self.logic.sampling_policy_worker.set_auto_mode_start_position)
        self.sample_extraction_widget.auto_mode_sampling_interval_changed.connect(self.logic.sampling_policy_worker.set_sampling_interval)
        self.sample_extraction_widget.auto_mode_volume_per_sample_changed.connect(self.logic.sampling_policy_worker.set_volume_per_sample)
        self.sample_extraction_widget.reset_filled_tray_requested.connect(self.logic.data_logging_worker.handle_reset_filled_tray_event)
        self.logic.sample_extraction_worker.telemetry_updated.connect(self.sample_extraction_widget.update_telemetry_sample_extraction,Qt.ConnectionType.QueuedConnection,)
        self.logic.sample_extraction_worker.telemetry_updated.connect(self.evoflow_widget.update_telemetry_sample_extraction,Qt.ConnectionType.QueuedConnection,)
        self.logic.sample_extraction_worker.telemetry_updated.connect(self.logic.data_logging_worker.update_sample_extraction_telemetry)
        self.logic.sample_extraction_worker.sample_extraction_comm_status_updated.connect(self.evoflow_widget.update_sample_extraction_comm_status,Qt.ConnectionType.QueuedConnection,)
        self.logic.sample_extraction_worker.sample_extraction_moving_status_updated.connect(self.logic.sampling_policy_worker.handle_sample_extraction_moving_status)
        self.logic.sampling_policy_worker.blink_timer_timeout.connect(self.sample_extraction_widget.handle_blink_timer_timeout,Qt.ConnectionType.QueuedConnection,)
        self.logic.sampling_policy_worker.append_rack_filled_position_requested.connect(self.sample_extraction_widget.sample_extraction_rack.mark_filled_position,Qt.ConnectionType.QueuedConnection,)
        self.logic.sampling_policy_worker.sample_extraction_requested.connect(self.logic.sample_extraction_worker.start_sample_extraction)
        self.logic.sampling_policy_worker.turn_pump_4_on_off.connect(self.evoflow_widget.handle_turn_pump_4_on_off,Qt.ConnectionType.QueuedConnection,)
        self.logic.sampling_policy_worker.sample_extraction_event.connect(self.logic.data_logging_worker.handle_sample_extraction_event)

        # Sampler calibration
        self.sample_extraction_widget.calibration_requested.connect(self.open_sampler_calibration)
        self.logic.sample_extraction_worker.sample_extraction_rejected.connect(self._on_sample_extraction_rejected, Qt.ConnectionType.QueuedConnection)

        # =====================================
        # Plot / Data logging signals
        # =====================================
        self.plot_widget.start_logging_requested.connect(self.logic.data_logging_worker.start_logging)
        self.plot_widget.stop_logging_requested.connect(self.logic.data_logging_worker.stop_logging)
        self.plot_widget.plot_view_requested.connect(self.logic.data_logging_worker.request_plot_view)
        self.plot_widget.open_logged_data_requested.connect(self.logic.data_logging_worker.load_logged_data_from_directory)
        self.plot_widget.export_log_requested.connect(self.logic.data_logging_worker.export_logged_data_to_csv)
        self.plot_widget.map_selected_x_axis_to_closest_data_point_requested.connect(self.logic.data_logging_worker.map_selected_x_axis_to_closest_data_point)
        self.plot_widget.add_annotation_requested.connect(self.logic.data_logging_worker.add_annotation_to_selected_x_axis)
        self.plot_widget.delete_annotation_requested.connect(self.logic.data_logging_worker.delete_annotation_at_selected_x_axis)

        self.logic.data_logging_worker.plot_data_updated.connect(self.plot_widget.update_plot_from_logged_data)
        self.logic.data_logging_worker.logging_state_changed.connect(self.plot_widget.set_logging_state)
        self.logic.data_logging_worker.status_message.connect(self.plot_widget.show_status_message)
        self.logic.data_logging_worker.message_box_requested.connect(self.plot_widget.handle_message_box)
        self.logic.data_logging_worker.x_axis_selection_mapped.connect(self.plot_widget.handle_mapped_x_axis_selection)
        self.logic.data_logging_worker.annotation_for_selected_x_axis.connect(self.plot_widget.display_annotation_for_selected_x_axis)
        self.logic.data_logging_worker.update_configuration_requested.connect(self.plot_widget._on_update_configuration_clicked)


    def open_sampler_calibration(self):
        """Open the calibration window and wire it to the sample extraction worker"""
        worker = self.logic.sample_extraction_worker
        dialog = SamplerCalibrationDialog(self)

        worker_to_dialog = [
            (worker.motion_status_updated, dialog.on_motion_status),
            (worker.homing_finished, dialog.on_homing_finished),
            (worker.jog_finished, dialog.on_jog_finished),
            (worker.calibration_saved, dialog.on_calibration_saved),
        ]
        for signal, slot in worker_to_dialog:
            signal.connect(slot, Qt.ConnectionType.QueuedConnection)

        # Worker lives in its own thread, so these calls are queued into it
        dialog.home_requested.connect(worker.home_sampler)
        dialog.jog_requested.connect(worker.jog_axis)
        dialog.save_requested.connect(worker.save_calibration)

        def on_finished(_result):
            for signal, slot in worker_to_dialog:
                signal.disconnect(slot)
            QMetaObject.invokeMethod(worker, "end_calibration", Qt.ConnectionType.QueuedConnection)
        dialog.finished.connect(on_finished)

        QMetaObject.invokeMethod(worker, "begin_calibration", Qt.ConnectionType.QueuedConnection)
        dialog.show()  # show(), not open(): open() would reset the modality to WindowModal

    def _on_sample_extraction_rejected(self, reason: str):
        """The worker refused a sample extraction (calibration window open or calibration not synced)"""
        if self.sample_extraction_widget.sample_extraction_auto_mode:
            self.sample_extraction_widget._on_stop_auto_clicked()  # same as pressing Stop
            reason += "\n\nAuto sampling was stopped."
        QMessageBox.warning(self, "Sample Extraction", reason)

    def closeEvent(self, event: QCloseEvent):
        """Stop background threads before the main window closes"""
        self.logic.shutdown()
        super().closeEvent(event)
