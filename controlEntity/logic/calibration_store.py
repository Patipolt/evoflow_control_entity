"""
Master copy of the sampler calibration (Waste and A1 positions).

The RPi owns the calibration: this JSON file is the master copy. The Nucleo flash is only a
cache, so the sampler can still run on its own; SampleExtractionWorker writes this copy to the
Nucleo after every Nucleo boot (CAL_STATUS_NEEDS_SYNC) and whenever a position is taught.
The file lives in the user's home folder because config/settings.ini is read-only inside a
PyInstaller bundle. The previous version is kept next to it as a .bak file.

Project: EvoFlow Innosuisse
"""

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

from evoflow.device.sample_extraction import SamplerCalibrationData

CALIBRATION_PATH = Path.home() / ".evoflow" / "sampler_calibration.json"
CALIBRATION_FILE_VERSION = 1


def load() -> Optional[SamplerCalibrationData]:
    """Return the stored calibration, or None if there is no usable file"""
    try:
        with open(CALIBRATION_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("version") != CALIBRATION_FILE_VERSION:
            return None
        return SamplerCalibrationData.from_dict(data)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save(calibration: SamplerCalibrationData) -> bool:
    """Write the calibration in one step (temp file + rename); returns False if it could not be written"""
    data = calibration.to_dict()
    data["version"] = CALIBRATION_FILE_VERSION
    data["timestamp"] = datetime.now().isoformat(timespec="seconds")
    try:
        CALIBRATION_PATH.parent.mkdir(parents=True, exist_ok=True)
        if CALIBRATION_PATH.exists():
            shutil.copy2(CALIBRATION_PATH, CALIBRATION_PATH.with_suffix(".bak"))
        tmp_path = CALIBRATION_PATH.with_suffix(".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        tmp_path.replace(CALIBRATION_PATH)
        return True
    except OSError as e:
        print(f"Failed to write the sampler calibration: {e}")
        return False
