#!/usr/bin/env python3
"""The driven RF as the scope sees it, bin by bin: power and frequency, asked against measured. For scope_view.py.

A program of its own (the oscilloscope window starts it), apart from the generator, so it never delays it.
Tektronix over LAN, RF OUT on CH1 at 50 ohm. It works for both generators: each bin's power comes from a sine fitted at the bin's own frequency,
looked for within SCOPE_SEARCH_KHZ of the asked one. The scope keeps 10000 points, so it samples far below the RF
(32.68 or 213 MHz): the asked frequency says which mirror image is the real one (undersampling). Where the bins are
too short for that, the power is read as RMS and the frequency is not given. A bin at a multiple of half the
sample rate (round frequencies such as 213.0 MHz can be) is sampled in step with the RF: it is shown as not
measurable, never as a wrong number.

    python scope.py --address TCPIP::<scope>::INSTR     # as scope_view.py starts it
    python scope.py --dry-run                           # no scope: records made up from each profile, for testing

In (stdin, one JSON per line):  {"cmd": "profile", ...}  a profile driven (the engine's entry; a one pass's comes
                                                         after its FINISHED, so it may follow the record by HOLD_S)
                                {"cmd": "prepare", ...}  set up and arm for this profile, then say ARMED <n>
                                {"cmd": "method", "value": "fit" | "fft"}  how each bin is read from now on
Out (stdout):  DATA {json} per measured profile; ARMED each time it waits for a trigger; other lines are messages. Closing stdin stops it.
"""
import argparse
import json
import queue
import sys
import threading
import time
from collections import deque

import numpy as np
try:
    import scipy.fft as FFT  # as the lab's spectrum script
except ImportError:  # the same numbers
    import numpy.fft as FFT

POINTS = 10000
EDGE_FRACTION = 0.75  # a frequency fit further than this part of the search from the asked one is not trusted
DIVS = [m * 10.0 ** e for e in range(-6, 1) for m in (1, 2, 4)]  # s per division, 10 divisions
VOLTS_DIV = (0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0)
MIRROR_HZ = 15e3  # a bin this close to a multiple of half the sample rate cannot be told from its mirror
REARM_S = 0.5  # s after a profile with another setup: if the scope has not triggered, it is set up anew
MIN_FIT = 0.5  # a record that fits a profile less than this (0 to 1) is not shown
KEEP_S = 5.0  # profiles this old cannot belong to a record any more
HOLD_S = 0.3  # a one pass's profile comes after its FINISHED, so after the scope has its record: wait this long for it
CHANGE_S = 0.03  # continuous: a record armed less than this after a profile was sent may hold the old and new one


def peak_volts(dbm):
    """Peak volts of a sine of dbm into 50 ohm."""
    return np.sqrt(2 * 50 * 1e-3 * 10 ** (np.asarray(dbm, float) / 10))


def dbm_of(peak_v):
    return 10 * np.log10(np.maximum(np.asarray(peak_v, float), 1e-9) ** 2 / 100 * 1e3)


def layout(p):
    """(starts, ends) of the bins in s from the pass start."""
    ends = np.cumsum(p["bin_s"])
    return np.concatenate([[0.0], ends[:-1]]), ends


def on_edge(f, fs):
    """Too close to a multiple of half the sample rate: its mirror image cannot be told apart."""
    zone = np.floor(f / (fs / 2)) * fs / 2
    return min(f - zone, zone + fs / 2 - f) < min(MIRROR_HZ, fs / 40)


def readable(p, fs):
    """How many of the profile's bins a record at fs can read: not on a mirror edge, and 1.5 turns or more of the
    seen sine and of its distance to half the sample rate in each bin's window (as measure() requires)."""
    n = 0
    for f, b in zip(np.asarray(p["freq_mhz"]) * 1e6, p["bin_s"]):
        span = 0.95 * b - p.get("settle_s", 0.0)
        seen = abs(f - round(f / fs) * fs)
        n += (not on_edge(f, fs)) and seen * span >= 1.5 and (fs / 2 - seen) * span >= 1.5 and span * fs >= 8
    return n


def trigger_sure_s(p):
    """When the trigger has surely fired, from the pass start: the end of the first bin at least 3 dB above the
    trigger level (set trigger_db below the MXG level). None: no such bin, or a profile without levels."""
    if "dbm" not in p or "level_dbm" not in p:
        return None
    want = p["level_dbm"] + p.get("trigger_db", -12.0) + 3.0
    for end, d in zip(np.cumsum(p["bin_s"]), p["dbm"]):
        if d >= want:
            return float(end)
    return None


def plan(p):
    """Scope settings for a profile: (s per div, trigger position %, volts per div, trigger volts)."""
    pass_s = float(np.sum(p["bin_s"]))
    margin = max(100e-6, 0.1 * pass_s)
    if p.get("repeat"):  # continuous: any two passes in a row hold one whole pass
        before, after = pass_s + margin, pass_s + margin
    else:
        sure = trigger_sure_s(p)  # the trigger comes at the first bin well above its level, not later
        before = min(p["reach_s"], pass_s if sure is None else sure) + margin
        after = p["reach_s"] + margin  # ... or early (the SMB100B's RF goes on before its list starts)
    fitting = [d for d in DIVS if 10 * d >= before + after] or DIVS[-1:]
    # of the three shortest that fit, the one that leaves the most bins measurable (the shortest of equals)
    div = max(fitting[:3], key=lambda d: (readable(p, POINTS / (10 * d)), -d))
    position = min(90.0, max(5.0, 100 * before / (10 * div)))
    top = float(peak_volts(p["level_dbm"]))  # the full level, as ssrf-loop: room above what the scope reads
    vdiv = next((v for v in VOLTS_DIV if 3.8 * v >= top), VOLTS_DIV[-1])
    trig = float(peak_volts(p["level_dbm"] - p["loss_db"] + p["trigger_db"]))
    return div, position, vdiv, trig


# ---- measuring
def tone(t, v, f):
    """Complex amplitude of a sine of f Hz in v (offset fitted too)."""
    w = 2 * np.pi * f * t
    a, b, _ = np.linalg.lstsq(np.column_stack([np.cos(w), np.sin(w), np.ones_like(w)]), v, rcond=None)[0]
    return a - 1j * b


def fit_power(t, v, f):
    w = 2 * np.pi * f * t
    m = np.column_stack([np.cos(w), np.sin(w)])
    return float(((m @ np.linalg.lstsq(m, v, rcond=None)[0]) ** 2).sum())


def find_tone(t, v, lo, hi):
    """(peak volts, Hz) of the strongest sine between lo and hi."""
    v = v - v.mean()
    step = 1 / (4 * (t[-1] - t[0]))
    grid = np.arange(lo, hi + step, step)
    best = grid[np.argmax(np.abs(np.exp(-2j * np.pi * np.outer(grid, t)) @ (v * np.hanning(len(v)))))]
    for _ in range(5):
        step /= 3
        near = np.clip(best + step * np.arange(-3, 4), lo, hi)
        best = max(near, key=lambda f: fit_power(t, v, f))
    return abs(tone(t, v, best)), float(best)


def fft_tone(t, v, lo, hi):
    """(peak volts, Hz) of the strongest FFT line between lo and hi (Hz, one Nyquist zone), computed the way the
    lab's spectrum script does (scipy.fft): centred, Hann window, rfft, amplitude / window sum, doubled except DC
    (the Nyquist line halved back), the peak read off its line (no correction for a tone between two lines), its
    frequency from a parabola through the peak and its neighbours. Only addition: the record is undersampled, so
    lo..hi is folded to where the scope sees it, and the peak's frequency unfolded back to the real RF."""
    x_incr = t[1] - t[0]
    sample_rate = 1.0 / x_incr
    n = v.size
    centered = v - np.mean(v)
    window = np.hanning(n)
    spectrum = FFT.rfft(centered * window)
    freqs = FFT.rfftfreq(n, d=x_incr)
    amplitude = np.abs(spectrum) / np.sum(window)
    amplitude[1:] *= 2.0
    if n % 2 == 0:
        amplitude[-1] *= 0.5
    zone = np.floor(lo / (sample_rate / 2))
    base = zone * sample_rate / 2
    if zone % 2 == 0:  # real Hz <-> what the scope sees
        fold, unfold = (lambda f: f - base), (lambda g: base + g)
    else:
        fold, unfold = (lambda f: base + sample_rate / 2 - f), (lambda g: base + sample_rate / 2 - g)
    a_lo, a_hi = sorted((fold(lo), fold(hi)))
    idx = np.flatnonzero((freqs >= a_lo) & (freqs <= a_hi) & (freqs > 0))
    if not len(idx):
        idx = np.array([max(1, int(np.argmin(np.abs(freqs - (a_lo + a_hi) / 2))))])
    fft_peak = int(idx[np.argmax(amplitude[idx])])
    if 0 < fft_peak < amplitude.size - 1:
        alpha, beta, gamma = amplitude[fft_peak - 1], amplitude[fft_peak], amplitude[fft_peak + 1]
        denom = alpha - 2.0 * beta + gamma
        fft_delta = 0.5 * (alpha - gamma) / denom if denom != 0.0 else 0.0
    else:
        fft_delta = 0.0
    return float(amplitude[fft_peak]), float(unfold((fft_peak + fft_delta) * sample_rate / n))


def smooth(x, n):
    n = max(1, int(n))
    c = np.concatenate([[0.0], np.cumsum(x)])
    out = (c[n:] - c[:-n]) / n
    pad = len(x) - len(out)
    return np.concatenate([np.full(pad // 2, out[0]), out, np.full(pad - pad // 2, out[-1])])


def align(t, v, p):
    """(pass start in record time, fit 0 to 1): the asked power over time slid along the measured v^2."""
    dt = t[1] - t[0]
    starts, ends = layout(p)
    power = smooth(v ** 2, max(1, min(np.min(p["bin_s"]) / 4, 4e-6) / dt))
    n = max(2, int(round(ends[-1] / dt)))
    k = np.clip(np.searchsorted(ends, (np.arange(n) + 0.5) * dt), 0, len(ends) - 1)
    asked = 10 ** (np.asarray(p["dbm"]) / 10)[k]
    pad = max(1, n // 10)  # what comes before and after belongs to the shape too: dark, or (SMB100B) RF already
    if p.get("repeat"):  # continuous: the passes before and after are the same pass
        x = np.concatenate([asked[-pad:], asked, asked[:pad]])
    else:
        before = asked[0] if p.get("rf_on_first") else 0.0  # on at the first bin's level before the list starts
        x = np.concatenate([np.full(pad, before), asked, np.zeros(pad)])
    x = x - x.mean()
    if len(x) >= len(power):
        return None, 0.0
    size = 1 << int(np.ceil(np.log2(len(power) + len(x))))
    score = np.fft.irfft(np.fft.rfft(power, size) * np.conj(np.fft.rfft(x, size)), size)[:len(power) - len(x) + 1]
    first = t[0] + pad * dt + np.arange(len(score)) * dt  # pass start for each slide
    ok = np.ones(len(first), bool) if p.get("repeat") else np.abs(first) <= p["reach_s"] + 2 * dt
    if not ok.any():
        return None, 0.0
    j = int(np.flatnonzero(ok)[np.argmax(score[ok])])
    seg = power[j:j + len(x)]
    fit = float(np.corrcoef(seg, x)[0, 1]) if seg.std() > 0 else 0.0
    return float(first[j]), fit


def refine(t, v, p, start, reach=4):
    """Continuous: the power alone can line the pass up a whole number of bins off (an undersampled RF makes v^2
    noisy). Of the starts a whole number of bins either side, the one where each bin's settled part holds the most
    of a sine at that bin's asked frequency is the right one: a wrong one puts every window on another frequency."""
    starts, ends = layout(p)
    bin_s = float(np.median(np.diff(np.concatenate([[0.0], ends]))))
    asked_hz = np.asarray(p["freq_mhz"]) * 1e6
    fs = 1 / (t[1] - t[0])
    window = (1 - 0.05) * bin_s - p["settle_s"]
    # a bin the scope sees at almost 0 Hz (near its mirror frequency) cannot be told from the DC: left out
    usable = [not on_edge(f, fs) and abs(f - round(f / fs) * fs) * window >= 2 for f in asked_hz]
    best, best_score = start, -1.0
    for j in range(-reach, reach + 1):
        s0 = start + j * bin_s
        score = 0.0
        for f, a, e, ok in zip(asked_hz, starts + s0, ends + s0, usable):
            m = (t >= a + p["settle_s"]) & (t < e - 0.05 * (e - a))
            if ok and m.sum() >= 8:
                score += abs(tone(t[m], v[m], f)) ** 2
        if score > best_score:
            best, best_score = s0, score
    return best


def measure(t, v, p, start, method="fit"):
    """Bins asked against measured; start = pass start in record time. method: "fit" (a sine fitted at each bin's
    frequency) or "fft" (each bin's slice through an FFT, its peak line read, as a spectrum analysis does)."""
    fs = 1 / (t[1] - t[0])
    starts, ends = layout(p)
    starts, ends = starts + start, ends + start
    asked_hz = np.asarray(p["freq_mhz"]) * 1e6
    search = p["search_khz"] * 1e3
    mirror = min(MIRROR_HZ, fs / 40)
    got_dbm, got_hz, why = [], [], []  # why: per bin, the reason it has no value (None: measured)
    for f, s0, e0 in zip(asked_hz, starts, ends):
        m = (t >= s0 + p["settle_s"]) & (t < e0 - 0.05 * (e0 - s0))
        if m.sum() < 8:
            got_dbm.append(np.nan)
            got_hz.append(np.nan)
            why.append(f"{int(m.sum())} points in its window (8 needed)" if s0 >= t[0] and e0 <= t[-1]
                       else "outside the record")
            continue
        zone = np.floor(f / (fs / 2)) * fs / 2
        lo, hi = max(f - search, zone + mirror), min(f + search, zone + fs / 2 - mirror)
        seen_hz = abs(f - round(f / fs) * fs)  # what the scope sees of it
        span = t[m][-1] - t[m][0]
        if seen_hz * span < 1.5:  # under 1.5 cycles in the window: no sine to fit (it read low)
            got_dbm.append(np.nan)
            got_hz.append(np.nan)
            why.append(f"under 1.5 turns of the seen sine ({seen_hz / 1e3:.0f} kHz in {span * 1e6:.1f} us)")
        elif (fs / 2 - seen_hz) * span < 1.5:  # near half the sample rate the samples beat as slowly as that: the same
            got_dbm.append(np.nan)  # blind spot as near 0 Hz (it read up to 9 dB off in a simulation)
            got_hz.append(np.nan)
            why.append(f"too close to half the sample rate ({(fs / 2 - seen_hz) / 1e3:.0f} kHz from it in {span * 1e6:.1f} us)")
        elif hi - lo > 0.1 * search and not on_edge(f, fs):  # the frequency can be told from its mirror
            a, g = fft_tone(t[m], v[m], lo, hi) if method == "fft" else find_tone(t[m], v[m], lo, hi)
            if abs(g - f) > EDGE_FRACTION * search:  # at the end of the search: the bin's own tone was not found
                got_dbm.append(np.nan)
                got_hz.append(np.nan)
                why.append(f"frequency found at the search limit ({(g - f) / 1e3:+.1f} kHz of +/- {search / 1e3:g})")
            else:
                got_dbm.append(float(dbm_of(a)))
                got_hz.append(g)
                why.append(None)
        elif on_edge(f, fs):  # sampled in step with the RF: neither power nor frequency can be read
            got_dbm.append(np.nan)
            got_hz.append(np.nan)
            why.append("on a mirror edge (sampled in step with the RF)")
        else:  # the power only: RMS
            why.append(None)
            got_dbm.append(float(10 * np.log10(max(np.mean((v[m] - v[m].mean()) ** 2), 1e-18) / 50 * 1e3)))
            got_hz.append(np.nan)
    got_dbm = np.array(got_dbm) + p["loss_db"]
    got_hz = np.array(got_hz)
    # the level over time, for the screen: v^2 averaged over about a tenth of a bin
    window = (t > starts[0] - 0.15 * (ends[-1] - starts[0])) & (t < ends[-1] + 0.15 * (ends[-1] - starts[0]))
    env = smooth(v ** 2, max(1, 0.1 * np.min(p["bin_s"]) * fs))
    idx = np.flatnonzero(window)
    idx = idx[::max(1, len(idx) // 800)]
    level = 10 * np.log10(np.maximum(2 * env[idx], 1e-12) / 100 * 1e3) + p["loss_db"]
    return {
        "n": p["n"], "source": p.get("source", ""), "fs_hz": fs, "generator": p.get("generator", ""), "why": why,
        "pass_start_us": round(float(start) * 1e6, 2), "record_us": [round(float(t[0]) * 1e6, 1), round(float(t[-1]) * 1e6, 1)],
        "loss_db": p.get("loss_db", 0.0), "repeat": bool(p.get("repeat")), "method": method,
        "freq_mhz": [round(float(x), 6) for x in asked_hz / 1e6], "dbm": [round(float(x), 3) for x in p["dbm"]],
        "got_mhz": [None if np.isnan(x) else round(float(x) / 1e6, 6) for x in got_hz],
        "got_dbm": [None if np.isnan(x) else round(float(x), 3) for x in got_dbm],
        "err_db": [None if np.isnan(g) else round(float(g - a), 3) for g, a in zip(got_dbm, p["dbm"])],
        "err_khz": [None if np.isnan(g) else round(float(g - a) / 1e3, 3) for g, a in zip(got_hz, asked_hz)],
        "start_us": [round(float(x), 2) for x in (starts - start) * 1e6],
        "end_us": [round(float(x), 2) for x in (ends - start) * 1e6],
        "t_us": [round(float(x), 2) for x in (t[idx] - start) * 1e6],
        "level_dbm": [round(float(x), 2) for x in level],
    }


# ---- the scope
class ScopeTrouble(Exception):
    """A scope command failed."""


class Scope:
    """Tektronix over VISA: one record of CH1 around the RF rise (from ssrf-loop's tools/scope_read.py)."""

    def __init__(self, address):
        import pyvisa
        self.dev = pyvisa.ResourceManager().open_resource(address)
        self.dev.timeout = 8000  # ms; a record (20 kB) takes about 1-2 s on a TDS3000's network port
        # a record cut off when the last session closed leaves 410/420 (query interrupted) in the scope: drop them
        self.dev.clear()
        self.dev.write("*CLS")
        for cmd in ("HEADER OFF", "SELECT:CH1 ON", "CH1:BANDWIDTH FULL", "CH1:COUPLING DC", "ACQUIRE:MODE SAMPLE",
                    f"HORIZONTAL:RECORDLENGTH {POINTS}", "DATA:ENCDG RIBINARY", "DATA:WIDTH 2", "DATA:START 1",
                    f"DATA:STOP {POINTS}", "DATA:SOURCE CH1", "HORIZONTAL:DELAY:STATE OFF", "TRIGGER:B:STATE OFF",
                    "TRIGGER:A:TYPE EDGE", "TRIGGER:A:EDGE:SOURCE CH1", "TRIGGER:A:EDGE:COUPLING DC",
                    "TRIGGER:A:EDGE:SLOPE RISE", "TRIGGER:A:MODE NORMAL", "TRIGGER:A:HOLDOFF:VALUE 250E-9"):
            self.dev.write(cmd)
        self.name = self.dev.query("*IDN?").strip()
        self.setup = None
        self.readback = {}  # what the scope says it set, at the last configure()
        trouble = self.errors()
        if trouble:
            print(f"scope reported an error while opening: {trouble}", flush=True)
        points = int(float(self.dev.query("HORIZONTAL:RECORDLENGTH?")))
        if points != POINTS:
            print(f"scope keeps {points} points, not {POINTS}", flush=True)

    def errors(self):
        """The scope's error messages since the last call ("" if none): *ESR? bits 2-5 (query, device, execution,
        command error), then ALLEV? for the messages. Reading both clears them."""
        if not int(float(self.dev.query("*ESR?"))) & 0x3C:
            return ""
        return self.dev.query("ALLEV?").strip()

    def configure(self, setup):
        if setup == self.setup:
            return
        div, position, vdiv, trig = setup
        for cmd in (f"CH1:SCALE {vdiv:g}", f"HORIZONTAL:SCALE {div:.1E}", f"HORIZONTAL:TRIGGER:POSITION {position:.1f}",
                    f"TRIGGER:A:LEVEL {trig:.4f}"):
            self.dev.write(cmd)
        time.sleep(0.3)
        # read back what the scope set (it rounds to its own steps) and any error it reported
        asked = {"CH1:SCALE": vdiv, "HORIZONTAL:SCALE": div, "HORIZONTAL:TRIGGER:POSITION": position,
                 "TRIGGER:A:LEVEL": trig}
        self.readback = {q: float(self.dev.query(f"{q}?")) for q in asked}
        room = {"CH1:SCALE": 0.02 * vdiv, "HORIZONTAL:SCALE": 0.02 * div, "HORIZONTAL:TRIGGER:POSITION": 1.0,
                "TRIGGER:A:LEVEL": 0.05 * vdiv}  # the trigger level moves in steps of a fraction of a division
        for q, want in asked.items():
            if abs(self.readback[q] - want) > room[q]:
                print(f"scope set {q} to {self.readback[q]:g}, asked {want:g}", flush=True)
        trouble = self.errors()
        if trouble:
            print(f"scope reported an error after setting it up: {trouble}", flush=True)
        self.setup = setup

    def arm(self):
        """Start one acquisition. Ready to trigger, or already triggered (RF on continuously triggers it at once,
        so the scope may never show READY): both are fine."""
        self.dev.write("ACQUIRE:STOPAFTER SEQUENCE")
        self.dev.write("ACQUIRE:STATE RUN")
        end = time.monotonic() + 5
        while True:
            # ARMED: acquiring what comes before the trigger (at slow scales that alone takes seconds): started too
            if self.dev.query("TRIGGER:STATE?").strip().upper().startswith(("ARM", "REA", "TRIG", "SAV")) or self.done():
                return
            if time.monotonic() > end:
                raise RuntimeError("the scope did not start an acquisition (TRIGGER:STATE? "
                                   f"{self.dev.query('TRIGGER:STATE?').strip()})")
            time.sleep(0.02)

    def done(self):
        return self.dev.query("ACQUIRE:STATE?").strip() == "0"

    def force(self):
        """Continuous drive: nothing falls to dark, so there may be no edge to trigger on."""
        self.dev.write("TRIGGER FORCE")

    def record(self):
        """(s from the trigger, volts, clipped) of CH1."""
        dt, mult, off, zero, x0, pt = (float(self.dev.query(f"WFMPRE:{q}?"))
                                       for q in ("XINCR", "YMULT", "YOFF", "YZERO", "XZERO", "PT_OFF"))
        raw = np.asarray(self.dev.query_binary_values("CURVE?", datatype="h", is_big_endian=True), dtype=float)
        return x0 + (np.arange(len(raw)) - pt) * dt, (raw - off) * mult + zero, bool(np.abs(raw).max() >= 32000)

    def close(self):
        try:
            self.dev.write("ACQUIRE:STATE STOP")
        finally:
            self.dev.close()


class FakeScope:
    """Dry run: a record made up from the next profile driven after arming (small made-up errors and noise)."""

    def __init__(self):
        self.name, self.setup, self.armed_at, self.profiles = "dry run (made-up records)", None, 0.0, None
        self.rng = np.random.default_rng()

    def configure(self, setup):
        self.setup = setup

    def arm(self):
        self.armed_at = time.time()

    def done(self):
        p = self.next_profile()
        if p is not None and p.get("repeat"):
            return time.time() > max(self.armed_at, p["t_rf_on"]) + 0.2
        return p is not None and time.time() > p["t_rf_on"] + np.sum(p["bin_s"]) + 0.02

    def force(self):
        pass

    def next_profile(self):
        driven = [p for p in self.profiles if p.get("cmd") == "profile"]
        if driven and driven[-1].get("repeat"):  # continuous: the one playing now
            playing = [p for p in driven if p["t_rf_on"] <= time.time()]
            return playing[-1] if playing else None
        return next((p for p in driven if p["t_rf_on"] > self.armed_at), None)

    def record(self):
        p = self.next_profile()
        div, position, vdiv, trig = self.setup
        if p.get("repeat"):
            return self.repeating(p, div, vdiv)
        dt = 10 * div / POINTS
        starts, ends = layout(p)
        lead = 0.003 if p["generator"] == "smb100b" else 0.0  # the SMB100B's RF goes on before its list starts
        t = np.arange(-lead - 0.2 * ends[-1] - 50e-6, ends[-1] + 0.2 * ends[-1] + 50e-6, dt)
        v = np.zeros_like(t)
        k = np.clip(np.searchsorted(ends, t, side="right"), 0, len(ends) - 1)
        inside = (t >= 0) & (t < ends[-1])
        err_db = self.rng.normal(0, 0.3, len(ends))
        err_hz = self.rng.normal(0, 800, len(ends))
        amp = peak_volts(np.asarray(p["dbm"]) - p["loss_db"] + err_db)
        f = np.asarray(p["freq_mhz"]) * 1e6 + err_hz
        v[inside] = amp[k[inside]] * np.sin(2 * np.pi * f[k[inside]] * t[inside] + 0.3)
        if lead:
            on = (t >= -lead) & (t < 0)
            v[on] = amp[0] * np.sin(2 * np.pi * f[0] * t[on])
        v += self.rng.normal(0, 0.02 * vdiv, len(t))  # about 2 % of a division
        i = int(np.argmax(np.abs(v) > trig))
        j0 = i - int(position / 100 * POINTS)
        idx = np.arange(j0, j0 + POINTS)
        rec = np.where((idx >= 0) & (idx < len(v)), v[np.clip(idx, 0, len(v) - 1)], 0.0)
        return (np.arange(POINTS) - (i - j0)) * dt, rec, False

    def repeating(self, p, div, vdiv):
        """Continuous: the pass over and over, the record starting anywhere in it."""
        dt = 10 * div / POINTS
        starts, ends = layout(p)
        t = np.arange(POINTS) * dt
        tt = (t + self.rng.uniform(0, ends[-1])) % ends[-1]
        k = np.clip(np.searchsorted(ends, tt, side="right"), 0, len(ends) - 1)
        err_db = getattr(self, "_err", {}).get(p["n"])
        if err_db is None:  # the same made-up errors for every record of this profile
            self._err = {p["n"]: (self.rng.normal(0, 0.3, len(ends)), self.rng.normal(0, 800, len(ends)))}
            err_db = self._err[p["n"]]
        amp = peak_volts(np.asarray(p["dbm"]) - p["loss_db"] + err_db[0])
        f = np.asarray(p["freq_mhz"]) * 1e6 + err_db[1]
        v = amp[k] * np.sin(2 * np.pi * f[k] * t + 0.3) + self.rng.normal(0, 0.02 * vdiv, len(t))
        return t - t[POINTS // 2], v, False

    def close(self):
        pass


# ---- the program
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--address", help="the scope's VISA address")
    ap.add_argument("--dry-run", action="store_true", help="no scope: made-up records")
    ap.add_argument("--method", default="fit", choices=("fit", "fft"), help="how each bin is read (default fit)")
    ap.add_argument("--save", metavar="DIR", help="save every record (time, volts, its profile, the result) as .npz here")
    a = ap.parse_args()
    if a.save:
        import os
        os.makedirs(a.save, exist_ok=True)
    inbox = queue.Queue()

    def read_stdin():
        for line in sys.stdin:
            try:
                inbox.put(json.loads(line))
            except ValueError:
                pass
        inbox.put(None)

    threading.Thread(target=read_stdin, daemon=True).start()
    def open_scope():
        return FakeScope() if a.dry_run else Scope(a.address)

    try:
        scope = open_scope()
    except Exception as e:
        raise SystemExit(f"scope: {type(e).__name__}: {e}")
    profiles = deque(maxlen=64)
    if a.dry_run:
        scope.profiles = profiles
    say = lambda text: print(text, flush=True)  # noqa: E731
    say(f"scope open: {scope.name}")
    latest, armed_at, forced, failures, changed_at = None, None, False, 0, None
    method = "fft" if a.method == "fft" else "fit"

    def take(m):
        """A message in: a profile kept (True), or the method changed (False)."""
        nonlocal latest, method
        if m.get("cmd") == "method":
            method = "fft" if m.get("value") == "fft" else "fit"
            say(f"method: {'FFT of each bin' if method == 'fft' else 'sine fit per bin'}")
            return False
        m["t_got"] = time.time()
        profiles.append(m)
        latest = m
        return True

    try:
        while True:
            try:
                try:  # messages first
                    while True:
                        m = inbox.get(timeout=0.02 if armed_at else 0.5)
                        if m is None:
                            return
                        if not take(m):
                            continue
                        if m.get("cmd") == "prepare" or armed_at is None:
                            scope.configure(plan(m))
                            scope.arm()
                            armed_at, forced = time.time(), False
                            say("ARMED")
                            if m.get("cmd") == "prepare":
                                say(f"ARMED {m['n']}")
                        elif plan(m) != scope.setup:  # a different setup: from the next record on, or REARM_S if none comes
                            changed_at = changed_at or time.time()
                except queue.Empty:
                    pass
                if armed_at is None:
                    continue
                if not scope.done():
                    if latest is not None and latest.get("repeat") and not forced and time.time() - armed_at > 0.15:
                        scope.force()
                        forced = True
                    elif (changed_at is not None and time.time() - changed_at > REARM_S and latest is not None
                          and plan(latest) != scope.setup):  # no trigger on the old setup (its level, its record): renew it
                        scope.configure(plan(latest))
                        scope.arm()
                        armed_at, forced, changed_at = time.time(), False, None
                        say("ARMED")
                        say(f"re-armed for #{latest['n']}: no trigger on the previous setup")
                    continue
                done_at = time.time()
                try:
                    t, v, clipped = scope.record()
                except Exception as e:
                    raise ScopeTrouble(e) from e
                failures = 0
                if not (latest is not None and latest.get("repeat")):
                    # one pass: its profile is told after its FINISHED, so it may come after the record: wait a little
                    until = time.time() + HOLD_S
                    while not any(p.get("cmd") == "profile" and armed_at - 0.5 <= p["t_rf_on"] <= done_at
                                  for p in profiles) and time.time() < until:
                        try:
                            m = inbox.get(timeout=0.01)
                        except queue.Empty:
                            continue
                        if m is None:
                            return
                        take(m)
                driven = [p for p in profiles if p.get("cmd") == "profile" and p["t_rf_on"] <= done_at]
                if driven and driven[-1].get("repeat") and driven[-1]["t_rf_on"] > armed_at - CHANGE_S:
                    # continuous: the profile changed while this record was being taken, so it may hold both: left out
                    near = []
                    driven = []
                if driven and driven[-1].get("repeat"):  # continuous: the one playing, or the one just before it
                    near = driven[-2:]
                else:
                    near = [p for p in driven if p["t_rf_on"] >= armed_at - 0.5]
                best = None
                for p in sorted(near, key=lambda q: -q["t_rf_on"]):  # the newest first: it wins a tie (same shape)
                    start, fit = align(t, v, p)
                    if start is not None and (best is None or fit > best[0] + 0.02):
                        best = (fit, p, start)
                fs = 1 / (t[1] - t[0])
                head = (f"record {time.strftime('%H:%M:%S')}: {len(t)} points, {fs / 1e6:.3g} MS/s, "
                        f"{t[0] * 1e6:.0f} .. {t[-1] * 1e6:.0f} us from the trigger, peak {np.abs(v).max() * 1e3:.1f} mV"
                        + (", clipped" if clipped else ""))
                out = None
                if not driven:
                    say(head + "; no profile driven before it (RF switched on? something else?)")
                elif best and best[0] >= MIN_FIT:
                    start = refine(t, v, best[1], best[2]) if best[1].get("repeat") else best[2]
                    out = measure(t, v, best[1], start, method)
                    out.update(fit=round(best[0], 3), clipped=clipped)
                    missing = [w for w in out["why"] if w]
                    text = (f"{head}; #{out['n']} (fit {best[0]:.2f}), pass starts at {start * 1e6:.1f} us, "
                            f"{len(out['why']) - len(missing)} of {len(out['why'])} bins measured")
                    if missing:
                        counts = {}
                        for w in missing:
                            key = w.split(" (")[0]
                            counts[key] = counts.get(key, 0) + 1
                        text += "; not measured: " + ", ".join(f"{k} x{c}" for k, c in counts.items()) + f" (e.g. {missing[0]})"
                    say(text)
                    say("DATA " + json.dumps(out, separators=(",", ":")))
                elif near:
                    say(head + (f"; fits no profile (best #{best[1]['n']}: {best[0]:.2f} of 1, {MIN_FIT} needed)" if best
                                else "; no profile fits"))
                else:
                    say(head + "; no profile driven while it was armed")
                if a.save:
                    name = os.path.join(a.save, f"record_{time.strftime('%Y%m%d_%H%M%S')}_{int(time.time() * 1e3) % 1000:03d}.npz")
                    np.savez_compressed(name, t=t, v=v, profile=json.dumps(best[1] if best else (near[-1] if near else None),
                                                                            default=str),
                                        result=json.dumps(out), fit=best[0] if best else np.nan)
                    say(f"saved {name}")
                while len(profiles) > 2 and time.time() - profiles[0]["t_got"] > KEEP_S:  # the newest stay (continuous)
                    profiles.popleft()
                if latest is not None:
                    scope.configure(plan(latest))
                scope.arm()
                armed_at, forced, changed_at = time.time(), False, None
                say("ARMED")
            except Exception as e:  # the scope did not answer (or answered nonsense): try again, reconnect every 3rd time
                e = e.__cause__ if isinstance(e, ScopeTrouble) and e.__cause__ is not None else e
                failures += 1
                say(f"scope: {type(e).__name__}: {e}; trying again ({failures})")
                time.sleep(min(5.0, 0.5 * failures))
                if failures % 3 == 0:
                    try:
                        scope.close()
                    except Exception:
                        pass
                    try:
                        scope = open_scope()
                        if a.dry_run:
                            scope.profiles = profiles
                        say(f"scope reconnected: {scope.name}")
                    except Exception as e2:
                        say(f"scope: reconnecting failed ({type(e2).__name__}: {e2}); trying again")
                        continue
                try:
                    if latest is not None:
                        scope.configure(plan(latest))
                    scope.arm()
                    armed_at, forced, changed_at = time.time(), False, None
                    say("ARMED")
                except Exception:
                    armed_at = None  # set up again with the next profile
    finally:
        try:
            scope.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
