"""
stub_status / API over a unix socket (listen unix:/path.sock).

Neither this agent nor upstream nginx-amplify-agent could poll a status
location served only on a unix socket: _parse_listen split "unix:/x.sock" as
host:port and the http client spoke TCP only. Requested by a customer on
2026-12-01.
"""

import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import UnixStreamServer
from unittest import mock

import pytest
import requests

from amplify.agent.common.util import http
from amplify.agent.objects.nginx.config import config as nginx_config

STUB_BODY = "Active connections: 1 \nserver accepts handled requests\n 5 5 9 \nReading: 0 Writing: 1 Waiting: 0 \n"


class _UnixHTTPServer(UnixStreamServer, HTTPServer):
    def server_bind(self):
        UnixStreamServer.server_bind(self)
        self.server_name, self.server_port = "localhost", 0


class _StubHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = (STUB_BODY if self.path == "/nginx_status" else "nope").encode()
        self.send_response(200 if self.path == "/nginx_status" else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

    def address_string(self):
        return "unix"


@pytest.fixture
def stub_socket():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "nginx-status.sock")
    srv = _UnixHTTPServer(path, _StubHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield path
    srv.shutdown()
    srv.server_close()
    os.unlink(path)
    os.rmdir(d)


def _session():
    s = requests.Session()
    s.trust_env = False
    s.mount(http.UNIX_SCHEME, http.UnixAdapter())
    return s


# U1: the adapter really speaks HTTP over AF_UNIX
def test_unix_adapter_get(stub_socket):
    r = _session().get(http.unix_url(stub_socket, "/nginx_status"), timeout=2)
    assert r.status_code == 200
    assert "Active connections" in r.text


def test_unix_adapter_reuses_pool_and_404(stub_socket):
    s = _session()
    url = http.unix_url(stub_socket, "/other")
    assert s.get(url, timeout=2).status_code == 404
    assert s.get(url, timeout=2).status_code == 404


def test_unix_url_quotes_path():
    assert http.unix_url("/run/a b.sock", "/st") == "http+unix://%2Frun%2Fa%20b.sock/st"
    assert http.unix_url("/run/x.sock", "st") == "http+unix://%2Frun%2Fx.sock/st"


# U3: agent.conf override in nginx proxy_pass style
@pytest.mark.parametrize(
    "uri,want",
    [
        ("unix:/run/s.sock:/nginx_status", "http+unix://%2Frun%2Fs.sock/nginx_status"),
        ("unix:/run/s.sock", "http+unix://%2Frun%2Fs.sock/"),
        ("http+unix://%2Frun%2Fs.sock/st", "http+unix://%2Frun%2Fs.sock/st"),
        ("/nginx_status", "127.0.0.1/nginx_status"),
        ("http://127.0.0.1:81/st", "http://127.0.0.1:81/st"),
    ],
)
def test_resolve_uri(uri, want):
    assert http.resolve_uri(uri) == want


def _config():
    cfg = nginx_config.NginxConfig.__new__(nginx_config.NginxConfig)
    cfg.prefix = "/etc/nginx"
    for attr in (
        "stub_status_urls",
        "plus_status_external_urls",
        "plus_status_internal_urls",
        "api_external_urls",
        "api_internal_urls",
    ):
        setattr(cfg, attr, [])
    cfg.access_logs, cfg.log_formats = {}, {}
    return cfg


def _server(listen, directive="stub_status", location="/nginx_status"):
    return [
        {
            "directive": "server",
            "args": [],
            "block": [
                {"directive": "listen", "args": [listen]},
                {"directive": "server_name", "args": ["example.com"]},
                {
                    "directive": "location",
                    "args": [location],
                    "block": [
                        {"directive": directive, "args": []},
                    ],
                },
            ],
        }
    ]


# U2: listen unix: + stub_status location -> http+unix url
def test_discovers_stub_status_on_unix_listen():
    cfg = _config()
    with mock.patch.object(nginx_config, "context"):
        cfg._collect_data(_server("unix:/run/nginx-status.sock"))
    assert cfg.stub_status_urls == ["http+unix://%2Frun%2Fnginx-status.sock/nginx_status"]


def test_unix_api_is_internal_only():
    cfg = _config()
    with mock.patch.object(nginx_config, "context"):
        cfg._collect_data(_server("unix:/run/api.sock", directive="api", location="/api"))
    assert cfg.api_internal_urls == ["http+unix://%2Frun%2Fapi.sock/api"]
    assert cfg.api_external_urls == []


# U5: TCP listens are unchanged
def test_tcp_listen_unchanged():
    cfg = _config()
    with mock.patch.object(nginx_config, "context"):
        cfg._collect_data(_server("127.0.0.1:8080"))
    assert cfg.stub_status_urls == ["http://127.0.0.1:8080/nginx_status"]
    assert cfg._parse_listen("*:80") == ("127.0.0.1", "80")
    assert cfg._parse_listen("unix:/run/x.sock") == ("unix:/run/x.sock", None)


def test_http_client_routes_unix_urls(stub_socket):
    client = http.HTTPClient.__new__(http.HTTPClient)
    client.gzip, client.timeout, client.verify_ssl_cert, client.proxies = 0, 2, False, None
    with mock.patch.object(http, "context"):
        client.update_cloud_url()
        body = client.get(http.unix_url(stub_socket, "/nginx_status"), json=False, log=False)
    assert "Active connections" in body


# U4: the prober tries an http+unix url as is, without http/https variants
def test_prober_keeps_unix_url():
    from amplify.agent.objects.nginx import object as nginx_object

    seen = []

    def fake_get(url, **kwargs):
        seen.append(url)
        return STUB_BODY

    obj = nginx_object.NginxObject.__new__(nginx_object.NginxObject)
    url = "http+unix://%2Frun%2Fs.sock/nginx_status"
    with mock.patch.object(nginx_object, "context") as ctx:
        ctx.http_client.get.side_effect = fake_get
        got = obj._NginxObject__get_alive_status([url])
    assert got == url
    assert seen == [url]
