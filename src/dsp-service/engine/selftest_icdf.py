"""Client h2 local de conformité : aucun socket ni port d'écoute."""

import tempfile
import unittest
from pathlib import Path

from h2.connection import H2Connection
from h2.events import DataReceived, StreamEnded, TrailersReceived

from icdf import (BLOCK, MAX_FILE, FileData, FileInfo, FileResult, FileStatus,
                  Grant, Provider, Records, envelope)


class Client:
    def __init__(self, grant):
        self.provider = Provider(grant)
        self.h2 = H2Connection()
        self.h2.initiate_connection()
        self.pump()

    def pump(self):
        wire = self.provider.exchange(self.h2.data_to_send())
        for event in self.h2.receive_data(wire):
            if isinstance(event, DataReceived):
                self.h2.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                self.body.extend(event.data)
            elif isinstance(event, TrailersReceived):
                self.status = int(dict(event.headers)[b'grpc-status'])
            elif isinstance(event, StreamEnded):
                self.ended = True

    def call(self, method, data, *, cancel=False):
        self.body = bytearray()
        self.status = None
        self.ended = False
        stream = self.h2.get_next_available_stream_id()
        self.h2.send_headers(stream, [(':method', 'POST'), (':scheme', 'https'),
                                      (':authority', 'local'), (':path', '/FileService/' + method),
                                      ('content-type', 'application/grpc'), ('te', 'trailers')])
        pos = 0
        for _ in range(1000):
            if pos < len(data):
                size = min(3 if not pos else 16001, self.h2.local_flow_control_window(stream))
                chunk = data[pos:pos + size]
                pos += len(chunk)
                self.h2.send_data(stream, chunk, end_stream=pos == len(data) and not cancel)
            self.pump()
            if cancel and pos == len(data):
                self.h2.reset_stream(stream)
                self.pump()
                return
            if self.ended:
                if pos < len(data):
                    self.h2.reset_stream(stream)
                    self.pump()
                return self.status
        raise AssertionError('flux bloqué')

    def messages(self, kind):
        records = Records()
        result = list(records.feed(self.body, kind))
        if records.pending:
            raise AssertionError('réponse tronquée')
        return result


class Transfer(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / 'été.bin'
            dst = Path(folder) / 'sortie.bin'
            src.write_bytes(bytes(range(256)) * 3301)
            payload = src.read_bytes()
            uri = 'content://test/1'
            info = envelope(FileInfo(filepath=src.name, length=len(payload), uri=uri))
            sender = Client(Grant(src.name, len(payload), uri, source=payload))
            self.assertEqual(sender.call('openFile', info), 0)
            self.assertEqual(sender.call('readFile', info), 0)
            chunks = sender.messages(FileData)
            self.assertEqual([len(c.buffer) for c in chunks], [BLOCK, BLOCK, len(payload) - 2*BLOCK])
            receiver = Client(Grant(src.name, len(payload), uri, allow_discard=True))
            self.assertEqual(receiver.call('createFile', info), 0)
            self.assertEqual(receiver.messages(FileResult), [FileResult(info='success', file=src.name)])
            self.assertEqual(receiver.call('writeFile', b''.join(map(envelope, chunks))), 0)
            self.assertEqual(receiver.messages(FileStatus), [FileStatus(length=n) for n in
                                                            (BLOCK, 2*BLOCK, len(payload))])
            dst.write_bytes(receiver.provider.received)
            self.assertEqual(dst.read_bytes(), payload)
            self.assertEqual(receiver.call('deleteFile', info), 0)
            self.assertIsNone(receiver.provider.received)
            self.assertEqual(sender.call('deleteFile', info), 7)

    def test_reject(self):
        client = Client(Grant('x', 1))
        valid = envelope(FileData(info='x', length=1, buffer=b'z'))
        for data, code in [(b'\1\0\0\0\0', 3), (b'\0\xff\xff\xff\xff', 3),
                           (valid[:-1], 3), (valid + valid, 3), (valid + b'\0', 3),
                           (envelope(FileData(info='../x', length=1)), 7),
                           (envelope(FileData(info='x', length=1, uri='other')), 7),
                           (envelope(FileData(info='x', length=1, buffer=b'zz')), 3)]:
            self.assertEqual(client.call('writeFile', data), code)
            self.assertIsNone(client.provider.received)
        client.call('writeFile', valid, cancel=True)
        self.assertIsNone(client.provider.received)
        self.assertEqual(client.call('writeFile', valid), 0)
        self.assertEqual(client.call('writeFile', valid), 7)
        self.assertEqual(client.call('readFile', envelope(FileInfo(filepath='x', length=1))), 7)
        self.assertEqual(client.call('deleteFile', envelope(FileInfo(filepath='x', length=1))), 7)
        self.assertEqual(client.provider.received, b'z')

    def test_grants(self):
        for name in ('', '.', '..', '/tmp/x', 'a\\b', 'a\0b'):
            with self.assertRaises(ValueError):
                Grant(name, 0)
        with self.assertRaises(ValueError):
            Grant('x', MAX_FILE + 1)
        client = Client(Grant('x', 0))
        self.assertEqual(client.call('writeFile', envelope(FileData(info='x'))), 0)
        self.assertEqual(client.provider.received, b'')

    def test_unary(self):
        client = Client(Grant('x', 0, source=b''))
        info = envelope(FileInfo(filepath='x'))
        self.assertEqual(client.call('createFile', info), 7)
        self.assertEqual(client.call('unknown', info), 12)
        self.assertEqual(client.call('readFile', info + info), 3)
        for fields in ({'flags': 1}, {'pcfilepath': '/tmp/x'}, {'extras': {'path': 'x'}}):
            request = envelope(FileInfo(filepath='x', **fields))
            self.assertEqual(client.call('readFile', request), 7)
            self.assertEqual(client.body, b'')
        self.assertEqual(client.call('readFile', info), 0)
        self.assertEqual(client.messages(FileData), [FileData(info='x')])

    def test_wire(self):
        self.assertEqual(envelope(FileInfo(filepath='x', length=64)),
                         bytes.fromhex('00 00000006 0a0178 108001'))
        self.assertEqual(FileData(length=-1).SerializeToString(), b'\x10\x01')
        self.assertEqual(FileStatus(length=64).SerializeToString(), b'\x10\x40')
        self.assertEqual(FileInfo(extras={'x': 'y'}).SerializeToString(),
                         bytes.fromhex('32 06 0a0178 120179'))


if __name__ == '__main__':
    unittest.main()
