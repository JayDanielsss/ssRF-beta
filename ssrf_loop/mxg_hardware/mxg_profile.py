"""Convert a frequency / power table into FM+AM drive (same role as rf_profile in run_power_profile)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np


class DriveError(ValueError):
    pass


@dataclass
class ProfileRow:
    freq_mhz: float
    power_dbm: float
    time_weight: float = 1.0


@dataclass
class BinTiming:
    bin_us: float | None = None
    pass_us: float | None = None
    step_us: float = 0.0  # 0: a bin is its dwell (the card has no separate step)
    reverse: bool = False
    keep_average: bool = False


@dataclass
class DriveBin:
    freq_mhz: float
    power_dbm: float
    fm_v: float
    am_v: float
    dwell_us: float


@dataclass
class DrivePlan:
    bins: list[DriveBin]
    cw_dbm: float
    notes: list[str] = field(default_factory=list)


def read_profile(path):
    """CSV freq_mhz, power_dbm (or power_mw, if the header says so), optional time_weight."""
    rows, in_mw = [], False
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = [p.strip() for p in line.split(',')]
        if len(parts) < 2:
            parts = line.split()
        if not rows and parts[0][:1].isalpha():  # the header
            in_mw = 'mw' in parts[1].lower()
            continue
        freq = float(parts[0])
        pwr = 10 * math.log10(float(parts[1])) if in_mw else float(parts[1])
        wt = float(parts[2]) if len(parts) > 2 else 1.0
        rows.append(ProfileRow(freq, pwr, wt))
    if not rows:
        raise DriveError(f'no profile rows in {path}')
    return rows


def program_arrays_to_profile(freq, powers, u_max, setup):
    """ssRF-beta's program -> rows: R -> MHz (center + R x khz_per_r), U -> mW (mw_per_u) -> dBm. Left out: 0 power,
    above max_dbm, more than min_db below the strongest bin. u_max is not used (the power cut is done before)."""
    mhz = float(setup.center_mhz) + np.asarray(freq, float) * float(setup.khz_per_r) / 1e3
    mw = np.asarray(powers, float) * float(setup.mw_per_u)
    keep = mw > 0
    dbm = np.full(mw.shape, -np.inf)
    dbm[keep] = 10 * np.log10(mw[keep])
    keep &= dbm <= float(setup.max_dbm) + 1e-9
    if not keep.any():
        raise DriveError(f'no bin above 0 mW and at most {setup.max_dbm:g} dBm')
    keep &= dbm >= dbm[keep].max() + float(setup.min_db) - 1e-9
    return [ProfileRow(float(f), float(p)) for f, p in zip(mhz[keep], dbm[keep])]


def profile_to_drive(rows, timing, setup, cal, level_dbm=None):
    """level_dbm: the MXG level (AM 0 V); default the strongest bin, at most max_dbm."""
    rows = list(rows)
    if timing.reverse:
        rows = list(reversed(rows))
    weights = np.asarray([max(float(r.time_weight), 1e-9) for r in rows], float)
    if timing.pass_us is not None:
        total = float(timing.pass_us)
        share = total * weights / weights.sum()
        dwell_us = share - float(timing.step_us)
        if np.any(dwell_us <= 0):
            raise DriveError('pass_us too small for step_us and time weights')
    else:
        bin_us = float(timing.bin_us) if timing.bin_us is not None else None
        if bin_us is None or bin_us <= 0:
            if len(rows) < 2:
                bin_us = 50.0
            else:
                spacing = abs(rows[1].freq_mhz - rows[0].freq_mhz)
                bin_us = 1 / max(spacing, 1e-6)  # 1 / spacing: MHz -> us
        dwell_us = np.full(len(rows), bin_us, float)
    notes = []
    if timing.keep_average and timing.pass_us is not None:
        notes.append('keep_average: level scaling not applied in this minimal drive')
    peak_dbm = min(float(setup.max_dbm), max(r.power_dbm for r in rows)) if level_dbm is None else float(level_dbm)
    freq = np.array([r.freq_mhz for r in rows], float)
    fm_v = (freq - float(setup.center_mhz)) * 1e3 / _khz_per_volt(setup, cal)
    if np.any(np.abs(fm_v) > 1.0 + 1e-9):
        raise DriveError(f'a bin is outside {setup.center_mhz:g} MHz +/- {_khz_per_volt(setup, cal):g} kHz (FM 1 V)')
    below = np.minimum(np.array([r.power_dbm for r in rows], float) - peak_dbm, 0.0)
    if below.min() < cal.am_curve_db[0] - 0.5:
        raise DriveError(f'a bin is {-below.min():.1f} dB below the level: the AM reaches {-cal.am_curve_db[0]:.2f} dB')
    am_v = np.interp(below, cal.am_curve_db, cal.am_curve_v)
    bins = [DriveBin(r.freq_mhz, r.power_dbm, float(f), float(a), float(d))
            for r, f, a, d in zip(rows, fm_v, am_v, dwell_us)]
    return DrivePlan(bins=bins, cw_dbm=peak_dbm, notes=notes)


def choose_level(rows, setup, cal, current=None):
    """MXG level: the strongest bin (at most max_dbm), or the current level if every bin still fits under it
    (no level change: about 5 ms saved)."""
    powers = [r.power_dbm for r in rows]
    level = round(min(float(setup.max_dbm), max(powers)), 2)
    if current is not None and current <= float(setup.max_dbm) and level <= current + 0.005 \
            and min(powers) >= current + cal.am_curve_db[0] + 0.5:
        return current
    return level


def build_waveforms(drive, cal, setup):
    """FM and AM volts per card sample for one pass."""
    if not drive.bins:
        raise DriveError('empty drive plan')
    rate = float(setup.rate_hz)
    counts = np.array([max(1, math.ceil(b.dwell_us * 1e-6 * rate - 1e-9)) for b in drive.bins])
    fm = np.repeat([b.fm_v for b in drive.bins], counts)
    if cal.am_dyn is not None and len(drive.bins) > 1:
        am = _corrected_am(drive, cal, counts, rate)
    else:
        am = np.repeat([b.am_v for b in drive.bins], counts)
    delay = round(float(cal.am_delay_us) * 1e-6 * rate)
    return fm, (np.roll(am, delay) if delay else am)


def one_run(fm, am, setup, cal, lead_us):
    """The pass with the AM dark before it (lead) and after it (one sample, FM parked): a 2 x n card array."""
    lead = round(lead_us * 1e-6 * float(setup.rate_hz))
    dark_fm = float(np.clip(setup.dark_fm_khz / _khz_per_volt(setup, cal), -1.0, 1.0))
    fm_all = np.concatenate([np.full(lead, fm[0]), fm, [dark_fm]])
    am_all = np.concatenate([np.full(lead, setup.dark_am_v), am, [setup.dark_am_v]])
    return np.ascontiguousarray(np.vstack([fm_all, am_all]), dtype=np.float64)


def _khz_per_volt(setup, cal):
    return float(setup.fm_khz_per_volt) * float(cal.fm_gain)


def _corrected_am(drive, cal, counts, rate):
    """AM volts with the measured error after each level step taken out (the step into bin 0 comes from the last)."""
    below = np.minimum(np.array([b.power_dbm for b in drive.bins]) - drive.cw_dbm, 0.0)
    tables = {}  # samples per bin -> the measured step errors on those samples
    out = []
    for k, n in enumerate(counts):
        if n not in tables:
            tables[n] = _step_table(cal.am_dyn, n, rate)
        out.append(below[k] - _step_error(tables[n], below[k] - below[k - 1], n))
    want = np.clip(np.concatenate(out), cal.am_curve_db[0], 0.0)
    return np.interp(want, cal.am_curve_db, cal.am_curve_v)


def _step_table(dyn, n, rate):
    """Per sign of step: the measured step sizes (rising) and their errors in dB at each of a bin's n samples."""
    u_us = (np.arange(n) + 0.5) / rate * 1e6
    table = {}
    for sign in (1.0, -1.0):
        steps = sorted((abs(d), np.nan_to_num(np.asarray(v, float))) for d, v in dyn['steps'] if np.sign(d) == sign)
        if steps:
            rows = [np.interp(u_us, dyn['times_us'], v, left=v[0], right=v[-1]) for _, v in steps]
            table[sign] = (np.array([m for m, _ in steps]), np.array(rows))
    return table


def _step_error(table, delta_db, n):
    """dB the RF is off by after a step of delta_db: interpolated between the measured steps of the same sign."""
    if delta_db == 0 or np.sign(delta_db) not in table:
        return np.zeros(n)
    mags, rows = table[np.sign(delta_db)]
    m = abs(delta_db)
    if m <= mags[0]:
        return rows[0] * (m / mags[0])
    if m >= mags[-1]:
        return rows[-1] * (m / mags[-1])
    j = int(np.searchsorted(mags, m))
    w = (m - mags[j - 1]) / (mags[j] - mags[j - 1])
    return (1 - w) * rows[j - 1] + w * rows[j]


def print_drive_table(drive):
    for i, b in enumerate(drive.bins):
        print(
            f'{i:4d}  {b.freq_mhz:10.5f} MHz  {b.power_dbm:6.2f} dBm  '
            f'FM {b.fm_v:+.3f} V  AM {b.am_v:.3f} V  {b.dwell_us:.1f} us')