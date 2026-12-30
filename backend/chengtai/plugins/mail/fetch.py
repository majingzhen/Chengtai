import imaplib
import re
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from threading import Event, Thread

from .parse import parse


MAX_BYTES = 10 * 1024 * 1024
MAX_MESSAGES = 200
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
CONNECTIONS = ThreadPoolExecutor(thread_name_prefix="source_connect")


class _Failure(Exception):
    pass


def _close_late_connection(future):
    with suppress(Exception):
        future.result().shutdown()


def _ok(result):
    if result[0] != "OK":
        raise _Failure("source_unavailable")
    return result[1]


def _read(connection, uid, account):
    metadata = _ok(connection.uid("FETCH", str(uid), "(RFC822.SIZE INTERNALDATE)"))
    header = next(line for line in metadata if isinstance(line, bytes) and b"RFC822.SIZE" in line)
    size = int(re.search(rb"RFC822\.SIZE (\d+)", header)[1])
    stamp = re.search(rb'INTERNALDATE "([^"]+)"', header)[1].decode("ascii").replace("-", " ", 2)
    received = parsedate_to_datetime(stamp)
    oversized = size > MAX_BYTES
    field = "(BODY.PEEK[HEADER])" if oversized else "(BODY.PEEK[])"
    parts = _ok(connection.uid("FETCH", str(uid), field))
    raw = next(part[1] for part in parts if isinstance(part, tuple) and isinstance(part[1], bytes))
    return parse(raw, account, received, oversized=oversized)


def _quote(value):
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


class Receiver:
    def __init__(self, config, secret, state):
        self.host = config["host"]
        self.port = config["port"]
        self.account = config["address"]
        self.folder = config["folder"]
        self.interval = config["poll_seconds"]
        self.days = config["lookback_days"]
        self._secret = secret
        self.progress = state
        self.stopping = Event()
        self.active_socket = None
        self.thread = None
        self.conflicts = 0
        self.status = dict(state="stopped", last_ok_at=None, error_code=None)

    def _tls_context(self):
        context = ssl.create_default_context()
        wrap = context.wrap_socket

        # IMAP4_SSL 构造时就会握手并等候欢迎语，停用需要提前取得套接字。
        def wrap_socket(sock, *, server_hostname):
            secured = wrap(sock, server_hostname=server_hostname, do_handshake_on_connect=False)
            self.active_socket = secured
            try:
                if self.stopping.is_set():
                    raise _Failure("endpoint_disabled")
                secured.do_handshake()
                return secured
            except Exception:
                secured.close()
                raise

        context.wrap_socket = wrap_socket
        return context

    def _connect(self):
        # 系统解析和 TCP 建连期间还没有可中断的套接字。共享连接池只做建连，登录留在收取线程。
        pending = CONNECTIONS.submit(imaplib.IMAP4_SSL, self.host, self.port,
                                     ssl_context=self._tls_context(), timeout=30)
        while not wait([pending], timeout=0.1).done:
            if self.stopping.is_set():
                if not pending.cancel():
                    pending.add_done_callback(_close_late_connection)
                raise _Failure("endpoint_disabled")
        return pending.result()

    @contextmanager
    def _session(self):
        connection = None
        try:
            connection = self._connect()
            self.active_socket = connection.sock
            # imaplib 在 debug=0 时也会把 LOGIN 参数暂存到命令日志。
            connection.debug = 0
            connection._log = lambda line: None
            if self.stopping.is_set():
                raise _Failure("endpoint_disabled")
            try:
                status, _ = connection.login(self.account, self._secret)
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error:
                status = "NO"
            if status != "OK":
                raise _Failure("source_unauthorized")
            if "ID" in connection.capabilities:
                connection.xatom("ID", '("name" "Chengtai" "version" "0.2")')
            folder = self.folder if self.folder == "INBOX" else _quote(self.folder)
            _ok(connection.select(folder, readonly=True))
            yield connection
        except _Failure:
            raise
        except (imaplib.IMAP4.error, OSError, EOFError):
            raise _Failure("source_unavailable") from None
        except Exception:
            raise _Failure("source_failed") from None
        finally:
            if connection:
                with suppress(Exception):
                    if self.stopping.is_set():
                        connection.shutdown()
                    else:
                        connection.logout()
            self.active_socket = None

    def check(self):
        try:
            with self._session():
                return {"ok": True}
        except _Failure as exc:
            return {"code": str(exc)}
        except Exception:
            return {"code": "source_failed"}

    def collect(self, emit, today=None):
        with self._session() as connection:
            validity = int(connection.response("UIDVALIDITY")[1][0])
            saved = self.progress.get()
            initial = not saved or saved["uidvalidity"] != validity
            if not initial:
                last = saved["last_uid"]
                search = ("UID", f"{last + 1}:*")
            else:
                last = 0
                next_uid = connection.response("UIDNEXT")[1][0]
                since = (today or date.today()) - timedelta(days=self.days)
                search = ("SINCE", f"{since.day:02d}-{MONTHS[since.month-1]}-{since.year}")
            data = _ok(connection.uid("SEARCH", None, *search))
            uids = sorted({int(uid) for uid in data[0].split() if int(uid) > last})
            # 空窗口可能有更早的旧信，以下一次编号为界，避免下轮从头接收。
            if initial and not uids and next_uid and not self.stopping.is_set():
                self.progress.put({"uidvalidity": validity, "last_uid": int(next_uid) - 1})
            for uid in uids[:MAX_MESSAGES]:
                if self.stopping.is_set():
                    return
                message = _read(connection, uid, self.account)
                if self.stopping.is_set():
                    return
                receipt = emit(message)
                if receipt.get("code") == "identity_conflict":
                    self.conflicts += 1
                elif receipt.get("code") in ("storage_busy", "endpoint_disabled"):
                    return
                elif not receipt.get("id"):
                    raise _Failure("source_failed")
                self.progress.put({"uidvalidity": validity, "last_uid": uid})

    def _run(self, emit):
        backoff = 60
        while not self.stopping.is_set():
            code = None
            try:
                self.collect(emit)
            except _Failure as exc:
                code = str(exc)
            except Exception:
                code = "source_failed"
            if self.stopping.is_set():
                break
            if code:
                self.status = {**self.status, "state": "error", "error_code": code}
                if code == "source_unauthorized":
                    return
                delay = backoff
                backoff = min(1800, backoff * 2)
            else:
                self.status = dict(state="running", last_ok_at=datetime.now(timezone.utc).isoformat(), error_code=None)
                delay, backoff = self.interval, 60
            if self.stopping.wait(delay):
                break

    def start(self, emit):
        self.status["state"] = "running"
        self.thread = Thread(target=self._run, args=(emit,), name="receiver", daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()
        active = self.active_socket
        if active:
            with suppress(OSError):
                active.shutdown(socket.SHUT_RDWR)
        if self.thread:
            self.thread.join(timeout=4.5)
        self.status = {**self.status, "state": "stopped", "error_code": None}

    def health(self):
        return self.status.copy()
