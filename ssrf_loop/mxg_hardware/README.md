# mxg_hardware

Plays ssRF-beta's RF power profile on an Agilent/Keysight **MXG N5181A** through an **NI PCIe-6321** card, and checks the RF on a scope. Each profile is played once, as fast as the card allows, and the RF waits dark until the next one.

**Wire → Set up → Run → Check on the scope**

1. [Wiring](#1-wiring)
2. [Settings](#2-settings)
3. [Run with ssRF-beta](#3-run-with-ssrf-beta)
4. [Run through the socket](#4-run-through-the-socket)
5. [What happens to a profile](#5-what-happens-to-a-profile)
6. [Check the RF on the scope](#6-check-the-rf-on-the-scope)
7. [How the code is organised](#7-how-the-code-is-organised)

Only one program can hold the MXG and the NI card: close fastrf (or any other driver) first.

## 1. Wiring

The card's two outputs set each bin's frequency and level; the MXG only needs setting up once.

| from | to | does |
|---|---|---|
| NI `ao0` | MXG rear **FM** input (EXT2) | the bin's frequency: 1000 kHz per volt around 32.68 MHz |
| NI `ao1` | MXG rear **AM** input (EXT1), exponential AM (40 dB) | the bin's level below the MXG's |
| MXG RF OUT | Tektronix scope CH1 (50 Ω) | only for the scope check |

The card runs at 800 kS/s, ±1 V on both outputs. The MXG is set up at connect (`*RST`, CW, FM, AM); per profile only the card plays, plus a `POWer` command when the level has to change.

## 2. Settings

Each lab PC keeps its own addresses and ports. The files in the repository have placeholders (`<MXG IP>`, `<scope IP>`); edit them once, not in the code, and don't commit the real values.

On the lab PC, the filled-in files and the calibration are kept in `~/Desktop/Forhad/lab_settings/`. After a fresh clone:

```bash
cp ~/Desktop/Forhad/lab_settings/*.json ssrf_loop/mxg_hardware/
```
ssRF-beta's own defaults (`NMR_PORT`, `DEFAULT_GEN_ADDR` in `../constants.py`) can be set in its window instead.

| to change | edit |
|---|---|
| MXG address | `mxg_address` in `rf_calibration_defaults.json` (`TCPIP0::<MXG IP>::5025::SOCKET`) |
| the socket's port | `tcp_port` in `rf_calibration_defaults.json` (default 5025, lab: 5100); ssRF-beta's TCP address must match |
| bin dwell | the Generator tab's **bin dwell us** (default in `../config.py`); `tcp_server --bin-us` |
| centre, R scale, U → mW, max power, depth kept, dark tone, idle-off | `setup` in `rf_calibration_defaults.json`, or the defaults in `rf_calibration.py` (`Setup`) |
| scope address (`TCPIP::<scope IP>::INSTR`), cable loss (2.5 dB), trigger, search window | `scope_settings.json` (or the scope window's address field) |
| which bins ssRF-beta sends at all (1 % cut) | `RF_BIN_POWER_CUT_REL` in `../constants.py` |

## 3. Run with ssRF-beta

ssRF-beta calls `playback.py` itself: the shortest path from a spectrum to the RF, and no extra program to start.

```bash
python run_loop.py
```

In the window:
1. Tick **Instrument loop**.
2. **RF protocol** → **MXG — AM/FM via NI DAC**.
3. Generator tab → **Edit generator address...** → the MXG's VISA address, `TCPIP0::<MXG IP>::5025::SOCKET` (an address without `::` uses `mxg_address` from the json).
4. **bin dwell us** 10, **step us** 0.
5. **send to generator** → **manual (Send button)** to try one profile, or **NMR exp loop** to send one per spectrum.

## 4. Run through the socket

The same drive behind a socket, for ssRF-beta's TCP mode. Use it to run the drive in its own terminal, where you see each profile it plays.

**terminal 1**
```bash
python -m ssrf_loop.mxg_hardware.tcp_server
```
It prints `listening on 127.0.0.1:5100` (the port from `tcp_port`).

**terminal 2**
```bash
python run_loop.py
```
In the window: **Instrument loop** → **RF protocol** → **TCP — SCPI list mode**, address `127.0.0.1:5100`, **send to generator** → **NMR exp loop**. **bin dwell us**, **step us** and **RF on time s** are greyed out in this mode: the server's `--bin-us` (10) sets the dwell.

The server reads ssRF-beta's list (`SOUR:LIST:FREQ` in R, `SOUR:LIST:POW` in U) and answers `*OPC?` with `1`, or with the reason it refused.

| option | does |
|---|---|
| `--port`, `--address` | override `tcp_port` and `mxg_address` from the json |
| `--bin-us` | bin dwell, µs (10) |
| `--host 0.0.0.0` | accept other computers (no login: only on a trusted network) |
| `--dry-run` | print the MXG commands, no hardware |

## 5. What happens to a profile

Both ways above go through `playback.py`, so they behave the same: one pass per profile, RF dark between, RF off after 60 s.

1. R → MHz (`center_mhz` + R × `khz_per_r`, 61.655 kHz per R); U → mW (`mw_per_u`) → dBm. ssRF-beta has already left out bins under 1 % of `u_max`.
2. Left out: bins above `max_dbm` (1 dBm), and bins more than `min_db` (17 dB) below the strongest.
3. The MXG's level: the strongest bin, or the current level if every bin still fits under it (no MXG command).
4. Each bin → FM and AM volts, padded with a dark lead.
5. One pass on the card (**bin dwell us** per bin), then dark: AM −1 V (about 24 dB down), FM parked 950 kHz off centre, outside the NMR span.

## 6. Check the RF on the scope

Measures each profile the drive plays, bin by bin, against what was asked. It runs beside either way above and never slows the drive.

```bash
python -m ssrf_loop.mxg_hardware.scope_view
```

## 7. How the code is organised

For anyone changing it: hardware in one file, math in another, and a thin layer between them and ssRF-beta.

```
tcp_server.py  ──┐        (socket front end)
ssRF-beta GUI  ──┴─► playback.py ──► mxg_profile.py   rows → FM/AM volts (no hardware)
                       │   │    └──► mxg_driver.py    MXG over pyvisa, NI card over nidaqmx
                       │   └──────► rf_calibration.py  settings and calibration files
                       └─► monitor.py ── port 5101 ──► scope_view.py ─► scope.py ─► the scope (VISA)
```

| file | role |
|---|---|
| `mxg_driver.py` | hardware only: connect, set up the MXG, load and play the card, RF on/off, dark |
| `mxg_profile.py` | math only: profile rows → bins → card volts; `program_arrays_to_profile` (R/U input) |
| `rf_calibration.py` | `Setup` and `Calibration`, `load_calibration()`, scope settings, saving the FM offset |
| `playback.py` | keeps one MXG open: `play_power_profile()`, `stop_playback()`; sends each profile to the scope window |
| `tcp_server.py` | the same drive behind a socket |
| `monitor.py` | port 5101: queues each played profile to the connected scope windows |
| `scope_view.py`, `scope.py`, `scope_style.py` | the scope window, the record reading and fit, the look |

When changing code: hardware behaviour goes in `mxg_driver.py`, profile rules and volts in `mxg_profile.py`, new settings in `Setup` (with a default) and the json. `playback.py` should stay thin, and nothing on the drive path may wait for the scope.

**Needs:** numpy; pyvisa (the MXG and the scope); nidaqmx (the NI card, Windows); PyQt6 and pyqtgraph (the scope window only). A missing driver raises a clear error at send time.
