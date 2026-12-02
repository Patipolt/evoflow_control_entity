"""
Setup worker threads for Sample Extraction device communication and telemetry processing.

Project: EvoFlow Innosuisse
Author: Patipol Thanuphol, Scientific Researcher at ZHAW — thau @zhaw.ch | patipol.thanu@gmail.com
Created: April 2026
"""

import copy
import time

from PySide6.QtCore import QObject, QThread, Signal, Slot, QTimer, QCoreApplication, QEventLoop
from evoflow.device.sample_extraction import SampleExtractionDevice, SampleExtractionTelemetry, SamplerCalibrationData
from evoflow.protocol import CalResult, CalTarget, CAL_VALID_WASTE, CAL_VALID_A1
from controlEntity.logic import calibration_store
from controlEntity.utils import Utils

# Sampler calibration: the RPi copy (calibration_store) is the master. The Nucleo sets
# CAL_STATUS_NEEDS_SYNC after every boot until the RPi has written its copy.
STATUS_CHECK_EVERY_N_POLLS = 5      # read MOTION_STATUS every Nth successful telemetry poll (5 x 200 ms = 1 s)
SYNC_RETRY_INTERVAL_S = 10.0        # wait before retrying a failed calibration sync
RESYNC_AFTER_FAILED_POLLS = 3       # after this many failed telemetry polls, sync again once communication is back
CAL_POLL_INTERVAL_MS = 100          # status/ACK poll while the calibration window is open or a command is pending
CAL_HOMING_TIMEOUT_S = 60.0
CAL_COMMAND_TIMEOUT_S = 15.0


class SampleExtractionWorker(QObject):
    """Worker class to handle Sample Extraction device communication in a separate thread"""

    # Outgoing signals
    telemetry_updated = Signal(SampleExtractionTelemetry)
    sample_extraction_comm_status_updated = Signal(bool)
    sample_extraction_moving_status_updated = Signal(bool)

    # Sampler calibration
    sample_extraction_rejected = Signal(str)        # reason; the sample extraction was not started
    calibration_sync_finished = Signal(bool, str)   # ok, message
    motion_status_updated = Signal(object)          # SamplerMotionStatus (copy)
    homing_finished = Signal(bool)                  # ok
    jog_finished = Signal(int, bool, int)           # axis, ok, CalResult
    calibration_saved = Signal(int, bool, int)      # CalTarget, ok, CalResult

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 0.01, sender_addr: int = 0x01, receiver_addr: int = 0xC9, sampling_rate_ms: int = 200,
                 calibration_sync_required: bool = True):
        super().__init__()
        self.sample_extraction = SampleExtractionDevice(port, baudrate, timeout, sender_addr, receiver_addr)
        self.sampling_rate_ms = sampling_rate_ms
        self._running = False
        self._telemetry_timer = None
        self.is_sample_extraction_moving = False
        self.utils = Utils()

        # Sampler calibration state, only touched in the worker thread
        self.calibration_sync_required = calibration_sync_required  # refuse sample extractions until synced
        self._synced = False                # the Nucleo uses the RPi calibration since its last boot
        self._next_sync_try = 0.0
        self._status_tick = 0
        self._failed_telemetry_polls = 0
        self._calibration_active = False    # the calibration window is open
        self._cal_timer = None
        self._homing_deadline = None
        self._homing_armed = False          # homing was seen running (done flag low or sampler busy)
        self._pending_jogs = {}             # axis -> {"seq", "order", "deadline", "acked"}
        self._pending_push = None           # {"kind": "sync"|"save", "data", "target", "seq", "order", "deadline"}
        self._send_order = 0
        self._seq_order = {}                # seq -> send order, to tell whether an ACK is newer than a command

    @Slot()
    def start(self):
        """Start the worker thread and begin reading telemetry"""
        try:
            if self._running:
                return  # Already running
            self._running = True
            self.sample_extraction.connect()
            self._homing_after_startup()
            self._telemetry_timer = QTimer(self)
            self._telemetry_timer.timeout.connect(self._poll_telemetry)
            self._telemetry_timer.start(self.sampling_rate_ms)
        except Exception as e:
            # print(f"Failed to connect to Sample Extraction device: {e}")
            return
    
    @Slot()
    def stop(self):
        """Stop the worker thread and clean up resources"""
        try:
            if not self._running:
                return  # Already stopped

            self._running = False
            if self._telemetry_timer is not None:
                self._telemetry_timer.stop()
            if self._cal_timer is not None:
                self._cal_timer.stop()

            self.sample_extraction.disconnect()
        except Exception as e:
            print(f"Failed to disconnect from Sample Extraction device: {e}")

    @Slot()
    def _poll_telemetry(self):
        """Poll telemetry from the Sample Extraction device"""
        try:
            if self.sample_extraction.get_all_telemetry():
                self.telemetry_updated.emit(self.sample_extraction.sample_extraction_telemetry)
                self.sample_extraction_comm_status_updated.emit(True)
                if not self.sample_extraction.sample_extraction_telemetry.done_flag:
                    self.is_sample_extraction_moving = True
                    self.sample_extraction_moving_status_updated.emit(True)
                else:
                    self.is_sample_extraction_moving = False
                    self.sample_extraction_moving_status_updated.emit(False)
                self._after_telemetry_ok()
            else:
                self.sample_extraction_comm_status_updated.emit(False)
                self._after_telemetry_failed()
        except Exception as e:
            print(f"Failed to get telemetry from Sample Extraction device: {e}")
            return None

    def _homing_after_startup(self):
        """Perform homing after startup and wait for completion"""
        self.is_sample_extraction_moving = True
        ret_pos = self.utils.return_row_col_sample_extraction("Homing")  # Set to home position
        self.sample_extraction.set_position(ret_pos[0], ret_pos[1])  # Set to home position
        self.sample_extraction.start_sample_extraction()  # Start the homing process

    @Slot(tuple) 
    def start_sample_extraction(self, position: tuple):
        """Start the sample extraction process at the specified row and column"""
        reason = self._sample_extraction_blocked_reason(position)
        if reason:
            print(reason)
            self.sample_extraction_rejected.emit(reason)
            return
        try:
            self.sample_extraction.set_position(position[0], position[1])
            self.sample_extraction.start_sample_extraction()
        except Exception as e:
            print(f"Failed to start sample extraction on Sample Extraction device: {e}")

    # ===============================
    # Sampler calibration: sync of the RPi copy to the Nucleo
    # ===============================

    def _sample_extraction_blocked_reason(self, position) -> str:
        """Return why a sample extraction must not start now, or "" if it may"""
        if self._calibration_active:
            return "Sample extraction not started: the sampler calibration window is open."
        is_homing = position is not None and tuple(position[:2]) ==tuple(self.utils.return_row_col_sample_extraction("Homing"))
        if self.calibration_sync_required and not self._synced and not is_homing:  # homing needs no calibration
            return "Sample extraction not started: the sampler calibration is not synced to the sampler yet."
        return ""

    def _after_telemetry_ok(self):
        """Called after every successful telemetry poll: starts a calibration sync when needed"""
        self._failed_telemetry_polls = 0
        if self._cal_timer is not None and self._cal_timer.isActive():
            return  # the calibration poll reads the status itself
        self._status_tick += 1
        if self._synced and self._status_tick % STATUS_CHECK_EVERY_N_POLLS == 0:
            status = self._read_motion_status()
            if status is not None:
                self._check_needs_sync(status)
        self._sync_if_due()

    def _after_telemetry_failed(self):
        """Called after every failed telemetry poll: sync again once the sampler answers again"""
        self._failed_telemetry_polls += 1
        if self._failed_telemetry_polls >= RESYNC_AFTER_FAILED_POLLS and self._synced:
            print("Sample Extraction device not answering: the calibration will be synced again when it is back.")
            self._synced = False
            self._next_sync_try = 0.0

    def _read_motion_status(self):
        """Read position and status bits; None on any failure (not printed: this runs every second)"""
        try:
            return self.sample_extraction.get_motion_status()
        except Exception:
            return None

    def _check_needs_sync(self, status):
        """The Nucleo restarted (NEEDS_SYNC set) although it was synced: sync again"""
        if status.needs_sync and self._synced and self._pending_push is None:
            print("Sampler restarted: syncing the calibration.")
            self._synced = False
            self._next_sync_try = 0.0

    def _sync_if_due(self):
        if not self._synced and self._pending_push is None and time.monotonic() >= self._next_sync_try:
            self.sync_calibration()

    @Slot()
    def sync_calibration(self):
        """Compare the Nucleo calibration with the RPi copy and write the RPi copy to the Nucleo.
        The write also clears the Nucleo's NEEDS_SYNC flag when the values are already equal."""
        if self._pending_push is not None:
            return
        self._next_sync_try = time.monotonic() + SYNC_RETRY_INTERVAL_S
        try:
            self.sample_extraction.sync_seq()
            nucleo = self.sample_extraction.get_calibration()
        except Exception as e:
            print(f"Failed to read the sampler calibration (retrying in {SYNC_RETRY_INTERVAL_S:.0f} s): {e}")
            return
        if nucleo is None:
            print(f"Failed to read the sampler calibration (retrying in {SYNC_RETRY_INTERVAL_S:.0f} s).")
            return

        master = calibration_store.load()
        if master is None:
            if nucleo.valid:
                # One-time takeover: no RPi copy yet, but the Nucleo has a calibration stored
                if calibration_store.save(nucleo):
                    print(f"No RPi sampler calibration found: took over the Nucleo values ({nucleo.describe()}).")
                master = nucleo
            else:
                print("Sampler is not calibrated: the Nucleo uses its default Waste/A1 positions.")
                master = SamplerCalibrationData()
        elif not master.same_values(nucleo):
            print(f"Sampler calibration differs, writing the RPi copy.\n"
                  f"  Nucleo: {nucleo.describe()}\n  RPi:    {master.describe()}")

        self._push("sync", master)

    def _push(self, kind: str, data: SamplerCalibrationData, target: int = 0):
        """Write calibration data to the Nucleo; the outcome is handled in _poll_calibration"""
        try:
            seq = self.sample_extraction.set_calibration(data)
        except Exception as e:
            print(f"Failed to send the sampler calibration: {e}")
            self._finish_push({"kind": kind, "data": data, "target": target}, False, CalResult.BUSY)
            return
        self._pending_push = {"kind": kind, "data": data, "target": target, "seq": seq,
                              "order": self._track_seq(seq), "deadline": time.monotonic() + CAL_COMMAND_TIMEOUT_S}
        self._start_cal_timer()

    def _verify_push(self, data: SamplerCalibrationData) -> bool:
        """Read the calibration back from the Nucleo and compare it with what was written"""
        try:
            readback = self.sample_extraction.get_calibration()
        except Exception as e:
            print(f"Failed to read back the sampler calibration: {e}")
            return False
        return readback is not None and data.same_values(readback)

    def _finish_push(self, item: dict, ok: bool, result: int):
        """Commit the outcome of a calibration write and report it"""
        kind, data = item["kind"], item["data"]
        if ok and kind == "save" and not calibration_store.save(data):
            # The Nucleo has the new values but the RPi master copy could not be written:
            # sync again, which puts the Nucleo back on the stored RPi copy.
            ok, result = False, CalResult.FLASH_ERROR
            self._synced = False
            self._next_sync_try = 0.0
        if ok:
            self._synced = True

        if kind == "sync":
            if ok:
                message = f"Sampler calibration synced ({data.describe()})."
            else:
                self._next_sync_try = time.monotonic() + SYNC_RETRY_INTERVAL_S
                reason = CalResult(result).name if result in CalResult._value2member_map_ else f"error {result}"
                message = f"Sampler calibration sync failed ({reason}), retrying in {SYNC_RETRY_INTERVAL_S:.0f} s."
            print(message)
            self.calibration_sync_finished.emit(ok, message)
        else:
            self.calibration_saved.emit(item["target"], ok, int(result))

    # ===============================
    # Sampler calibration: calibration window
    # ===============================

    def _track_seq(self, seq: int) -> int:
        """Remember the send order of a calibration command and return it"""
        self._send_order += 1
        self._seq_order[seq] = self._send_order
        return self._send_order

    def _start_cal_timer(self):
        if self._cal_timer is None:
            self._cal_timer = QTimer(self)
            self._cal_timer.setInterval(CAL_POLL_INTERVAL_MS)
            self._cal_timer.timeout.connect(self._poll_calibration)
        if not self._cal_timer.isActive():
            self._cal_timer.start()

    @Slot()
    def begin_calibration(self):
        """The calibration window opened: poll the sampler status for it"""
        self._calibration_active = True
        self._start_cal_timer()
        self._poll_calibration()

    @Slot()
    def end_calibration(self):
        """The calibration window closed; pending commands still finish"""
        self._calibration_active = False

    @Slot()
    def home_sampler(self):
        """Start homing (same command as the startup homing); homing_finished is emitted when done"""
        try:
            self._homing_after_startup()
        except Exception as e:
            print(f"Failed to start homing: {e}")
            self.homing_finished.emit(False)
            return
        self._homing_armed = False
        self._homing_deadline = time.monotonic() + CAL_HOMING_TIMEOUT_S
        self._start_cal_timer()

    @Slot(int, float)
    def jog_axis(self, axis: int, distance_mm: float):
        """Jog one axis by a relative distance; jog_finished is emitted when it stopped or was rejected"""
        try:
            seq = self.sample_extraction.jog(axis, distance_mm)
        except Exception as e:
            print(f"Failed to send the jog command: {e}")
            self.jog_finished.emit(axis, False, int(CalResult.BUSY))
            return
        self._pending_jogs[axis] = {"seq": seq, "order": self._track_seq(seq),
                                    "deadline": time.monotonic() + CAL_COMMAND_TIMEOUT_S, "acked": False}
        self._start_cal_timer()

    @Slot(int)
    def save_calibration(self, target: int):
        """Teach the current position as Waste or A1: update the RPi copy and write it to the Nucleo.
        The RPi copy is only stored once the Nucleo accepted the values; calibration_saved is emitted when done."""
        if self._pending_push is not None:
            self.calibration_saved.emit(target, False, int(CalResult.BUSY))
            return
        status = self._read_motion_status()
        if status is None:
            self.calibration_saved.emit(target, False, int(CalResult.BUSY))
            return
        if not status.homed:
            self.calibration_saved.emit(target, False, int(CalResult.NOT_HOMED))
            return
        if status.is_moving():
            self.calibration_saved.emit(target, False, int(CalResult.BUSY))
            return

        data = calibration_store.load() or SamplerCalibrationData()
        if target == CalTarget.WASTE:
            data.waste_x, data.waste_z = status.x, status.z
            data.valid |= CAL_VALID_WASTE
        elif target == CalTarget.A1:
            data.a1_x, data.a1_y, data.a1_z = status.x, status.y, status.z
            data.valid |= CAL_VALID_A1
        else:
            self.calibration_saved.emit(target, False, int(CalResult.OUT_OF_WORKSPACE))
            return
        self._push("save", data, target)

    def _ack_state(self, ack, item):
        """Return (handled, result). The result is only known if the ACK is for exactly this command."""
        if ack is None:
            return False, None
        ack_seq, result = ack
        if ack_seq == item["seq"]:
            return True, result
        # A newer command was already handled, so this one was handled too (result unknown)
        return self._seq_order.get(ack_seq, 0) > item["order"], None

    @Slot()
    def _poll_calibration(self):
        """Poll status and ACK while the calibration window is open or a calibration command is pending"""
        if (not self._calibration_active and self._homing_deadline is None
                and not self._pending_jogs and self._pending_push is None):
            self._cal_timer.stop()
            return

        now = time.monotonic()
        status = self._read_motion_status()
        try:
            ack = self.sample_extraction.get_ack()
        except Exception:
            ack = None

        if status is not None:
            self.motion_status_updated.emit(copy.copy(status))
            self._check_needs_sync(status)

        # Homing: first seen running (a done flag left over from the last move does not count),
        # then done again (done flag from the telemetry poll) and the Nucleo reports homed and idle
        if self._homing_deadline is not None:
            done = False
            if status is not None:
                done_flag = self.sample_extraction.sample_extraction_telemetry.done_flag
                if status.sampler_busy or not done_flag:
                    self._homing_armed = True
                done = self._homing_armed and done_flag and status.homed and not status.sampler_busy
            if done:
                self._homing_deadline = None
                self.homing_finished.emit(True)
            elif now > self._homing_deadline:
                self._homing_deadline = None
                self.homing_finished.emit(False)

        # Jogs: accepted (ACK) and the axis stopped moving
        for axis in list(self._pending_jogs):
            item = self._pending_jogs[axis]
            handled, result = self._ack_state(ack, item)
            if handled and result is not None and result != CalResult.OK:
                del self._pending_jogs[axis]
                self.jog_finished.emit(axis, False, int(result))
                continue
            item["acked"] = item["acked"] or handled
            if item["acked"] and status is not None and not status.is_axis_busy(axis):
                del self._pending_jogs[axis]
                self.jog_finished.emit(axis, True, int(CalResult.OK))
            elif now > item["deadline"]:
                del self._pending_jogs[axis]
                self.jog_finished.emit(axis, False, int(CalResult.BUSY))

        # Calibration write: wait for the ACK, then check by reading the values back
        if self._pending_push is not None:
            item = self._pending_push
            handled, result = self._ack_state(ack, item)
            if handled:
                self._pending_push = None
                if result is not None and result != CalResult.OK:
                    self._finish_push(item, False, result)
                elif self._verify_push(item["data"]):
                    self._finish_push(item, True, CalResult.OK)
                else:
                    self._finish_push(item, False, CalResult.FLASH_ERROR)
            elif now > item["deadline"]:
                self._pending_push = None
                self._finish_push(item, False, CalResult.BUSY)

        self._sync_if_due()
