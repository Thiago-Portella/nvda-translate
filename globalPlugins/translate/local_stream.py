# -*- coding: utf-8 -*-
# Role: adapter
from dataclasses import dataclass
import http.client
import json
import logging
import socket
import threading
import time
import urllib.parse

DEFAULT_LOCAL_SERVER_URL = "http://127.0.0.1:11888/v1/translate"
_STREAM_PATH = "/v1/translate/stream"
_COMPATIBLE_PATHS = {"", "/", "/v1/translate", "/v1/translate/", _STREAM_PATH, f"{_STREAM_PATH}/"}
_UNSUPPORTED_STATUSES = {404, 405, 501}
_LOCAL_CONNECT_TIMEOUT = 0.25
_POLL_INTERVAL = 0.05
_CHUNK_SIZE = 4096
_MAX_STREAM_BYTES = 2_097_152
_MAX_LINE_BYTES = 262_144
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_LOGGER = logging.getLogger(__name__)

_support_lock = threading.Lock()
_unsupported_hosts = set()
_active_handles_lock = threading.Lock()
_active_handles = set()


@dataclass
class StreamResult:
	completed: bool = False
	text: str = ""
	cached: bool = False
	emitted_any: bool = False
	aborted: bool = False
	unsupported: bool = False
	error: str = ""


class StreamCancelHandle:
	def __init__(self):
		self._lock = threading.Lock()
		self._aborted = False
		self._conn = None
		self._sock = None

	@property
	def is_aborted(self) -> bool:
		with self._lock:
			return self._aborted

	def attach(self, conn, sock=None) -> bool:
		with self._lock:
			if self._aborted:
				target = (conn, sock)
			else:
				self._conn = conn
				self._sock = sock if sock is not None else getattr(conn, "sock", None)
				return True
		_force_close_conn(*target)
		return False

	def detach(self) -> None:
		with self._lock:
			self._conn = None
			self._sock = None

	def abort(self) -> None:
		with self._lock:
			self._aborted = True
			conn, sock = self._conn, self._sock
			self._conn = None
			self._sock = None
		_force_close_conn(conn, sock)


def _force_close_conn(conn, sock=None) -> None:
	raw_sock = sock if sock is not None else getattr(conn, "sock", None)
	if raw_sock is not None:
		try:
			raw_sock.shutdown(socket.SHUT_RDWR)
		except OSError as exc:
			_LOGGER.debug("Ignoring socket shutdown error during stream abort: %s", exc)
		try:
			raw_sock.close()
		except OSError as exc:
			_LOGGER.debug("Ignoring socket close error during stream abort: %s", exc)
	if conn is not None:
		try:
			conn.close()
		except OSError as exc:
			_LOGGER.debug("Ignoring connection close error on stream connection: %s", exc)


def derive_stream_url(raw_url: str) -> str | None:
	candidate = (raw_url or "").strip() or DEFAULT_LOCAL_SERVER_URL
	parsed = urllib.parse.urlparse(candidate)
	if parsed.scheme not in ("http", "https") or parsed.username is not None or parsed.password is not None:
		return None
	if not parsed.hostname or parsed.path not in _COMPATIBLE_PATHS:
		return None
	return urllib.parse.urlunparse(parsed._replace(path=_STREAM_PATH, params="", query="", fragment=""))


def _host_key(stream_url: str) -> tuple[str, str]:
	parsed = urllib.parse.urlparse(stream_url)
	return (parsed.scheme, parsed.netloc)


def is_stream_supported(raw_url: str) -> bool:
	stream_url = derive_stream_url(raw_url)
	if not stream_url:
		return False
	with _support_lock:
		return _host_key(stream_url) not in _unsupported_hosts


def mark_stream_unsupported(raw_url: str) -> None:
	stream_url = derive_stream_url(raw_url)
	if not stream_url:
		return
	with _support_lock:
		_unsupported_hosts.add(_host_key(stream_url))


def reset_stream_support_cache() -> None:
	with _support_lock:
		_unsupported_hosts.clear()


def abort_active_streams() -> None:
	with _active_handles_lock:
		handles = list(_active_handles)
	for handle in handles:
		handle.abort()


def _open_stream_conn(scheme: str, netloc: str, host: str, timeout: float):
	connect_timeout = min(timeout, _LOCAL_CONNECT_TIMEOUT) if host in _LOOPBACK_HOSTS else timeout
	cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
	conn = cls(netloc, timeout=connect_timeout)
	conn.connect()
	if conn.sock is not None:
		conn.sock.settimeout(timeout)
	return conn


def _handle_ndjson_line(raw_line: bytes, handle: StreamCancelHandle, on_line, emitted_lines: list):
	line_str = raw_line.decode("utf-8", errors="replace").strip()
	if not line_str:
		return None
	payload = json.loads(line_str)
	if not isinstance(payload, dict):
		return None
	event = payload.get("event")
	if event == "line":
		line_text = payload.get("text")
		if isinstance(line_text, str):
			emitted_lines.append(line_text)
			if on_line is not None and not handle.is_aborted:
				on_line(line_text)
		return None
	if event == "done":
		final_text = payload.get("text") if isinstance(payload.get("text"), str) else "\n".join(emitted_lines)
		return StreamResult(completed=True, text=final_text, cached=bool(payload.get("cached", False)), emitted_any=bool(emitted_lines))
	if event == "error":
		return StreamResult(text="\n".join(emitted_lines), emitted_any=bool(emitted_lines), error=str(payload.get("error") or "Stream translation error."))
	return None


def _read_ndjson_stream(resp, raw_sock, handle: StreamCancelHandle, on_line, emitted_lines: list, timeout: float) -> StreamResult:
	buf = bytearray()
	total_bytes = 0
	deadline = time.monotonic() + float(timeout)
	if raw_sock is not None:
		raw_sock.settimeout(min(_POLL_INTERVAL, max(0.01, float(timeout))))
	while not handle.is_aborted:
		try:
			chunk = resp.read1(_CHUNK_SIZE)
		except (TimeoutError, socket.timeout) as exc:
			if time.monotonic() >= deadline:
				_LOGGER.debug("Local stream read timed out: %s", exc)
				return StreamResult(text="\n".join(emitted_lines), emitted_any=bool(emitted_lines), error="Stream read timed out.")
			continue
		if handle.is_aborted:
			return StreamResult(text="\n".join(emitted_lines), emitted_any=bool(emitted_lines), aborted=True)
		if not chunk:
			break
		total_bytes += len(chunk)
		buf.extend(chunk)
		if total_bytes > _MAX_STREAM_BYTES or len(buf) > _MAX_LINE_BYTES:
			return StreamResult(text="\n".join(emitted_lines), emitted_any=bool(emitted_lines), error="Stream response exceeded byte limit.")
		while b"\n" in buf:
			idx = buf.index(b"\n")
			raw_line = bytes(buf[:idx + 1])
			del buf[:idx + 1]
			done = _handle_ndjson_line(raw_line, handle, on_line, emitted_lines)
			if done is not None or handle.is_aborted:
				return done if done is not None else StreamResult(text="\n".join(emitted_lines), emitted_any=bool(emitted_lines), aborted=True)
	if buf and not handle.is_aborted:
		done = _handle_ndjson_line(bytes(buf), handle, on_line, emitted_lines)
		if done is not None:
			return done
	if handle.is_aborted:
		return StreamResult(text="\n".join(emitted_lines), emitted_any=bool(emitted_lines), aborted=True)
	return StreamResult(text="\n".join(emitted_lines), emitted_any=bool(emitted_lines), error="Stream ended before completion event.")


def stream_translate(
	text: str, to_language: str = "auto", from_language: str = "auto", url: str = DEFAULT_LOCAL_SERVER_URL,
	timeout: float = 10.0, on_line=None, cancel_handle: StreamCancelHandle | None = None, endpoint_url: str | None = None,
) -> StreamResult:
	if not text:
		return StreamResult(completed=True, text="")
	stream_url = derive_stream_url(endpoint_url if endpoint_url is not None else url)
	if not stream_url or not is_stream_supported(stream_url):
		return StreamResult(unsupported=True, error="Streaming unsupported for endpoint.")
	handle = cancel_handle or StreamCancelHandle()
	if handle.is_aborted:
		return StreamResult(aborted=True)
	parsed = urllib.parse.urlparse(stream_url)
	body = json.dumps({"query.text": text, "query.source_language": from_language or "auto", "query.target_language": to_language}, ensure_ascii=False).encode("utf-8")
	headers = {"Content-Type": "application/json; charset=utf-8", "Accept": "application/x-ndjson, application/json", "Connection": "close"}
	conn, raw_sock, emitted_lines = None, None, []
	with _active_handles_lock:
		_active_handles.add(handle)
	try:
		conn = _open_stream_conn(parsed.scheme, parsed.netloc, parsed.hostname or "", float(timeout))
		raw_sock = conn.sock
		if not handle.attach(conn, raw_sock):
			return StreamResult(aborted=True)
		conn.request("POST", parsed.path, body=body, headers=headers)
		resp = conn.getresponse()
		if resp.status in _UNSUPPORTED_STATUSES:
			mark_stream_unsupported(stream_url)
			return StreamResult(unsupported=True, error=f"HTTP {resp.status}")
		if resp.status != 200:
			return StreamResult(error=f"HTTP {resp.status}")
		return _read_ndjson_stream(resp, raw_sock, handle, on_line, emitted_lines, timeout)
	except (http.client.HTTPException, OSError, TimeoutError, socket.timeout, ValueError) as exc:
		if handle.is_aborted:
			return StreamResult(text="\n".join(emitted_lines), emitted_any=bool(emitted_lines), aborted=True)
		_LOGGER.debug("Local stream translation failed: %s", exc)
		return StreamResult(text="\n".join(emitted_lines), emitted_any=bool(emitted_lines), error=str(exc))
	finally:
		handle.detach()
		with _active_handles_lock:
			_active_handles.discard(handle)
		_force_close_conn(conn, raw_sock)
