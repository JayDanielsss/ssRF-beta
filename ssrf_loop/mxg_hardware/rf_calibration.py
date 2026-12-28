"""MXG FM/AM calibration defaults for card-driven modulation (see run_power_profile.py)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

_PKG = Path(__file__).resolve().parent
_DEFAULT_JSON = _PKG / 'rf_calibration_defaults.json'


@dataclass
class Calibration:
    fm_offset_khz: float = 0.0
    fm_gain: float = 1.0
    am_delay_us: float = 0.0
    fm_offset_from: str = 'default'
    # dB below the MXG level at each AM volt (lab MXG, 7 Dec)
    am_curve_v: list = field(default_factory=lambda: [-0.5, -0.35, -0.25, -0.16, -0.08, 0.0])
    am_curve_db: list = field(default_factory=lambda: [-18.65, -12.88, -9.09, -5.84, -2.65, 0.0])
    am_dyn: dict | None = None  # step correction: {'times_us': [...], 'steps': [(delta_db, [dB, ...]), ...]}


@dataclass
class Setup:
    fm_volts_at_edge: float = 1.0
    am_volts_max: float = 1.0
    am_depth_db: float = 10.0
    center_mhz: float = 32.59
    span_khz: float = 500.0
    rate_hz: float = 100_000.0
    max_dbm: float = -5.0
    mxg_address: str = 'TCPIP0::127.0.0.1::inst0::INSTR'
    tcp_port: int = 5025  # tcp_server.py's port (ssRF-beta's TCP mode: 127.0.0.1:<port>)
    ni_ao_fm: str = 'Dev1/ao0'
    ni_ao_am: str = 'Dev1/ao1'
    fm_input: str = 'EXT2'
    am_input: str = 'EXT1'
    fm_khz_per_volt: float = 1000.0
    dark_am_v: float = -1.0
    dark_fm_khz: float = 700.0
    lead_us: float = 1000.0
    lead_dark_us: float = 50.0
    card_ms: float = 10.0
    idle_off_s: float = 60.0  # RF dark between profiles; fully off after this long without one
    khz_per_r: float = 61.655  # ssRF-beta's R axis: f = center_mhz + R x khz_per_r
    mw_per_u: float = 1.0  # ssRF-beta's power U -> mW at the MXG output (uncalibrated)
    min_db: float = -17.0  # bins further below the strongest are left out (the AM reaches about -18.6 dB)


def load_calibration(path: Path | None = None, data_dir: Path | None = None):
    """The measured files named in the JSON are read from data_dir (default: the JSON's folder)."""
    path = _DEFAULT_JSON if path is None else Path(path)
    data_dir = path.parent if data_dir is None else Path(data_dir)
    setup = Setup()
    cal = Calibration()
    if path.is_file():
        raw = json.loads(path.read_text(encoding='utf-8'))
        for key, value in raw.get('setup', {}).items():
            if hasattr(setup, key):
                setattr(setup, key, value)
        for key, value in raw.get('calibration', {}).items():
            if hasattr(cal, key):
                setattr(cal, key, value)
        offset_file = raw.get('fm_offset_json')
        if offset_file:
            off_path = data_dir / offset_file
            if off_path.is_file():
                cal.fm_offset_khz = float(json.loads(off_path.read_text())['fm_offset_khz'])
                cal.fm_offset_from = str(off_path)
        am_file = raw.get('am_cal_json')
        if am_file and (data_dir / am_file).is_file():
            am = json.loads((data_dir / am_file).read_text())
            cal.am_curve_v = [float(v) for v in am['am_curve_v']]
            cal.am_curve_db = [float(v) for v in am['am_curve_db']]
        dyn_file = raw.get('am_dyn_json')
        if dyn_file and (data_dir / dyn_file).is_file():
            dyn = json.loads((data_dir / dyn_file).read_text())
            steps = sorted((float(s['delta_db']), [float(v) for v in s['dynamic_db']]) for s in dyn['steps'])
            cal.am_dyn = {'times_us': [float(t) for t in dyn['times_us']], 'steps': steps}
    return setup, cal

def load_scope_settings(path: Path | None = None):
    """The scope check's settings (scope_settings.json): address, monitor port, cable loss, trigger, search window."""
    return json.loads((_PKG / 'scope_settings.json' if path is None else Path(path)).read_text(encoding='utf-8'))


def save_fm_offset(offset_khz, how):
    """A measured FM offset to the fm_offset.json that load_calibration reads."""
    from datetime import datetime
    name = json.loads(_DEFAULT_JSON.read_text(encoding='utf-8')).get('fm_offset_json') or 'fm_offset.json'
    (_PKG / name).write_text(json.dumps({'fm_offset_khz': round(float(offset_khz), 2),
                                         'measured': datetime.now().isoformat(timespec='seconds'), 'how': how}, indent=1))
