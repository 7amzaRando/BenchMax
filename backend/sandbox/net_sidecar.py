#!/usr/bin/env python
"""Egress sidecars that run INSIDE a Docker container (mounted read-only).

Two modes, both used to give a benchmark container exactly one network path
instead of the default Docker bridge (which reaches the host and the LAN):

``http-proxy``
    A minimal HTTP/HTTPS proxy for BigCodeBench. It resolves the requested
    host once, rejects every non-public address (loopback, private, link-local,
    reserved, multicast, unspecified - so the host, LAN and cloud metadata are
    unreachable), then connects to the validated IP. Plain-HTTP requests
    (absolute-URI) and ``CONNECT`` tunnels are both relayed.

``tcp-forward``
    A dumb TCP forwarder for Aider Polyglot (Native): the internal network has
    no route anywhere, and this sidecar (attached to the internal network AND a
    routable one) forwards only to the one configured model endpoint.

This file is deliberately standalone (stdlib only, no backend imports): the
container mounts just this script. Never run it on the host.
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import select
import socket
import socketserver
import sys
import threading
from typing import Optional, Tuple

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("benchmax.net_sidecar")


def is_public_address(addr) -> bool:
    """Same policy as the app's SSRF guard (backend/ops/providers.py).

    is_global (not just not-is_private): CGNAT 100.64/10 covers Tailscale and
    cloud metadata endpoints, and NAT64 64:ff9b::/96 must stay reachable.
    """
    return bool(addr.is_global and not addr.is_multicast)


def resolve_public(host: str, port: int) -> Optional[Tuple[int, tuple]]:
    """Resolve ``host`` and return one validated (family, sockaddr).

    Every resolved address must be public; a host that resolves to even one
    private address is rejected (DNS-rebinding style answers never get a
    partial pass). The caller connects to the returned address directly, so
    the validation and the connection see the same answer.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError):
        return None
    if not infos:
        return None
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            return None
        if not is_public_address(addr):
            return None
    family, _, _, _, sockaddr = infos[0]
    return family, sockaddr


def connect_public(host: str, port: int) -> Optional[socket.socket]:
    target = resolve_public(host, port)
    if target is None:
        return None
    family, sockaddr = target
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(30)
    try:
        sock.connect(sockaddr)
    except OSError:
        sock.close()
        return None
    sock.settimeout(None)
    return sock


def pump(a: socket.socket, b: socket.socket) -> None:
    """Relay bytes both ways until both sides finish.

    No idle timeout: a model that thinks for minutes before its first token
    is a healthy long-lived connection, not a dead one (the old 300s select
    timeout cut it). EOF on one side half-closes the peer's write direction
    so data still flowing the other way drains instead of being dropped.
    """
    open_sides = {a, b}
    try:
        while open_sides:
            readable, _, _ = select.select(list(open_sides), [], [])
            for src in readable:
                data = src.recv(65536)
                dst = b if src is a else a
                if not data:
                    open_sides.discard(src)
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    continue
                dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.close()
            except OSError:
                pass


def _read_head(sock: socket.socket, limit: int = 65536) -> bytes:
    """Read exactly the request head (through the blank line), no read-ahead.

    Bounded by a socket timeout: a client that connects and sends nothing
    (slow-loris) must not tie up a handler thread forever.
    """
    data = b""
    sock.settimeout(30)
    try:
        while b"\r\n\r\n" not in data and b"\n\n" not in data:
            chunk = sock.recv(1)
            if not chunk:
                break
            data += chunk
            if len(data) > limit:
                break
    except OSError:
        return data
    return data


class _ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        client = self.request
        head = _read_head(client)
        if not head:
            return
        lines = head.split(b"\r\n") if b"\r\n" in head else head.split(b"\n")
        try:
            method, target, version = lines[0].decode("latin-1").split()
        except ValueError:
            return
        headers = [ln for ln in lines[1:] if ln]

        if method.upper() == "CONNECT":
            host, _, port_s = target.partition(":")
            try:
                port = int(port_s or 443)
            except ValueError:
                client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                return
            upstream = connect_public(host, port)
            if upstream is None:
                client.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                return
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            pump(client, upstream)
            return

        # Plain HTTP: the client sent an absolute URI.
        from urllib.parse import urlsplit
        parsed = urlsplit(target)
        if not parsed.hostname:
            return
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError:  # malformed port in the absolute URI
            client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
            return
        upstream = connect_public(parsed.hostname, port)
        if upstream is None:
            client.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            return
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        request = f"{method} {path} {version}\r\n".encode("latin-1")
        request += b"\r\n".join(headers) + b"\r\n\r\n"
        upstream.sendall(request)
        pump(client, upstream)


class _ProxyServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _ForwardHandler(socketserver.BaseRequestHandler):
    target: Tuple[str, int] = ("127.0.0.1", 1234)

    def handle(self) -> None:
        try:
            upstream = socket.create_connection(self.target, timeout=30)
            upstream.settimeout(None)
        except OSError:
            return
        pump(self.request, upstream)


class _ForwardServer(_ProxyServer):
    def __init__(self, addr, handler, target):
        class _Bound(_ForwardHandler):
            pass
        _Bound.target = target
        super().__init__(addr, _Bound)


def serve_proxy(port: int, forward: Optional[Tuple[int, str, int]] = None) -> None:
    """Serve the public-only HTTP proxy, optionally plus one TCP forwarder.

    Aider Polyglot (Native) needs both: dependency downloads (cargo/npm/
    gradle) go through the proxy, while the model endpoint is reached through
    the forwarder (it is usually on the host, which the proxy refuses).
    """
    if forward:
        listen, host, target = forward
        fwd = _ForwardServer(("0.0.0.0", listen), _ForwardHandler, (host, target))
        threading.Thread(target=fwd.serve_forever, daemon=True).start()
        logger.info("READY forward :%d -> %s:%d", listen, host, target)
    with _ProxyServer(("0.0.0.0", port), _ProxyHandler) as server:
        logger.info("READY proxy :%d", port)
        server.serve_forever()


def serve_forward(listen_port: int, target_host: str, target_port: int) -> None:
    with _ForwardServer(("0.0.0.0", listen_port), _ForwardHandler,
                        (target_host, target_port)) as server:
        logger.info("READY forward :%d -> %s:%d", listen_port, target_host, target_port)
        server.serve_forever()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    proxy = sub.add_parser("http-proxy")
    proxy.add_argument("--port", type=int, default=8888)
    proxy.add_argument("--forward-listen", type=int, default=0,
                       help="also forward this TCP port (0 = proxy only)")
    proxy.add_argument("--forward-target-host", default="")
    proxy.add_argument("--forward-target-port", type=int, default=0)
    forward = sub.add_parser("tcp-forward")
    forward.add_argument("--listen", type=int, required=True)
    forward.add_argument("--target-host", required=True)
    forward.add_argument("--target-port", type=int, required=True)
    return parser


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.mode == "http-proxy":
            forward = None
            if args.forward_listen and args.forward_target_host:
                forward = (args.forward_listen, args.forward_target_host,
                           args.forward_target_port)
            serve_proxy(args.port, forward)
        else:
            serve_forward(args.listen, args.target_host, args.target_port)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
