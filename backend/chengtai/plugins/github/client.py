import http.client
import json
import re
import socket
from contextlib import suppress
from math import ceil
from time import time


HOST = "api.github.com"
MAX_PAGE_BYTES = 12 * 1024 * 1024


class Failure(Exception):
    def __init__(self, code, retry_after=0):
        super().__init__(code)
        self.retry_after = retry_after


class AccessDenied(Failure):
    def __init__(self):
        super().__init__("source_unauthorized")


class Client:
    def __init__(self, secret, stopping):
        self._secret = secret
        self.stopping = stopping
        self.connection = None
        self.resume_at = 0

    def interrupt(self):
        connection = self.connection
        if connection and connection.sock:
            with suppress(OSError, AttributeError):
                connection.sock.shutdown(socket.SHUT_RDWR)

    def get(self, path, etag=None, *, missing_ok=False):
        if self.stopping.is_set():
            raise Failure("endpoint_disabled")
        remaining = ceil(self.resume_at - time())
        if remaining > 0:
            raise Failure("source_rate_limited", remaining)
        headers = {
            "User-Agent": "Chengtai",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": "Bearer " + self._secret,
        }
        if etag:
            headers["If-None-Match"] = etag
        connection = None
        try:
            connection = http.client.HTTPSConnection(HOST, timeout=15)
            self.connection = connection
            connection.connect()
            if self.stopping.is_set():
                raise Failure("endpoint_disabled")
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            return self._read(response, etag, missing_ok)
        except Failure:
            raise
        except (OSError, http.client.HTTPException):
            raise Failure("source_unavailable") from None
        except Exception:
            raise Failure("source_failed") from None
        finally:
            self.connection = None
            if connection:
                with suppress(OSError):
                    connection.close()

    def _read(self, response, etag, missing_ok):
        status = response.status
        retry = response.getheader("Retry-After", "")
        exhausted = response.getheader("X-RateLimit-Remaining") == "0"
        if exhausted:
            reset = response.getheader("X-RateLimit-Reset", "")
            self.resume_at = int(reset) if reset.isdigit() else time() + 60
        if status in (403, 429):
            if status == 429 or exhausted or retry or b"rate limit" in response.read(4096).lower():
                delay = int(retry) if retry.isdigit() else 0
                delay = max(delay, ceil(self.resume_at - time()))
                self.resume_at = time() + (delay or 60)
                raise Failure("source_rate_limited", delay or 60)
        if missing_ok and status in (404, 410):
            return None, None, False
        if status in (403, 404):
            raise AccessDenied()
        if status == 401:
            raise Failure("source_unauthorized")
        if status == 304 and etag:
            return None, etag, False
        if status != 200:
            raise Failure("source_unavailable" if status >= 500 else "source_failed")
        raw = response.read(MAX_PAGE_BYTES + 1)
        if len(raw) > MAX_PAGE_BYTES:
            raise Failure("source_failed")
        # 分页仅判断 next 标记，所有后续请求仍按配置的仓库与页码构造。
        more = bool(re.search(r'rel="next"', response.getheader("Link", "")))
        data = json.loads(raw)
        if not isinstance(data, (list, dict)):
            raise Failure("source_failed")
        return data, response.getheader("ETag"), more
