#!/usr/bin/env python3
"""Tests hors ligne : faux dialogue et vrai POST sur socket Unix privé."""
import asyncio
import importlib.util
import sys
import json
import os
from pathlib import Path
import socketserver
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('consent', Path(__file__).with_name('auto-accept.py'))
consent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(consent)
TOKEN = 'a' * 32


def event(token=TOKEN, kind='connect_callback'):
    data = {'device_name': '<b>Phone</b>\n', 'device_address': '192.0.2.1', 'request_id': token}
    return json.dumps({'event': kind, 'msg': json.dumps({'event': 'onConnectRequested', 'data': data})})


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.requests.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


class Consent(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    @patch.object(consent, 'decide', return_value=200)
    def test_headless_and_opt_in(self, decide):
        for value in (None, '0', 'true', '1'):
            if value:
                os.environ['OC_LAN_AUTO_ACCEPT'] = value
            os.environ['OC_AUTO_ACCEPT_NOTIFY'] = '0'
            consent.on_line(event())
            decide.assert_called_once_with(TOKEN, value == '1')
            decide.reset_mock()

    @patch.object(consent, 'decide')
    def test_ignore_replay_and_untargeted(self, decide):
        os.environ['OC_LAN_AUTO_ACCEPT'] = '1'
        for line in ('{', '[]', '{}', event(None), event(''), event(kind='replayed')):
            consent.on_line(line)
        decide.assert_not_called()

    @patch('shutil.which', return_value='/fake/zenity')
    @patch('subprocess.run')
    def test_dialog(self, run, which):
        os.environ['WAYLAND_DISPLAY'] = 'wayland-0'
        for rc in (0, 1, 5, -9):
            run.return_value.returncode = rc
            self.assertEqual(consent.confirm('phone', 'ip'), rc == 0)
        self.assertIn('--default-cancel', run.call_args.args[0])
        self.assertIn('--no-markup', run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs['timeout'], 20)
        run.side_effect = subprocess.TimeoutExpired('zenity', 20)
        self.assertFalse(consent.confirm('phone', 'ip'))
        which.return_value = None
        self.assertFalse(consent.confirm('phone', 'ip'))

    def test_legacy_ui_cannot_decide(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/dsp-service'))
        try:
            from main import DspService, HttpError
        finally:
            sys.path.pop(0)
        os.environ['OC_LAN_REQUIRE_CONSENT'] = '1'
        service = object.__new__(DspService)
        for method in (service.accept_connection, service.reject_connection):
            for params in ({}, {'device_id': 'phone'}, {'request_id': TOKEN}, {'lan_consent': True}):
                with self.assertRaises(HttpError):
                    asyncio.run(method(params))
        service._check_lan_consent({'request_id': TOKEN, 'lan_consent': True})

    def test_targeted_http(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'ipc')
            with socketserver.UnixStreamServer(path, Handler) as server:
                server.requests = []
                thread = threading.Thread(target=server.serve_forever, args=(0.01,))
                thread.start()
                try:
                    with patch.object(consent, 'IPC', path), patch.object(consent, 'confirm', side_effect=[True, False]):
                        consent.on_line(event())
                        consent.on_line(event('b' * 32))
                finally:
                    server.shutdown()
                    thread.join()
                self.assertEqual(server.requests, [
                    ('/accept_connection', {'request_id': TOKEN, 'lan_consent': True}),
                    ('/reject_connection', {'request_id': 'b' * 32, 'lan_consent': True})])


if __name__ == '__main__':
    unittest.main()
