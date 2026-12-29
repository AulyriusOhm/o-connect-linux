"""FileService 104 optionnel. Entrées/sorties HTTP/2, sans socket ni résolution de chemin."""

from dataclasses import dataclass

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
from google.protobuf.message import DecodeError
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import (ConnectionTerminated, DataReceived, RequestReceived,
                       StreamEnded, StreamReset)
from h2.settings import SettingCodes

CHANNEL_ID = 104
BLOCK = 409600
MAX_MESSAGE = BLOCK + 16384
MAX_FILE = 32 * 1024 * 1024


def _messages():
    # Fileservice.java, docs/livrables-2026-12-18/icdf_proto.md §3.
    schema = descriptor_pb2.FileDescriptorProto(name='fileservice.proto', syntax='proto3')
    field = descriptor_pb2.FieldDescriptorProto
    string, size, integer = field.TYPE_STRING, field.TYPE_SINT64, field.TYPE_INT64
    definitions = {
        'FileInfo': [('filepath', string), ('length', size), ('flags', integer),
                     ('uri', string), ('pcfilepath', string)],
        'FileData': [('info', string), ('length', size), ('buffer', field.TYPE_BYTES),
                     ('flag', integer), ('uri', string)],
        'FileResult': [('status', field.TYPE_INT32), ('info', string), ('file', string)],
        'FileStatus': [('status', field.TYPE_INT32), ('length', integer)],
    }
    for name, fields in definitions.items():
        message = schema.message_type.add(name=name)
        for number, (key, kind) in enumerate(fields, 1):
            message.field.add(name=key, number=number, type=kind)
        if name == 'FileInfo':
            entry = message.nested_type.add(name='ExtrasEntry')
            entry.options.map_entry = True
            entry.field.add(name='key', number=1, type=string)
            entry.field.add(name='value', number=2, type=string)
            message.field.add(name='extras', number=6, type=field.TYPE_MESSAGE,
                              type_name='.FileInfo.ExtrasEntry', label=field.LABEL_REPEATED)
    types = descriptor_pool.DescriptorPool().Add(schema).message_types_by_name
    return tuple(message_factory.GetMessageClass(types[name]) for name in definitions)


FileInfo, FileData, FileResult, FileStatus = _messages()


def envelope(message):
    data = message.SerializeToString()
    if len(data) > MAX_MESSAGE:
        raise ValueError('message trop grand')
    return b'\0' + len(data).to_bytes(4, 'big') + data


class Records:
    """Décode des DATA HTTP/2 fragmentées ou regroupées, sans compression."""

    def __init__(self):
        self.pending = bytearray()

    def feed(self, data, message_type):
        self.pending.extend(data)
        while len(self.pending) >= 5:
            length = int.from_bytes(self.pending[1:5], 'big')
            if self.pending[0] or length > MAX_MESSAGE:
                raise ValueError('enveloppe gRPC invalide')
            if len(self.pending) < length + 5:
                break
            raw = bytes(self.pending[5:5 + length])
            del self.pending[:5 + length]
            yield message_type.FromString(raw)


@dataclass(frozen=True)
class Grant:
    """Un fichier choisi localement : source immuable ou réception de taille exacte."""

    name: str
    length: int
    uri: str = ''
    source: bytes | None = None
    allow_discard: bool = False

    def __post_init__(self):
        if (self.name in ('', '.', '..') or any(c in self.name for c in '/\\\0')
                or len(self.name.encode()) > 255 or len(self.uri.encode()) > 4096
                or not 0 <= self.length <= MAX_FILE):
            raise ValueError('autorisation invalide')
        if self.source is not None and (not isinstance(self.source, bytes)
                                        or len(self.source) != self.length):
            raise ValueError('source invalide')


class Provider:
    """Une connexion par autorisation. La réception reste privée jusqu'à END_STREAM."""

    def __init__(self, grant: Grant):
        self.grant = grant
        self.received = None
        self.h2 = H2Connection(config=H2Configuration(client_side=False, header_encoding='utf-8'))
        self.h2.initiate_connection()
        self.h2.update_settings({SettingCodes.MAX_CONCURRENT_STREAMS: 1})
        self._reset()

    def _reset(self):
        self.stream = None
        self.records = Records()
        self.request = None
        self.staging = bytearray()
        self.output = bytearray()
        self.responses = iter(())
        self.status = None

    def _start(self, event):
        if self.stream is not None:
            self.h2.reset_stream(event.stream_id, error_code=7)  # REFUSED_STREAM
            return
        self.stream = event.stream_id
        headers = dict(event.headers)
        self.method = headers.get(':path', '').removeprefix('/FileService/')
        self.h2.send_headers(self.stream, [(':status', '200'), ('content-type', 'application/grpc')])
        if (headers.get(':method') != 'POST' or headers.get('content-type') not in
                ('application/grpc', 'application/grpc+proto') or
                headers.get('grpc-encoding', 'identity') != 'identity' or
                headers.get(':path') != '/FileService/' + self.method or
                self.method not in ('createFile', 'openFile', 'deleteFile', 'readFile', 'writeFile')):
            self.status = 12  # UNIMPLEMENTED

    def _accept(self, msg):
        grant = self.grant
        writing = self.method == 'writeFile'
        name = msg.info if writing else msg.filepath
        flags = msg.flag if writing else msg.flags
        if (name != grant.name or msg.uri != grant.uri or flags or msg.length != grant.length
                or (not writing and (msg.pcfilepath or msg.extras))):
            raise PermissionError
        if writing:
            if grant.source is not None or self.received is not None:
                raise PermissionError
            if (len(msg.buffer) > BLOCK or len(self.staging) + len(msg.buffer) > grant.length
                    or (not msg.buffer and (grant.length or self.request is not None))):
                raise ValueError
            self.staging.extend(msg.buffer)
            # Un dernier succès ne doit pas précéder la validation de fin du flux.
            if len(self.staging) < grant.length:
                self.output.extend(envelope(FileStatus(length=len(self.staging))))
                if len(self.output) > MAX_MESSAGE:
                    raise ValueError
        elif self.request is not None:
            raise ValueError
        self.request = msg

    def _read(self):
        grant = self.grant
        for offset in range(0, max(1, grant.length), BLOCK):
            yield FileData(info=grant.name, length=grant.length, uri=grant.uri,
                           buffer=grant.source[offset:offset + BLOCK])

    def _finish(self):
        if self.records.pending or self.request is None:
            raise ValueError
        grant = self.grant
        if self.method == 'writeFile':
            if len(self.staging) != grant.length:
                raise ValueError
            self.received = bytes(self.staging)
            self.responses = iter([FileStatus(length=grant.length)])
        elif self.method == 'readFile':
            if grant.source is None:
                raise PermissionError
            self.responses = self._read()
        else:
            if self.method == 'deleteFile':
                if not grant.allow_discard or self.received is None:
                    raise PermissionError
                self.received = None
            elif self.method == 'createFile':
                if grant.source is not None or self.received is not None:
                    raise PermissionError
            elif grant.source is None and self.received is None:
                raise PermissionError
            self.responses = iter([FileResult(info='success', file=grant.name)])
        self.status = 0

    def _flush(self):
        while self.stream is not None:
            if not self.output:
                response = next(self.responses, None)
                if response is None:
                    if self.status is not None:
                        self.h2.send_headers(self.stream, [('grpc-status', str(self.status))],
                                             end_stream=True)
                        self._reset()
                    return
                self.output.extend(envelope(response))
            count = min(len(self.output), self.h2.max_outbound_frame_size,
                        self.h2.local_flow_control_window(self.stream))
            if count <= 0:
                return
            self.h2.send_data(self.stream, bytes(self.output[:count]))
            del self.output[:count]

    def exchange(self, data: bytes = b'') -> bytes:
        """Donner les octets à h2 ; fermer et jeter l'instance si h2 signale une erreur."""
        if len(data) > 65536:
            raise ValueError('fragment HTTP/2 trop grand')
        for event in self.h2.receive_data(data):
            if isinstance(event, ConnectionTerminated):
                self._reset()
                return b''
            if isinstance(event, RequestReceived):
                self._start(event)
            if isinstance(event, DataReceived):
                self.h2.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
            if getattr(event, 'stream_id', None) != self.stream:
                continue
            if isinstance(event, StreamReset):
                self._reset()
            elif self.status is None:
                try:
                    if isinstance(event, DataReceived):
                        kind = FileData if self.method == 'writeFile' else FileInfo
                        for msg in self.records.feed(event.data, kind):
                            self._accept(msg)
                    elif isinstance(event, StreamEnded):
                        self._finish()
                except PermissionError:
                    self.status = 7
                except (ValueError, DecodeError):
                    self.status = 3
        self._flush()
        return self.h2.data_to_send()
