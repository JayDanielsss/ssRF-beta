"""MXG + NI analog outputs for external FM/AM (from run_power_profile.py)."""
from __future__ import annotations

import sys
import time
import warnings

import numpy as np


class MxgError(RuntimeError):
    pass


class MxgDriver:
    def __init__(self, setup, dry_run=False, say=print):
        self.setup = setup
        self.dry_run = dry_run
        self.say = say
        self._inst = None
        self._task = None
        self._writer = None
        self._task_n = 0
        self.level = None
        self.rf_on = None  # unknown until configured

    def __enter__(self):
        if self.dry_run:
            self._inst = _DryInstrument(self.say)
            return self
        try:
            import pyvisa
        except ImportError as exc:
            raise MxgError('pyvisa required for AM/FM generator mode') from exc
        addr = self.setup.mxg_address
        if not str(addr).strip():
            raise MxgError('mxg_address is empty')
        rm = pyvisa.ResourceManager()
        try:
            self._inst = rm.open_resource(addr)
            self._inst.timeout = 10_000
            self._inst.read_termination = self._inst.write_termination = '\n'  # needed for ::SOCKET addresses
        except Exception as exc:
            raise MxgError(f'cannot open MXG {addr!r} ({exc})') from exc
        _fine_timer(True)
        return self

    def __exit__(self, *_args):
        self.stop()
        if self._task is not None:
            self._task.close()
            self._task = None
        if self._inst is not None:
            try:
                self._inst.close()
            except Exception:
                pass
            self._inst = None
            if not self.dry_run:
                _fine_timer(False)

    def configure_mxg(self, cw_dbm, cal, fm_on=True, am_on=True):
        """Reset; CW at the centre (FM offset taken out), FM and exponential AM from the rear inputs; RF off."""
        inst = self._require_inst()
        s = self.setup
        cw_hz = (float(s.center_mhz) * 1e3 - float(cal.fm_offset_khz)) * 1e3
        for cmd in ('*RST', '*CLS', 'OUTPut:STATe OFF', f'POWer {cw_dbm:.2f} dBm', f'FREQuency {cw_hz:.0f} Hz',
                    f'FM1:SOURce {s.fm_input}', f'FM1:DEViation {s.fm_khz_per_volt * 1e3:.0f} Hz',
                    f'FM1:EXTernal{s.fm_input[-1]}:COUPling DC', f'FM1:STATe {"ON" if fm_on else "OFF"}',
                    f'AM1:SOURce {s.am_input}', 'AM1:TYPE EXPonential', f'AM1:DEPTh:EXPonential {s.am_depth_db:g} dB',
                    f'AM1:EXTernal{s.am_input[-1]}:COUPling DC', f'AM1:STATe {"ON" if am_on else "OFF"}',
                    'OUTPut:MODulation:STATe ON'):
            inst.write(cmd)
        inst.query('*OPC?')
        self._check_errors('setup')
        self.level, self.rf_on = round(float(cw_dbm), 2), False
        self._write_analog(s.dark_fm_khz / (s.fm_khz_per_volt * float(cal.fm_gain)), s.dark_am_v)
        if not self.dry_run and self._task is None:  # set up now, not on the first profile (about 300 ms)
            from nidaqmx.constants import TaskMode
            self._task = self._new_task()
            self._set_length(round(float(s.card_ms) * 1e-3 * float(s.rate_hz)))
            self._task.control(TaskMode.TASK_COMMIT)

    def hold(self, fm_v, am_v):
        self._require_inst()
        self._write_analog(float(fm_v), float(am_v))
        self._rf(True)

    def rf(self, on):
        """RF output on or off, confirmed."""
        self._require_inst()
        self._rf(bool(on))

    def set_fm_offset(self, cal, offset_khz):
        """A new FM offset (kHz at 0 V): only the CW frequency changes. Returns it in Hz."""
        inst = self._require_inst()
        cw_hz = (float(self.setup.center_mhz) * 1e3 - float(offset_khz)) * 1e3
        inst.write(f'FREQuency {cw_hz:.0f} Hz')
        inst.query('*OPC?')
        self._check_errors('new CW frequency')
        cal.fm_offset_khz = float(offset_khz)
        return cw_hz

    def play_once(self, wave, level_dbm):
        """One run (2 x n volts from one_run): level and RF on, card loaded, played; returns once it is out,
        with the time each part took. Call finish() after it."""
        inst = self._require_inst()
        level = round(float(level_dbm), 2)
        if level > float(self.setup.max_dbm) + 1e-9:
            raise MxgError(f'level {level:g} dBm is above max_dbm {self.setup.max_dbm:g}')
        new_level = self.level is None or abs(level - self.level) >= 0.005
        if new_level:
            inst.write(f'POWer {level:.2f} dBm')
        rf_on_sent = not self.rf_on
        if rf_on_sent:
            inst.write('OUTPut:STATe ON')
        t0 = time.perf_counter()
        self._load(wave)  # while the MXG switches
        t1 = time.perf_counter()
        if new_level or rf_on_sent:
            inst.query('*OPC?')
            self.rf_on = True
        if new_level:  # only a level can be refused (one more round trip, so only then)
            self._check_errors(f'level {level:g} dBm')
            self.level = level
        t2 = time.perf_counter()
        self._run(wave.shape[1])
        sent = '+'.join(x for x, on in (('level', new_level), ('rf_on', rf_on_sent)) if on) or 'none'
        return {'load_ms': _ms(t0, t1), 'mxg_wait_ms': _ms(t1, t2) if sent != 'none' else None,
                'card_ms': _ms(t2, time.perf_counter()), 'mxg_sent': sent}

    def finish(self, rf_off=True):
        """After a pass: card stopped and ready for the next; RF off."""
        if self._task is not None:
            from nidaqmx.constants import TaskMode
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')  # 200010: stopped while the dark padding plays, as intended
                self._task.stop()
            self._task.control(TaskMode.TASK_COMMIT)
        if rf_off and self.rf_on:
            self._rf(False)

    def start(self, fm_wave, am_wave):
        fm_wave = np.asarray(fm_wave, np.float64).reshape(-1)
        am_wave = np.asarray(am_wave, np.float64).reshape(-1)
        if fm_wave.size != am_wave.size:
            raise MxgError('FM and AM waveforms must have the same length')
        self.stop()
        self._load(np.vstack([fm_wave, am_wave]))
        self._rf(True)
        if self._task is not None:
            self._task.start()

    def stop(self):
        if self._task is not None:
            try:
                self._task.stop()
            except Exception:
                pass
        if self._inst is not None and self.rf_on is not False:
            try:
                self._rf(False)
            except Exception:
                pass

    def _load(self, wave):
        """Into the kept task, padded with its last sample to card_ms; timing set only when the length changes."""
        rate = float(self.setup.rate_hz)
        n = max(wave.shape[1], self._task_n, round(float(self.setup.card_ms) * 1e-3 * rate))
        if n > wave.shape[1]:
            wave = np.hstack([wave, np.repeat(wave[:, -1:], n - wave.shape[1], axis=1)])
        if self.dry_run:
            self._task_n = n
            return
        if self._task is None:
            self._task = self._new_task()
        if n != self._task_n:
            self._set_length(n)
        self._writer.write_many_sample(np.ascontiguousarray(wave), timeout=1.0)

    def _set_length(self, n):
        from nidaqmx.constants import AcquisitionType, WaitMode
        from nidaqmx.stream_writers import AnalogMultiChannelWriter
        self._task.timing.cfg_samp_clk_timing(rate=float(self.setup.rate_hz), sample_mode=AcquisitionType.FINITE,
                                              samps_per_chan=n)
        # by default each write sleeps 1 ms; polling: 0.3 ms instead of 1.5 (lab, 28 Dec, tools/load_options.py)
        self._task.out_stream.output_buf_size = n
        self._task.out_stream.wait_mode = WaitMode.POLL
        self._writer = AnalogMultiChannelWriter(self._task.out_stream, auto_start=False)
        self._task_n = n

    def _run(self, n):
        """Start; return once the first n samples are out (the dark padding plays on)."""
        rate = float(self.setup.rate_hz)
        if self.dry_run:
            time.sleep(n / rate)
            return
        self._task.start()
        end = time.perf_counter() + 10.0 + n / rate
        while self._task.out_stream.total_samp_per_chan_generated < n:  # no sleep: Windows sleeps last up to 15 ms
            if time.perf_counter() > end:
                raise MxgError('the card did not play the pass')
            time.sleep(0)

    def _new_task(self):
        import nidaqmx
        task = nidaqmx.Task()
        for ch in (self.setup.ni_ao_fm, self.setup.ni_ao_am):
            task.ao_channels.add_ao_voltage_chan(ch, min_val=-1.0, max_val=1.0)
        return task

    def _rf(self, on):
        self._inst.write(f'OUTPut:STATe {"ON" if on else "OFF"}')
        self._inst.query('*OPC?')
        self.rf_on = on

    def _check_errors(self, what):
        errors = []
        for _ in range(20):
            reply = self._inst.query('SYSTem:ERRor?').strip()
            if reply.startswith(('+0', '0')):
                break
            errors.append(reply)
        if errors:
            if self.rf_on:
                self._rf(False)
            raise MxgError(f'the MXG refused the {what}: ' + '; '.join(errors))

    def _write_analog(self, fm_v, am_v):
        if self.dry_run:
            return
        try:
            import nidaqmx
        except ImportError as exc:
            raise MxgError('nidaqmx required for AM/FM generator mode') from exc
        if self._task is not None:  # the kept task holds the channels; the next play_once makes a new one
            self._task.close()
            self._task, self._task_n = None, 0
        with nidaqmx.Task() as task:
            task.ao_channels.add_ao_voltage_chan(self.setup.ni_ao_fm, min_val=-1.0, max_val=1.0)
            task.ao_channels.add_ao_voltage_chan(self.setup.ni_ao_am, min_val=-1.0, max_val=1.0)
            task.write([fm_v, am_v], auto_start=True)

    def _require_inst(self):
        if self._inst is None:
            raise MxgError('MXG not connected')
        return self._inst


def _ms(a, b):
    return round((b - a) * 1e3, 3)


def _fine_timer(on):
    """Windows: a 1 ms timer while connected. With the default 15.6 ms one, card writes stall up to 21 ms (lab, 27 Dec)."""
    if sys.platform == 'win32':
        import ctypes
        (ctypes.windll.winmm.timeBeginPeriod if on else ctypes.windll.winmm.timeEndPeriod)(1)


class _DryInstrument:
    """No hardware: prints each command, answers like an MXG without errors."""

    def __init__(self, say):
        self.say = say

    def write(self, cmd):
        self.say(f'  [dry run] {cmd}')

    def query(self, cmd):
        return '+0,"No error"' if 'ERR' in cmd.upper() else '1'

    def close(self):
        pass
