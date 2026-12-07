# -*- coding: utf-8 -*-
# Role: adapter
import http.client
import json
import logging
import socket
import threading
import urllib.parse

DEFAULT_LOCAL_SERVER_URL = "http://127.0.0.1:11888/v1/translate"
_DEFAULT_PATH = "/v1/translate"
_LOCAL_CONNECT_TIMEOUT = 0.25
_MAX_RESPONSE_BYTES = 1_048_576
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_LOGGER = logging.getLogger(__name__)


def normalize_endpoint_url(raw_url: str) -> str:
	candidate = (raw_url or "").strip()
	if not candidate:
		return DEFAULT_LOCAL_SERVER_URL

	parsed = urllib.parse.urlparse(candidate)
	if parsed.scheme not in ("http", "https"):
		raise ValueError("Unsupported URL scheme; only http and https are allowed.")
	if parsed.username is not None or parsed.password is not None:
		raise ValueError("Embedded credentials in URL are not allowed.")
	if not parsed.hostname:
		raise ValueError("Endpoint URL must include a non-empty host.")

	path = parsed.path if parsed.path and parsed.path != "/" else _DEFAULT_PATH
	if path.rstrip("/").endswith("/v1/translate/stream"):
		path = _DEFAULT_PATH
	normalized = parsed._replace(path=path, params="", query="", fragment="")
	return urllib.parse.urlunparse(normalized)


def _build_payload(path: str, text: str, to_language: str, from_language: str) -> dict:
	source = from_language or "auto"
	clean_path = path.rstrip("/")
	if clean_path.endswith("/language/translate/v2"):
		return {"q": text, "source": source, "target": to_language}
	if clean_path.endswith("/translate_a/single"):
		return {"q": text, "sl": source, "tl": to_language}
	return {
		"query.text": text,
		"query.source_language": source,
		"query.target_language": to_language,
	}


def _extract_translation(payload) -> str:
	if isinstance(payload, dict):
		data = payload.get("data")
		if isinstance(data, dict):
			translations = data.get("translations")
			if isinstance(translations, list) and translations:
				first = translations[0]
				if isinstance(first, dict) and isinstance(first.get("translatedText"), str):
					return first["translatedText"]
		for key in ("translatedText", "translation"):
			value = payload.get(key)
			if isinstance(value, str):
				return value
		return ""

	if isinstance(payload, list) and payload:
		first = payload[0]
		if isinstance(first, str):
			return first
		if isinstance(first, list):
			parts = []
			for segment in first:
				if isinstance(segment, list) and segment and isinstance(segment[0], str):
					parts.append(segment[0])
				elif isinstance(segment, str):
					parts.append(segment)
			if parts:
				return "".join(parts)
	return ""


def _safe_close(conn) -> None:
	if conn is None:
		return
	try:
		conn.close()
	except OSError as exc:
		_LOGGER.debug("Ignoring socket close error on local server connection: %s", exc)


def _open_conn(scheme: str, netloc: str, host: str, timeout: float):
	connect_timeout = min(timeout, _LOCAL_CONNECT_TIMEOUT) if host in _LOOPBACK_HOSTS else timeout
	cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
	conn = cls(netloc, timeout=connect_timeout)
	conn.connect()
	if conn.sock is not None:
		conn.sock.settimeout(timeout)
	return conn


class LocalServerConnectionManager:
	def __init__(self):
		self._guard = threading.Lock()
		self._locks = {}
		self._conns = {}

	def _host_lock(self, key):
		with self._guard:
			lock = self._locks.get(key)
			if lock is None:
				lock = threading.Lock()
				self._locks[key] = lock
			return lock

	def _get_conn(self, key, scheme: str, netloc: str, host: str, timeout: float):
		stale = None
		with self._guard:
			entry = self._conns.get(key)
			if entry is not None:
				conn, saved_timeout = entry
				if saved_timeout == timeout:
					return conn, True
				stale = conn
				self._conns.pop(key, None)
		_safe_close(stale)
		conn = _open_conn(scheme, netloc, host, timeout)
		with self._guard:
			self._conns[key] = (conn, timeout)
		return conn, False

	def _drop_conn(self, key) -> None:
		with self._guard:
			entry = self._conns.pop(key, None)
		if entry is not None:
			_safe_close(entry[0])

	def close_all(self) -> None:
		with self._guard:
			keys = list(self._locks.keys())
		for key in keys:
			with self._host_lock(key):
				self._drop_conn(key)

	def post_json(self, endpoint_url: str, payload: dict, timeout: float = 10.0):
		parsed = urllib.parse.urlparse(endpoint_url)
		key = (parsed.scheme, parsed.netloc)
		body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
		headers = {"Content-Type": "application/json; charset=utf-8", "Accept": "application/json", "Connection": "keep-alive"}
		host = parsed.hostname or ""
		with self._host_lock(key):
			for attempt in range(2):
				reused = False
				try:
					conn, reused = self._get_conn(key, parsed.scheme, parsed.netloc, host, timeout)
					conn.request("POST", parsed.path, body=body, headers=headers)
					resp = conn.getresponse()
					raw_body = resp.read(_MAX_RESPONSE_BYTES + 1)
					if len(raw_body) > _MAX_RESPONSE_BYTES:
						_LOGGER.warning("Local translate server response exceeded %d bytes.", _MAX_RESPONSE_BYTES)
						self._drop_conn(key)
						return None
					if resp.will_close:
						self._drop_conn(key)
					return json.loads(raw_body.decode("utf-8")) if resp.status == 200 else None
				except ConnectionRefusedError as exc:
					_LOGGER.debug("Local translate server refused connection: %s", exc)
					self._drop_conn(key)
					return None
				except (http.client.HTTPException, OSError, TimeoutError, socket.timeout, ValueError) as exc:
					_LOGGER.debug("Local translate server request failed: %s", exc)
					self._drop_conn(key)
					if not reused or attempt > 0 or isinstance(exc, (TimeoutError, socket.timeout, ValueError)):
						return None
		return None


_manager = LocalServerConnectionManager()


def close_connections() -> None:
	_manager.close_all()
	try:
		from . import local_stream
	except ImportError as exc:
		_LOGGER.debug("Skipping local_stream cleanup outside package context: %s", exc)
		return
	local_stream.abort_active_streams()


def translate(text: str, to_language: str = "auto", from_language: str = "auto", url: str = DEFAULT_LOCAL_SERVER_URL, timeout: float = 10.0) -> str:
	if not text:
		return ""
	try:
		endpoint_url = normalize_endpoint_url(url)
	except ValueError as exc:
		_LOGGER.warning("Invalid local translate server URL: %s", exc)
		return ""
	parsed = urllib.parse.urlparse(endpoint_url)
	payload = _build_payload(parsed.path, text, to_language, from_language)
	response_data = _manager.post_json(endpoint_url, payload, timeout=timeout)
	return _extract_translation(response_data) if response_data is not None else ""


def _format_health_summary(body_bytes: bytes) -> str:
	text = body_bytes.decode("utf-8", errors="replace").strip()
	if not text:
		return "OK"
	try:
		parsed = json.loads(text)
	except ValueError as exc:
		_LOGGER.debug("Non-JSON health payload from local server: %s", exc)
		return text[:160]
	if isinstance(parsed, dict):
		parts = [f"{k}={parsed[k]}" for k in ("status", "model", "device", "backend", "version") if parsed.get(k)]
		if parts:
			return ", ".join(parts)
	return text[:160]


def check_health(url: str = DEFAULT_LOCAL_SERVER_URL, timeout: float = 3.0) -> tuple[bool, str]:
	try:
		endpoint_url = normalize_endpoint_url(url)
	except ValueError as exc:
		return False, str(exc)
	parsed = urllib.parse.urlparse(endpoint_url)
	host = parsed.hostname or ""
	last_error = "Local Translate Server offline."
	for probe_path in ("/health", "/status"):
		conn = None
		try:
			conn = _open_conn(parsed.scheme, parsed.netloc, host, timeout)
			conn.request("GET", probe_path, headers={"Accept": "application/json"})
			resp = conn.getresponse()
			body = resp.read(_MAX_RESPONSE_BYTES + 1)
			if len(body) > _MAX_RESPONSE_BYTES:
				return False, "Health response exceeded size limit."
			if resp.status == 200:
				return True, _format_health_summary(body)
			last_error = f"HTTP {resp.status} on {probe_path}"
		except (http.client.HTTPException, OSError, TimeoutError, socket.timeout) as exc:
			last_error = str(exc)
			if isinstance(exc, (ConnectionRefusedError, TimeoutError, socket.timeout)):
				return False, last_error
		finally:
			_safe_close(conn)
	return False, last_error
