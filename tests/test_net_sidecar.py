"""Egress sidecar: public-only address policy and both relay modes (no Docker)."""
import socket
import socketserver
import threading

import pytest

from backend.sandbox import net_sidecar as ns


def _echo_server():
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            data = self.request.recv(4096)
            if data:
                self.request.sendall(b"echo:" + data)

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _proxy_server():
    server = ns._ProxyServer(("127.0.0.1", 0), ns._ProxyHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _recv_until_closed(sock, limit=65536):
    data = b""
    while len(data) < limit:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


class TestAddressPolicy:
    @pytest.mark.parametrize("addr", [
        "8.8.8.8", "1.1.1.1", "2606:4700:4700::1111",
    ])
    def test_public_addresses_allowed(self, addr):
        assert ns.is_public_address(ns.ipaddress.ip_address(addr))

    @pytest.mark.parametrize("addr", [
        "127.0.0.1", "10.0.0.1", "192.168.1.5", "172.16.0.1",
        "169.254.169.254",   # link-local / cloud metadata
        "0.0.0.0", "224.0.0.1", "::1", "fe80::1", "fc00::1",
    ])
    def test_non_public_addresses_blocked(self, addr):
        assert not ns.is_public_address(ns.ipaddress.ip_address(addr))

    @pytest.mark.parametrize("host", [
        "127.0.0.1", "localhost", "10.0.0.1", "169.254.169.254", "::1",
    ])
    def test_resolve_public_rejects_local_targets(self, host):
        assert ns.resolve_public(host, 80) is None

    def test_resolve_public_accepts_a_public_literal(self):
        target = ns.resolve_public("8.8.8.8", 53)
        assert target is not None
        family, sockaddr = target
        assert family == socket.AF_INET and sockaddr[0] == "8.8.8.8"

    def test_one_private_answer_poisons_the_whole_host(self, monkeypatch):
        infos = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
        ]
        monkeypatch.setattr(ns.socket, "getaddrinfo", lambda *a, **k: infos)
        assert ns.resolve_public("rebind.example", 80) is None

    def test_connect_public_refuses_loopback(self):
        assert ns.connect_public("127.0.0.1", 9) is None


class TestHttpProxy:
    def test_connect_to_a_local_target_is_403(self):
        server = _proxy_server()
        try:
            s = socket.create_connection(server.server_address, timeout=5)
            s.sendall(b"CONNECT 127.0.0.1:1234 HTTP/1.1\r\nHost: x\r\n\r\n")
            assert b"403 Forbidden" in s.recv(4096)
            s.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_absolute_uri_to_metadata_is_403(self):
        server = _proxy_server()
        try:
            s = socket.create_connection(server.server_address, timeout=5)
            s.sendall(b"GET http://169.254.169.254/latest/meta-data HTTP/1.1\r\n"
                      b"Host: 169.254.169.254\r\n\r\n")
            assert b"403 Forbidden" in s.recv(4096)
            s.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_connect_relays_when_the_target_is_allowed(self, monkeypatch):
        echo = _echo_server()
        proxy = _proxy_server()
        monkeypatch.setattr(
            ns, "connect_public",
            lambda host, port: socket.create_connection(echo.server_address, timeout=5))
        try:
            s = socket.create_connection(proxy.server_address, timeout=5)
            s.sendall(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com\r\n\r\n")
            assert b"200 Connection Established" in s.recv(4096)
            s.sendall(b"hello")
            assert s.recv(4096) == b"echo:hello"
            s.close()
        finally:
            proxy.shutdown()
            proxy.server_close()
            echo.shutdown()
            echo.server_close()

    def test_plain_http_is_rewritten_to_origin_form(self, monkeypatch):
        echo = _echo_server()
        proxy = _proxy_server()
        monkeypatch.setattr(
            ns, "connect_public",
            lambda host, port: socket.create_connection(echo.server_address, timeout=5))
        try:
            s = socket.create_connection(proxy.server_address, timeout=5)
            s.sendall(b"GET http://example.com/a?b=1 HTTP/1.1\r\nHost: example.com\r\n\r\n")
            data = _recv_until_closed(s)
            assert data.startswith(b"echo:GET /a?b=1 HTTP/1.1")
            s.close()
        finally:
            proxy.shutdown()
            proxy.server_close()
            echo.shutdown()
            echo.server_close()


class TestHttpProxyForwardArgs:
    def test_forward_args_wire_the_tcp_forwarder(self, monkeypatch):
        seen = {}
        monkeypatch.setattr(
            ns, "serve_proxy",
            lambda port, forward=None: seen.update(port=port, forward=forward))
        rc = ns.main(["http-proxy", "--port", "8888", "--forward-listen", "1234",
                      "--forward-target-host", "host.docker.internal",
                      "--forward-target-port", "1234"])
        assert rc == 0
        assert seen == {"port": 8888,
                        "forward": (1234, "host.docker.internal", 1234)}


class TestTcpForward:
    def test_forwards_only_to_the_configured_target(self):
        echo = _echo_server()
        server = ns._ForwardServer(("127.0.0.1", 0), ns._ForwardHandler,
                                   tuple(echo.server_address))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            s = socket.create_connection(server.server_address, timeout=5)
            s.sendall(b"ping")
            assert s.recv(4096) == b"echo:ping"
            s.close()
        finally:
            server.shutdown()
            server.server_close()
            echo.shutdown()
            echo.server_close()
