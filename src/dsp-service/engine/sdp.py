"""Découverte SDP (:10150) : répond aux QUERY du téléphone par notre ANNOUNCE.

Porté de `oconnect/protocol/sdp_responder.py` legacy. Seule adaptation : l'entête
`CSP` annonce le port SCP réellement écouté (le legacy annonçait 10151, port mort,
cf. docs/ETAT-CAST.md §« Restes »).

Découverte 17.x (`docs/SDP-17.md`, AccessoryFramework 17.101.13 + libcpkit.so) :
  * UDP : le téléphone émet ses QUERY en multicast `239.255.255.250:10150` depuis
    son socket de scan bindé `:10151` ; on répond **unicast** à l'IP source, au
    port `DSP` du QUERY (10151) ou, à défaut, au port source. On n'envoie jamais
    d'ANNOUNCE au `:10150` du téléphone (= son adverteur, qui rejette ANNOUNCE).
  * TCP serveur : `AndroidTcpProbeClient` se connecte à PC:10150 et lit un
    ANNOUNCE **sans envoyer de requête** ; on écrit donc l'ANNOUNCE dès l'accept.
    Un QUERY entrant (legacy 14/16 ou `AndroidTcpProbeClient` qui écrit) reçoit
    aussi l'ANNOUNCE déjà envoyé.
  * TCP client : `query_once()` envoie un QUERY à `téléphone:10150` et lit
    l'ANNOUNCE (sonde `/probe_devices`). On ne pousse plus d'ANNOUNCE non sollicité
    vers le téléphone (rejeté par `discovery_result_processor`).

Réglages : `DSP_SDP_UDP` (`auto` défaut : actif hors loopback ; `1` force, `0` coupe),
`DSP_SDP_MCAST_GROUP` (239.255.255.250), `DSP_SDP_UDP_PORT` (= port SDP),
`DSP_SDP_UDP_REPLY` (`unicast` défaut | `multicast` | `both`, ces deux derniers
réservés au legacy), `DSP_SDP_PUBLISH_INTERVAL` (ANNOUNCE multicast périodique,
legacy), `DSP_SDP_UNSOLICITED_ANNOUNCE=1` (compat 14/16 : autorise les ANNOUNCE
poussés/multicast ; désactivé par défaut car 17.x les rejette).
"""

from __future__ import annotations

import asyncio
import os
import socket
import struct
from typing import Callable, Optional

try:
    import fcntl
except ImportError:  # pragma: no cover — non-Linux
    fcntl = None  # type: ignore[assignment]

SDP_PORT = 10150
ACCOUNT_DIGEST = "2fe175"
MCAST_GROUP = "239.255.255.250"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def unsolicited_allowed() -> bool:
    """ANNOUNCE poussés/multicast : compat 14/16 explicite, rejetés par 17.x."""
    return os.environ.get("DSP_SDP_UNSOLICITED_ANNOUNCE", "0").strip().lower() in (
        "1", "true", "yes", "on")


def local_ipv4_interfaces() -> list[tuple[str, str]]:
    """`(nom, ipv4)` de chaque interface Linux (`SIOCGIFADDR`)."""
    if fcntl is None:
        return []
    try:
        names = [name for _idx, name in socket.if_nameindex()]
    except OSError:
        return []
    out: list[tuple[str, str]] = []
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for name in names:
            try:
                packed = fcntl.ioctl(probe.fileno(), 0x8915,
                                     struct.pack("256s", name[:15].encode()))
            except OSError:
                continue
            out.append((name, socket.inet_ntoa(packed[20:24])))
    finally:
        probe.close()
    return out


class SdpResponder:
    def __init__(self, *, device_id: str, device_name: str, device_type: int,
                 local_ip: str, csp_port: int,
                 log: Callable[[str], None],
                 on_query: Optional[Callable[[str], None]] = None) -> None:
        self.device_id = device_id.upper()
        self.device_name = device_name
        self.device_type = int(device_type)
        self.local_ip = local_ip
        self.csp_port = csp_port
        self.dsp_port = SDP_PORT
        # AD (account digest 3 octets hex) : 2fe175 valeur legacy acceptée en live ;
        # surchargeable pour coller au digest du téléphone (DSP_ACCOUNT_DIGEST).
        self.account_digest = os.environ.get("DSP_ACCOUNT_DIGEST", ACCOUNT_DIGEST).strip()
        self.log = log
        self.on_query = on_query
        self._server: Optional[asyncio.AbstractServer] = None
        self._udp_sock: Optional[socket.socket] = None
        self.phone_seen = False
        self._query_until = 0.0
        self._udp_group = MCAST_GROUP
        self._udp_port = SDP_PORT
        self.udp_port: Optional[int] = None
        self._publish_task: Optional[asyncio.Task] = None

    def announce(self) -> bytes:
        return (
            f"ANNOUNCE * HTTP/1.1\r\n"
            f'MAN: "sdp/1"\r\n'
            f"NS: scp.device\r\n"
            f"DSP: {self.dsp_port}\r\n"
            f"CSP: {self.csp_port}\r\n"
            f"DMS: 0\r\n"
            f"PDID: {self.device_id}\r\n"
            f"AD: {self.account_digest}\r\n"
            f"DT: {self.device_type}\r\n"
            f"DN: {self.device_name}\r\n"
            f"VIRTUAL_IP: {self.local_ip}\r\n"
            f"\r\n"
        ).encode()

    def query(self, reply_port: Optional[int] = None) -> bytes:
        return (
            f"QUERY * HTTP/1.1\r\n"
            f'MAN: "sdp/1"\r\n'
            f"NS: scp.device\r\n"
            f"DSP: {reply_port or self.dsp_port}\r\n"
            f"PDID: {self.device_id}\r\n"
            f"AD: {self.account_digest}\r\n"
            f"DT: {self.device_type}\r\n"
            f"DN: {self.device_name}\r\n"
            f"\r\n"
        ).encode()

    async def start(self, host: str, port: int) -> int:
        self._server = await asyncio.start_server(self._handle, host, port)
        self.dsp_port = self._server.sockets[0].getsockname()[1]
        udp_mode = os.environ.get("DSP_SDP_UDP", "auto").strip().lower()
        if udp_mode != "0" and (udp_mode == "1" or host not in LOOPBACK_HOSTS):
            self._start_udp(host)
        return self.dsp_port

    async def stop(self) -> None:
        if self._publish_task is not None:
            self._publish_task.cancel()
            self._publish_task = None
        if self._udp_sock is not None:
            try:
                asyncio.get_running_loop().remove_reader(self._udp_sock.fileno())
            except (RuntimeError, ValueError, OSError):
                pass
            try:
                self._udp_sock.close()
            except OSError:
                pass
            self._udp_sock = None
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    # --- découverte UDP multicast (docs/REVERSE-LAN-16.md §1.2/§1.6) --------
    def _start_udp(self, host: str) -> None:
        group = os.environ.get("DSP_SDP_MCAST_GROUP", MCAST_GROUP)
        port = int(os.environ.get("DSP_SDP_UDP_PORT", str(self.dsp_port)))
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        try:
            sock.bind(("0.0.0.0", port))
        except OSError as exc:
            self.log(f"[sdp] UDP {port} indisponible ({exc!r}) : découverte multicast inactive")
            sock.close()
            return
        joined: list[str] = []
        for name, ip in local_ipv4_interfaces():
            if ip.startswith("127."):
                continue
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                socket.inet_aton(group) + socket.inet_aton(ip))
                joined.append(f"{name}={ip}")
            except OSError:
                continue
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        except OSError:
            pass
        sock.setblocking(False)
        self._udp_sock = sock
        self._udp_group = group
        self._udp_port = sock.getsockname()[1]
        self.udp_port = self._udp_port
        asyncio.get_running_loop().add_reader(sock.fileno(), self._udp_ready)
        self.log(f"[sdp] UDP {port} à l'écoute, groupe {group} rejoint sur "
                 f"{', '.join(joined) or 'aucune interface'}")
        try:
            interval = float(os.environ.get("DSP_SDP_PUBLISH_INTERVAL", "0"))
        except ValueError:
            interval = 0.0
        if interval > 0:
            if unsolicited_allowed():
                self._publish_task = asyncio.ensure_future(
                    self._publish_loop(interval))
            else:
                self.log("SDP ANNOUNCE multicast périodique ignoré : 17.x rejette "
                         "les ANNOUNCE non sollicités (DSP_SDP_UNSOLICITED_ANNOUNCE=1 "
                         "pour le legacy 14/16)")

    def _udp_ready(self) -> None:
        sock = self._udp_sock
        if sock is None:
            return
        while True:
            try:
                data, addr = sock.recvfrom(65535)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            self._handle_datagram(data, addr)

    @staticmethod
    def _header_port(data: bytes, key: str) -> Optional[int]:
        marker = f"\r\n{key}:".encode()
        pos = data.find(marker)
        if pos < 0:
            if data.startswith(f"{key}:".encode()):
                pos = -1
            else:
                return None
        line_start = pos + 2 if pos >= 0 else 0
        line_end = data.find(b"\r\n", line_start)
        line = data[line_start:line_end if line_end >= 0 else len(data)]
        _, _, raw = line.partition(b":")
        try:
            port = int(raw.strip())
        except ValueError:
            return None
        return port if 0 < port < 65536 else None

    def _handle_datagram(self, data: bytes, addr) -> None:
        if data.startswith(b"QUERY"):
            dsp_port = self._header_port(data, "DSP")
            targets = self._udp_reply(addr, dsp_port) or []
            self._log_query(addr, data, targets)
            self._notify_query(addr[0])
        elif data.startswith(b"ANNOUNCE"):
            # Simple indice de présence, jamais une identité ni une autorisation.
            if (not self.phone_seen and self._query_until > asyncio.get_running_loop().time()
                    and addr[0] != self.local_ip and data.startswith(b"ANNOUNCE * HTTP/1.1\r\n")
                    and self._header_text(data, "NS") == "scp.device"
                    and self._header_text(data, "DT") == "8"):
                self.phone_seen = True
        elif data.startswith(b"SERVICE-PUBLISH"):
            # advertisement de service PTC du téléphone (second étage libcpkit) : push
            # sans réponse, rien à faire.
            return
        elif data.startswith(b"SENSELESS"):
            self.log(f"SDP SENSELESS UDP de {addr[0]}")
        elif data:
            self.log(f"SDP méthode SDP UDP non traitée de {addr[0]} ({len(data)} o.) "
                     f"head={data[:48]!r} hex={data[:200].hex()}")

    @staticmethod
    def _header_text(data: bytes, key: str) -> str:
        marker = f"\r\n{key}:".encode()
        pos = data.find(marker)
        if pos < 0:
            return ""
        start = pos + len(marker)
        end = data.find(b"\r\n", start)
        return data[start:end if end >= 0 else len(data)].decode("utf-8", "replace").strip()

    def _log_query(self, addr, data: bytes, targets) -> None:
        summary = " ".join(
            f"{key}={self._header_text(data, key)}"
            for key in ("NS", "DSP", "CSP", "PDID", "AD", "DT", "DN", "VIRTUAL_IP")
            if self._header_text(data, key))
        cache = getattr(self, "_udp_seen", None)
        if cache is None:
            cache = self._udp_seen = {}
        dest = ",".join(f"{host}:{port}" for host, port in targets) or "aucune"
        self.log(f"SDP QUERY UDP de {addr[0]}:{addr[1]} ({summary or 'sans champs'}, "
                 f"{len(data)} o.) -> ANNOUNCE vers {dest} ({self.device_name})")
        if addr[0] not in cache:
            cache[addr[0]] = True
            self.log(f"SDP QUERY UDP {addr[0]} brut hex={data[:250].hex()}")

    def _udp_reply(self, addr, dsp_port: Optional[int] = None) -> Optional[list]:
        sock = self._udp_sock
        if sock is None:
            return None
        mode = os.environ.get("DSP_SDP_UDP_REPLY", "unicast").strip().lower()
        if mode != "unicast" and not unsolicited_allowed():
            self.log(f"SDP ANNOUNCE UDP mode {mode!r} ignoré : 17.x rejette les "
                     "ANNOUNCE non sollicités (DSP_SDP_UNSOLICITED_ANNOUNCE=1 pour "
                     "le legacy 14/16)")
            mode = "unicast"
        targets: list[tuple[str, int]] = []
        if mode in ("unicast", "both"):
            for port in (dsp_port, addr[1]):
                if port and (addr[0], port) not in targets:
                    targets.append((addr[0], port))
        if mode in ("multicast", "both"):
            targets.append((self._udp_group, self._udp_port))
        payload = self.announce()
        for host, port in targets:
            try:
                if host == self._udp_group:
                    self._select_multicast_iface(sock)
                else:
                    sock.sendto(payload, (host, port))
            except OSError as exc:
                self.log(f"SDP ANNOUNCE UDP vers {host}:{port} échec : {exc!r}")
        return targets

    def _select_multicast_iface(self, sock: socket.socket) -> None:
        """`IP_MULTICAST_IF` : route le multicast par l'IP LAN annoncée (VIRTUAL_IP)."""
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                            socket.inet_aton(self.local_ip))
        except OSError:
            pass

    def stop_query(self) -> None:
        self._query_until = 0.0
        self.phone_seen = False

    def query_multicast(self) -> bool:
        sock = self._udp_sock
        if sock is None:
            return False
        try:
            # Ne jamais basculer sur une autre interface si le Wi-Fi disparaît.
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                            socket.inet_aton(self.local_ip))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 0)
            sock.sendto(self.query(self.udp_port), (self._udp_group, self._udp_port))
        except OSError as exc:
            self.log(f"SDP QUERY multicast échoué : {exc!r}")
            return False
        self._query_until = asyncio.get_running_loop().time() + 5
        return True

    def announce_multicast(self) -> bool:
        """Émet un ANNOUNCE sur le groupe multicast SDP (legacy 14/16 seulement)."""
        if not unsolicited_allowed():
            self.log("SDP ANNOUNCE multicast ignoré : 17.x rejette les ANNOUNCE "
                     "non sollicités (DSP_SDP_UNSOLICITED_ANNOUNCE=1 pour le legacy)")
            return False
        sock = self._udp_sock
        if sock is None:
            return False
        try:
            self._select_multicast_iface(sock)
            sock.sendto(self.announce(), (self._udp_group, self._udp_port))
        except OSError as exc:
            self.log(f"SDP ANNOUNCE multicast échoué : {exc!r}")
            return False
        self.log(f"SDP ANNOUNCE multicast envoyé à {self._udp_group}:{self._udp_port}")
        return True

    async def _publish_loop(self, interval: float) -> None:
        while True:
            try:
                self.announce_multicast()
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                return

    def _notify_query(self, ip: str) -> None:
        if self.on_query is None:
            return
        try:
            self.on_query(ip)
        except Exception as exc:  # noqa: BLE001 — un abonné ne casse pas SDP
            self.log(f"SDP on_query en échec : {exc!r}")

    async def _handle(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("?", 0)
        try:
            writer.write(self.announce())
            await writer.drain()
            self.log(f"SDP TCP de {peer[0]} -> ANNOUNCE ({self.device_name})")
            self._notify_query(peer[0])
            try:
                data = await asyncio.wait_for(reader.read(8192), 1.0)
            except (asyncio.TimeoutError, OSError):
                data = b""
            if data.startswith(b"QUERY"):
                pass
            elif data.startswith(b"SENSELESS"):
                self.log(f"SDP SENSELESS de {peer[0]}")
            elif data:
                self.log(f"SDP requête TCP de {peer[0]} non traitée "
                         f"({len(data)} o.) head={data[:48]!r}")
        except OSError:
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def query_once(self, host: str, port: int = SDP_PORT,
                         timeout: float = 3.0) -> Optional[bytes]:
        """Sonde TCP 17.x : envoie QUERY à `host:port`, lit l'ANNOUNCE."""
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout)
        except (OSError, asyncio.TimeoutError) as exc:
            self.log(f"SDP QUERY TCP vers {host}:{port} échec : {exc!r}")
            return None
        try:
            writer.write(self.query())
            await writer.drain()
            data = await asyncio.wait_for(reader.read(8192), timeout)
        except (OSError, asyncio.TimeoutError) as exc:
            self.log(f"SDP QUERY TCP vers {host}:{port} échec : {exc!r}")
            return None
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass
        if not data.startswith(b"ANNOUNCE"):
            self.log(f"SDP QUERY TCP vers {host}:{port} : réponse inattendue "
                     f"({len(data)} o.) head={data[:48]!r}")
            return None
        self.log(f"SDP QUERY TCP vers {host}:{port} -> ANNOUNCE ({len(data)} o.)")
        return data

    @staticmethod
    def parse_announce(data: bytes) -> dict:
        fields = {}
        for key in ("NS", "DSP", "CSP", "DMS", "PDID", "AD", "DT", "DN",
                    "VIRTUAL_IP"):
            value = SdpResponder._header_text(data, key)
            if value:
                fields[key] = value
        return fields

    async def announce_once(self, host: str, port: int = SDP_PORT) -> bool:
        """Pousse un ANNOUNCE vers `host:port` (legacy 14/16 uniquement)."""
        if not unsolicited_allowed():
            self.log(f"SDP ANNOUNCE vers {host}:{port} ignoré : 17.x rejette "
                     "les ANNOUNCE non sollicités (DSP_SDP_UNSOLICITED_ANNOUNCE=1 "
                     "pour le legacy 14/16)")
            return False
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), 3)
        except (OSError, asyncio.TimeoutError) as exc:
            self.log(f"SDP ANNOUNCE vers {host}:{port} échec : {exc!r}")
            return False
        try:
            writer.write(self.announce())
            await writer.drain()
        except OSError as exc:
            self.log(f"SDP ANNOUNCE vers {host}:{port} échec : {exc!r}")
            return False
        finally:
            writer.close()
        self.log(f"SDP ANNOUNCE envoyé à {host}:{port}")
        return True


def free_port() -> int:
    """Port TCP libre (tests)."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
