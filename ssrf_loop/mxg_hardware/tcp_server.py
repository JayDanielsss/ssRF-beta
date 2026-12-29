"""The MXG + NI drive behind a socket, for ssRF-beta's "TCP - SCPI list" mode (no fastrf needed).

Reads ssRF-beta's list (SOUR:LIST:FREQ in R, SOUR:LIST:POW in U), plays it once through playback.py (dark between
profiles, RF off after idle_off_s) and answers *OPC? with 1, or with the error. The client's DWEL is not used: each
bin gets --bin-us. The port and the MXG address come from rf_calibration_defaults.json (tcp_port, mxg_address).

    python -m ssrf_loop.mxg_hardware.tcp_server
    then in ssRF-beta: Generator tab, TCP - SCPI list, address 127.0.0.1:<tcp_port>
"""
from __future__ import annotations

import argparse
import socket

import numpy as np

from ssrf_loop.mxg_hardware import playback
from ssrf_loop.mxg_hardware.rf_calibration import load_calibration


def handle(conn, a):
    """One client connection: lines until it closes; each *OPC? plays the list sent before it."""
    lists, buf = {}, b''
    while True:
        try:
            chunk = conn.recv(65536)
        except socket.timeout:  # checked every 0.5 s, so Ctrl+C works on Windows
            continue
        if not chunk:
            return
        buf += chunk
        while b'\n' in buf:
            raw, buf = buf.split(b'\n', 1)
            line = raw.decode('ascii', errors='replace').strip()
            head, _, rest = line.partition(' ')
            key = head.upper().replace('SOURCE:', 'SOUR:')
            if key in ('SOUR:LIST:FREQ', 'SOUR:LIST:POW'):
                lists[key] = np.array([float(v) for v in rest.split(',') if v.strip()])
            elif key == '*IDN?':
                conn.sendall(b'ssRF-beta mxg_hardware tcp_server\n')
            elif key == '*OPC?':
                conn.sendall((play(lists, a) + '\n').encode('ascii'))


def play(lists, a):
    """'1' once the pass is out, else the reason."""
    freq, powers = lists.get('SOUR:LIST:FREQ'), lists.get('SOUR:LIST:POW')
    if freq is None or powers is None or len(freq) != len(powers) or not len(freq):
        return 'error: need SOUR:LIST:FREQ and SOUR:LIST:POW of the same length'
    try:
        playback.play_power_profile(freq, powers, float(powers.max()), 0.0, bin_us=a.bin_us, step_us=0.0,
                                    mxg_address=a.address, async_run=False)
    except Exception as exc:  # refused profile, no MXG, card error: the client sees why
        print(f'refused: {exc}')
        return f'error: {exc}'
    print(f'played {len(freq)} bins')
    return '1'


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--port', type=int, help='default: tcp_port in rf_calibration_defaults.json (5025)')
    p.add_argument('--host', default='127.0.0.1', help='0.0.0.0 to accept other computers')
    p.add_argument('--address', help='MXG VISA address (default: rf_calibration_defaults.json)')
    p.add_argument('--bin-us', type=float, default=10.0, help='dwell per bin, us')
    p.add_argument('--dry-run', action='store_true', help='no hardware: the MXG commands are printed')
    a = p.parse_args()
    playback.DRY_RUN = a.dry_run
    a.port = a.port or int(load_calibration()[0].tcp_port)
    srv = socket.create_server((a.host, a.port))
    srv.settimeout(0.5)  # Windows does not interrupt a waiting accept() for Ctrl+C: wake up every 0.5 s
    print(f'listening on {a.host}:{a.port} (Ctrl+C: RF off and quit)')
    try:
        while True:
            try:
                conn, peer = srv.accept()
            except socket.timeout:
                continue
            conn.settimeout(0.5)
            with conn:
                handle(conn, a)
    except KeyboardInterrupt:
        pass
    finally:
        playback.stop_playback()
        srv.close()
        print('RF off, MXG released')


if __name__ == '__main__':
    main()
