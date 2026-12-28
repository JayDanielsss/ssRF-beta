# mxg_hardware

Hardware path for putting a **power profile** on an Agilent/Keysight MXG using **external FM and AM** (NI analog outputs), matching the workflow in `../run_power_profile.py`.

This is separate from **SCPI list mode** in `../generator.py`, which programs the generator over Ethernet with a frequency/power/dwell list.

## Signal path

- **NI `ao0`** → MXG rear **FM** input (sweeps frequency across bins)
- **NI `ao1`** → MXG rear **AM** input (exponential AM for per-bin level)
- **MXG** RF out at the strongest bin's level (at most `max_dbm`); FM deviation and AM depth set in software
- The card runs at 800 kS/s, ±1 V on both outputs

Calibration defaults sit in `rf_calibration_defaults.json` (centre MHz, span kHz, sample rate, max dBm, volt limits, dark FM). Measured files, if present next to it, are read at connect: `fm_offset.json` (the MXG's carrier offset), `am_cal.json` (the AM curve), `am_dyn.json` (the step correction). They are measured per lab setup and are not in the repo; without them the defaults are used.

## Modules

| File | Role |
|------|------|
| `rf_calibration.py` | `Setup` + `Calibration` dataclasses, `load_calibration()` |
| `mxg_profile.py` | CSV or inferred arrays → `DrivePlan` → FM/AM sample waveforms |
| `mxg_driver.py` | `MxgDriver`: pyvisa MXG setup, nidaqmx waveform or hold |
| `playback.py` | `play_power_profile()` / `stop_playback()` for the GUI worker |
| `tcp_server.py` | the same drive behind a socket, for the "TCP - SCPI list" mode |

## Standalone CLI

From repo root:

```bash
python3 ssrf_loop/run_power_profile.py ssrf_loop/profile_example.csv --plan
python3 ssrf_loop/run_power_profile.py ssrf_loop/profile_example.csv --bin-us 51 --seconds 30
```

`--plan` prints the bin table only (no hardware), with the calibration files in use. `--hold FM_V AM_V` holds fixed FM/AM volts for bench checks.

Overrides: `--offset`, `--center`, `--span`, `--address` (MXG VISA resource).

## GUI integration

In `run_loop.py`, enable **Instrument loop** → **Generator** tab → **AM/FM modulation (MXG + NI)**. **Send inferred program** (or "send to generator: NMR exp loop") maps the current Actor output through `program_arrays_to_profile` (R → MHz: `center_mhz` + R × `khz_per_r`, 61.655 kHz per R; U → mW by `mw_per_u`, then dBm), `profile_to_drive` and `build_waveforms`, and plays it.

Each profile is played **once** (one pass, **bin dwell us** per bin, 10 µs default). Between profiles RF stays on **dark**: AM at -1 V (about 24 dB below the level) and FM parked `dark_fm_khz` (950 kHz) from the centre, outside the NMR span, so the next profile starts at once. RF goes fully off after `idle_off_s` (60 s) without a profile, or on Stop. The MXG and the card stay connected between profiles. **RF on time** is not used in this mode.

Bins above `max_dbm` (1 dBm) are left out and the rest driven, as are bins more than `min_db` below the strongest.

Timing on the lab PC (Windows): about 1.1 ms from a profile to the RF playing it (worst 1.9 ms in 200). The driver sets the card write to poll (NI's default sleeps 1 ms per write) and a 1 ms Windows timer while connected (without it, card writes stall up to about 20 ms).

Before send, `generator.send_program()` applies the same **power cut** as list mode (`RF_BIN_POWER_CUT_REL` in `../constants.py`): bins at or below 1% of `u_max` are omitted so the FM/AM waveform only steps through bins that carry meaningful power.

Generator address field should be the **MXG VISA resource** (for example `TCPIP0::10.0.0.8::inst0::INSTR`, or `TCPIP0::10.0.0.8::5025::SOCKET`), not `host:5025`.

## With or without a socket

The same drive runs two ways; pick one, as only one program can hold the MXG and the NI card:

- **Without a socket:** Generator tab → **AM/FM modulation (MXG + NI)**, address the MXG's VISA resource. ssRF-beta calls `playback.py` directly.
- **With a socket:** start the server, then Generator tab → **TCP - SCPI list**, address `127.0.0.1:5025`:

```bash
python3 -m ssrf_loop.mxg_hardware.tcp_server --address TCPIP0::<MXG IP>::5025::SOCKET
```

It reads ssRF-beta's list (`SOUR:LIST:FREQ` in R, `SOUR:LIST:POW` in U), plays it once through `playback.py` (the same rules, dark between profiles, RF off after `idle_off_s`) and answers `*OPC?` with `1`, or with the reason it refused. Each bin gets `--bin-us` (10 µs); the client's `DWEL` is not used. `--host 0.0.0.0` accepts other computers; `--dry-run` prints the MXG commands without hardware. Ctrl+C: RF off, MXG released.

## Dependencies

- **pyvisa** — MXG SCPI
- **nidaqmx** — NI analog waveform output

Absent drivers raise a clear error at send time; use list mode if you only have raw SCPI Ethernet.

## FM offset

The MXG's carrier sits a few kHz from where it is set, and the offset drifts between sessions. Measure it now and then (with a scope or spectrum analyser) and keep it in `fm_offset.json` (`{"fm_offset_khz": ...}`) next to `rf_calibration_defaults.json`; it is read at connect. Without it, `fm_offset_khz` from the defaults is used.