"""The monitor port: each profile played goes, as one JSON line, to every connected scope window (scope_view.py).
send() only queues the line, so the drive never waits; a window that falls behind loses old lines. A window may send
one JSON line back (a command), which on_command answers."""
from __future__ import annotations

import json
import socket
import threading
from collections import deque


class Monitor:
    def __init__(self, port, host='127.0.0.1', hello=None, on_command=None):
        self.hello, self.on_command = hello or {}, on_command
        self._clients = []  # (socket, deque, event)
        self._lock = threading.Lock()
        self._srv = socket.create_server((host, int(port)))
        self._srv.settimeout(0.5)
        self._stop = threading.Event()
        threading.Thread(target=self._accept, name='monitor', daemon=True).start()

    @property
    def listening(self):
        return bool(self._clients)

    def send(self, msg):
        line = json.dumps(msg, separators=(',', ':'))
        with self._lock:
            for _, q, ev in self._clients:
                q.append(line)
                ev.set()

    def close(self):
        self._stop.set()
        with self._lock:
            for soc, _, ev in self._clients:
                ev.set()
                soc.close()
            self._clients = []
        self._srv.close()

    def _accept(self):
        while not self._stop.is_set():
            try:
                soc, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            soc.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            q, ev = deque([json.dumps({'cmd': 'hello', **self.hello})], maxlen=256), threading.Event()
            ev.set()
            with self._lock:
                self._clients.append((soc, q, ev))
            threading.Thread(target=self._write, args=(soc, q, ev), daemon=True).start()
            threading.Thread(target=self._read, args=(soc,), daemon=True).start()

    def _write(self, soc, q, ev):
        try:
            while not self._stop.is_set():
                ev.wait(0.5)
                ev.clear()
                while q:
                    soc.sendall((q.popleft() + '\n').encode())
        except OSError:
            pass
        self._drop(soc)

    def _read(self, soc):
        buf = b''
        try:
            while chunk := soc.recv(4096):
                buf += chunk
                while b'\n' in buf:
                    line, buf = buf.split(b'\n', 1)
                    try:
                        reply = self.on_command(json.loads(line)) if self.on_command else None
                    except ValueError:
                        continue
                    if reply:
                        self.send(reply)
        except OSError:
            pass
        self._drop(soc)

    def _drop(self, soc):
        with self._lock:
            self._clients = [c for c in self._clients if c[0] is not soc]
        try:
            soc.close()
        except OSError:
            pass
