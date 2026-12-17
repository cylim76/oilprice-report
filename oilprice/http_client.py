from __future__ import annotations

import socket
import ssl
import time
from dataclasses import dataclass
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPSHandler, HTTPCookieProcessor, Request, build_opener

import certifi


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes
    url: str


class HttpRequestError(RuntimeError):
    pass


def _verified_ssl_context() -> ssl.SSLContext:
    """Use both the OS trust store and certifi's maintained public CA bundle."""
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    return context


class HttpClient:
    def __init__(self, *, timeout: int = 30, attempts: int = 3):
        self.timeout = timeout
        self.attempts = attempts
        self._opener = build_opener(
            HTTPSHandler(context=_verified_ssl_context()),
            HTTPCookieProcessor(CookieJar()),
        )

    def get(self, url: str, *, params=None, headers=None) -> HttpResponse:
        if params:
            url = f"{url}?{urlencode(params, doseq=True)}"
        return self._request(Request(url, headers=self._headers(headers), method="GET"))

    def post_form(self, url: str, *, fields, headers=None) -> HttpResponse:
        data = urlencode(fields, doseq=True).encode("ascii")
        request_headers = self._headers(headers)
        request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        return self._request(Request(url, data=data, headers=request_headers, method="POST"))

    def _request(self, request: Request) -> HttpResponse:
        last_error: Exception | None = None
        for attempt in range(1, self.attempts + 1):
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    return HttpResponse(
                        status=int(response.status),
                        headers={key.lower(): value for key, value in response.headers.items()},
                        body=response.read(),
                        url=response.geturl(),
                    )
            except HTTPError as exc:
                body = exc.read()
                if exc.code < 500 or attempt >= self.attempts:
                    message = body[:500].decode("utf-8", errors="replace")
                    raise HttpRequestError(f"HTTP {exc.code}: {message}") from exc
                last_error = exc
            except (URLError, TimeoutError, socket.timeout, ConnectionError) as exc:
                last_error = exc
                if attempt >= self.attempts:
                    break
            time.sleep(min(2 ** (attempt - 1), 5))
        raise HttpRequestError(f"HTTP request failed after {self.attempts} attempts: {last_error}")

    @staticmethod
    def _headers(values=None) -> dict[str, str]:
        headers = {
            "Accept": "*/*",
            "User-Agent": "GERP-OilPrice-RPA/1.0",
        }
        headers.update(values or {})
        return headers
