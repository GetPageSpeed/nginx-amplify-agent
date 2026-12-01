import logging
import socket
import threading
import time
import ujson
import zlib
from urllib.parse import quote, unquote, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection
from urllib3.connectionpool import HTTPConnectionPool

from amplify.agent import Singleton
from amplify.agent.common.context import context

requests.packages.urllib3.disable_warnings()
"""

1. WHY DO YOU DISABLE THIS WARNING?
We don't want to show you redundant messages.


2. IS IT A REAL PROBLEM?
No. It is not a real problem.
It's just a notification that urllib3 uses standard Python SSL library.


3. GIVE ME MORE DETAILS!
By default, urllib3 uses the standard library’s ssl module.
Unfortunately, there are several limitations which are addressed by PyOpenSSL.

In order to work with Python OpenSSL bindings urllib3 needs
requests[security] to be installed, which contains cryptography,
pyopenssl and other modules.

The problem is we CAN'T ship this agent with built-in OpenSSL & cryptography.
You can install those libs manually and enable warnings back.

More details: https://urllib3.readthedocs.org/en/latest/security.html#pyopenssl

"""


__author__ = "Mike Belov"
__copyright__ = "Copyright (C) Nginx, Inc. All rights reserved."
__license__ = ""
__maintainer__ = "Mike Belov"
__email__ = "dedm@nginx.com"


UNIX_SCHEME = "http+unix://"


def unix_url(socket_path, uri="/"):
    """
    Builds an http+unix:// url for an HTTP endpoint served on a unix socket

    :param socket_path: str path of the socket, e.g. /run/nginx-status.sock
    :param uri: str request uri, e.g. /nginx_status
    :return: str url
    """
    if not uri.startswith("/"):
        uri = "/" + uri
    return "{}{}{}".format(UNIX_SCHEME, quote(socket_path, safe=""), uri)


class UnixHTTPConnection(HTTPConnection):
    def __init__(self, socket_path, *args, **kwargs):
        super().__init__("localhost", *args, **kwargs)
        self.socket_path = socket_path

    def _new_conn(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # urllib3 passes a sentinel object when no timeout was given
        if isinstance(self.timeout, (int, float)):
            sock.settimeout(self.timeout)
        sock.connect(self.socket_path)
        return sock


class UnixHTTPConnectionPool(HTTPConnectionPool):
    def __init__(self, socket_path, **kwargs):
        super().__init__("localhost", **kwargs)
        self.socket_path = socket_path

    def _new_conn(self):
        return UnixHTTPConnection(self.socket_path, timeout=self.timeout.connect_timeout)


class UnixAdapter(HTTPAdapter):
    """
    Lets requests talk to http+unix://<url-quoted socket path>/<uri>, so a
    stub_status or API location on "listen unix:..." can be polled.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pools = {}
        self._pools_lock = threading.Lock()

    def _pool(self, url):
        socket_path = unquote(urlparse(url).netloc)
        with self._pools_lock:
            pool = self._pools.get(socket_path)
            if pool is None:
                pool = self._pools[socket_path] = UnixHTTPConnectionPool(socket_path)
            return pool

    # requests >= 2.32.2
    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        return self._pool(request.url)

    # older requests (system python3-requests on old distros)
    def get_connection(self, url, proxies=None):
        return self._pool(url)

    def request_url(self, request, proxies):
        return request.path_url

    def close(self):
        with self._pools_lock:
            for pool in self._pools.values():
                pool.close()
            self._pools = {}
        super().close()


class HTTPClient(Singleton):
    def __init__(self):
        config = context.app_config
        self.timeout = float(config["cloud"]["api_timeout"])
        self.verify_ssl_cert = config["cloud"]["verify_ssl_cert"]
        self.gzip = int(config["cloud"]["gzip"])
        self.session = None
        self.url = None

        self.proxies = config.get("proxies")  # Support old configs which don't have 'proxies' section
        if self.proxies and self.proxies.get("https", "") == "":
            self.proxies = None  # Pass None to trigger requests default scraping of environment variables

        self.update_cloud_url()

        logging.getLogger("requests").setLevel(logging.WARNING)

    def update_cloud_url(self):
        config = context.app_config
        self.url = "{}/{}".format(config["cloud"]["api_url"], config["credentials"]["api_key"])
        self.session = requests.Session()
        # local sockets: no proxies, and no proxy-bypass lookups that would
        # try to resolve the quoted socket path as a hostname
        self.unix_session = requests.Session()
        self.unix_session.trust_env = False
        self.unix_session.mount(UNIX_SCHEME, UnixAdapter())
        self.session.headers.update(
            {
                "Content-Type": "application/json",
                "User-Agent": f"nginx-{context.agent_name}-agent/{context.version}",
            }
        )
        if self.gzip:
            self.session.headers.update({"Content-Encoding": "gzip"})

    def make_request(self, location, method, data=None, timeout=None, json=True, log=True):
        url = location if location.startswith("http") else f"{self.url}/{location}"
        timeout = timeout if timeout is not None else self.timeout
        payload = ujson.encode(data) if data else "{}"
        if self.gzip:
            payload = zlib.compress(bytearray(payload, encoding="utf8"), self.gzip)

        start_time = time.time()
        result, http_code, request_id = "", 500, None
        try:
            if url.startswith(UNIX_SCHEME):
                r = self.unix_session.get(url, timeout=timeout)
            elif method == "get":
                r = self.session.get(url, timeout=timeout, verify=self.verify_ssl_cert, proxies=self.proxies)
            else:
                r = self.session.post(
                    url, data=payload, timeout=timeout, verify=self.verify_ssl_cert, proxies=self.proxies
                )
            http_code = r.status_code
            r.raise_for_status()
            result = r.json() if json else r.text
            request_id = r.headers.get("X-Amplify-ID", None)
            return result
        except Exception as e:
            if log:
                context.log.error(f'failed {method.upper()} "{url}", exception: "{str(e)}"')
                context.log.debug("", exc_info=True)
            raise e
        finally:
            end_time = time.time()
            log_method = context.log.info if log else context.log.debug
            context.log.debug(result)
            log_method(
                f"[{request_id}] {method} {url} {http_code} {len(payload)} {len(result)} {end_time - start_time:.3f}"
            )

    def post(self, url, data=None, timeout=None, json=True):
        return self.make_request(url, "post", data=data, timeout=timeout, json=json)

    def get(self, url, timeout=None, json=True, log=True):
        return self.make_request(url, "get", timeout=timeout, json=json, log=log)


def resolve_uri(uri):
    """
    Resolves uri if it's not absolute

    :param uri: str uri
    :return: str url
    """
    if uri.startswith("unix:"):
        # nginx proxy_pass style: unix:/path/to.sock:/uri
        socket_path, _, path = uri[len("unix:") :].partition(":")
        return unix_url(socket_path, path or "/")
    if not (uri.startswith("http://") or uri.startswith("https://") or uri.startswith(UNIX_SCHEME)):
        return f"127.0.0.1{uri}"
    else:
        return uri
