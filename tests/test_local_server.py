# -*- coding: utf-8 -*-
# Role: policy
import builtins
import http.server
import importlib.util
import json
import os
import socket
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
	sys.path.insert(0, PROJECT_ROOT)

_ADAPTER_PATH = os.path.join(PROJECT_ROOT, "globalPlugins", "translate", "local_server.py")
_SPEC = importlib.util.spec_from_file_location("local_server_under_test", _ADAPTER_PATH)
local_server = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(local_server)


class _FakeTranslateHandler(http.server.BaseHTTPRequestHandler):
	protocol_version = "HTTP/1.1"
	server_version = "FakeLocalTranslate/1.0"

	def log_message(self, format, *args):
		return

	def _send_json(self, status_code, payload):
		body = json.dumps(payload).encode("utf-8")
		self.send_response(status_code)
		self.send_header("Content-Type", "application/json; charset=utf-8")
		self.send_header("Content-Length", str(len(body)))
		self.send_header("Connection", "keep-alive")
		self.end_headers()
		self.wfile.write(body)

	def do_GET(self):
		if self.path in ("/health", "/status"):
			self._send_json(
				200,
				{"status": "ok", "model": "nllb-200-distilled-600M", "device": "cpu"},
			)
			return
		self._send_json(404, {"error": "not found"})

	def do_POST(self):
		length = int(self.headers.get("Content-Length", "0"))
		raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
		data = json.loads(raw)
		self.server.request_count += 1
		self.server.connection_ids.add(id(self.connection))

		if self.path == "/fail502":
			self._send_json(502, {"error": "bad gateway"})
			return
		if self.path == "/fail504":
			self._send_json(504, {"error": "gateway timeout"})
			return
		if self.path == "/oversized":
			body = b"{" + (b"a" * (local_server._MAX_RESPONSE_BYTES + 64)) + b"}"
			self.send_response(200)
			self.send_header("Content-Type", "application/json; charset=utf-8")
			self.send_header("Content-Length", str(len(body)))
			self.send_header("Connection", "close")
			self.end_headers()
			self.wfile.write(body)
			return

		if self.path == "/v1/translate":
			text = data.get("query.text", "")
			target = data.get("query.target_language", "")
			translated = f"[{target}] {text}"
			self._send_json(200, [translated, [[translated]]])
			return

		if self.path == "/translate_a/single":
			text = data.get("q", "")
			target = data.get("tl", "")
			translated = f"[{target}] {text}"
			self._send_json(200, [[[translated, text, None, None, 10]], None, "en"])
			return

		if self.path == "/language/translate/v2":
			text = data.get("q", "")
			target = data.get("target", "")
			translated = f"[{target}] {text}"
			self._send_json(
				200,
				{"data": {"translations": [{"translatedText": translated}]}},
			)
			return

		self._send_json(404, {"error": "unknown endpoint"})


class _TrackedHTTPServer(http.server.ThreadingHTTPServer):
	allow_reuse_address = True

	def __init__(self, server_address, handler_cls):
		super().__init__(server_address, handler_cls)
		self.request_count = 0
		self.connection_ids = set()


def _get_unused_port():
	with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
		sock.bind(("127.0.0.1", 0))
		return sock.getsockname()[1]


class TestLocalServerAdapter(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.server = _TrackedHTTPServer(("127.0.0.1", 0), _FakeTranslateHandler)
		cls.port = cls.server.server_address[1]
		cls.base_url = f"http://127.0.0.1:{cls.port}"
		cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
		cls.thread.start()

	@classmethod
	def tearDownClass(cls):
		cls.server.shutdown()
		cls.server.server_close()
		cls.thread.join(timeout=2.0)

	def setUp(self):
		self.server.request_count = 0
		self.server.connection_ids.clear()
		local_server._manager.close_all()

	def test_normalize_endpoint_url(self):
		self.assertEqual(
			local_server.normalize_endpoint_url(""),
			local_server.DEFAULT_LOCAL_SERVER_URL,
		)
		self.assertEqual(
			local_server.normalize_endpoint_url("   "),
			local_server.DEFAULT_LOCAL_SERVER_URL,
		)
		self.assertEqual(
			local_server.normalize_endpoint_url("http://127.0.0.1:11888"),
			"http://127.0.0.1:11888/v1/translate",
		)
		self.assertEqual(
			local_server.normalize_endpoint_url("http://127.0.0.1:11888/"),
			"http://127.0.0.1:11888/v1/translate",
		)
		self.assertEqual(
			local_server.normalize_endpoint_url("http://127.0.0.1:11888/v1/translate"),
			"http://127.0.0.1:11888/v1/translate",
		)
		self.assertEqual(
			local_server.normalize_endpoint_url("http://127.0.0.1:11888/v1/translate/stream"),
			"http://127.0.0.1:11888/v1/translate",
		)
		self.assertEqual(
			local_server.normalize_endpoint_url("http://127.0.0.1:11888/v1/translate/stream/"),
			"http://127.0.0.1:11888/v1/translate",
		)
		self.assertEqual(
			local_server.normalize_endpoint_url("http://127.0.0.1:11888/translate_a/single"),
			"http://127.0.0.1:11888/translate_a/single",
		)
		self.assertEqual(
			local_server.normalize_endpoint_url("http://127.0.0.1:11888/language/translate/v2"),
			"http://127.0.0.1:11888/language/translate/v2",
		)
		with self.assertRaises(ValueError):
			local_server.normalize_endpoint_url("ftp://127.0.0.1:11888/v1/translate")
		with self.assertRaises(ValueError):
			local_server.normalize_endpoint_url("http://user:pass@127.0.0.1:11888/v1/translate")
		with self.assertRaises(ValueError):
			local_server.normalize_endpoint_url("http:///v1/translate")

	def test_translate_three_contracts_and_placeholders(self):
		text = "Speed {0} km/h, distance {1} m"

		res_v1 = local_server.translate(
			text,
			to_language="pt",
			from_language="en",
			url=f"{self.base_url}/v1/translate",
			timeout=3.0,
		)
		self.assertEqual(res_v1, "[pt] Speed {0} km/h, distance {1} m")

		res_single = local_server.translate(
			text,
			to_language="pt",
			from_language="en",
			url=f"{self.base_url}/translate_a/single",
			timeout=3.0,
		)
		self.assertEqual(res_single, "[pt] Speed {0} km/h, distance {1} m")

		res_v2 = local_server.translate(
			text,
			to_language="pt",
			from_language="en",
			url=f"{self.base_url}/language/translate/v2",
			timeout=3.0,
		)
		self.assertEqual(res_v2, "[pt] Speed {0} km/h, distance {1} m")

		self.assertEqual(self.server.request_count, 3)
		self.assertEqual(len(self.server.connection_ids), 1)

	def test_translate_normalizes_configured_stream_url_to_sync_endpoint(self):
		res = local_server.translate(
			"Scientific measurements",
			to_language="pt",
			from_language="en",
			url=f"{self.base_url}/v1/translate/stream",
			timeout=3.0,
		)
		self.assertEqual(res, "[pt] Scientific measurements")
		self.assertEqual(self.server.request_count, 1)

	def test_offline_and_http_errors_fail_fast_without_fallback(self):
		closed_port = _get_unused_port()
		start = time.monotonic()
		result = local_server.translate(
			"Hello NVDA",
			to_language="pt",
			from_language="en",
			url=f"http://127.0.0.1:{closed_port}/v1/translate",
			timeout=2.0,
		)
		elapsed = time.monotonic() - start
		self.assertEqual(result, "")
		self.assertLess(elapsed, 0.5)

		res_502 = local_server.translate(
			"Hello NVDA",
			to_language="pt",
			url=f"{self.base_url}/fail502",
			timeout=2.0,
		)
		self.assertEqual(res_502, "")

		res_504 = local_server.translate(
			"Hello NVDA",
			to_language="pt",
			url=f"{self.base_url}/fail504",
			timeout=2.0,
		)
		self.assertEqual(res_504, "")

	def test_check_health_online_and_offline(self):
		ok, summary = local_server.check_health(url=f"{self.base_url}/v1/translate", timeout=2.0)
		self.assertTrue(ok)
		self.assertIn("nllb-200-distilled-600M", summary)

		closed_port = _get_unused_port()
		ok_off, err_msg = local_server.check_health(
			url=f"http://127.0.0.1:{closed_port}/v1/translate",
			timeout=2.0,
		)
		self.assertFalse(ok_off)
		self.assertTrue(bool(err_msg))

	def test_oversized_response_is_rejected(self):
		res = local_server.translate(
			"Hello NVDA",
			to_language="pt",
			from_language="en",
			url=f"{self.base_url}/oversized",
			timeout=3.0,
		)
		self.assertEqual(res, "")

	def test_concurrent_close_connections_no_runtime_error(self):
		errors = []
		stop_event = threading.Event()

		def worker(idx):
			try:
				for step in range(15):
					if stop_event.is_set():
						break
					url = f"{self.base_url}/v1/translate" if idx % 2 == 0 else f"http://localhost:{self.port}/v1/translate"
					res = local_server.translate(
						f"msg {idx}-{step}",
						to_language="pt",
						from_language="en",
						url=url,
						timeout=2.0,
					)
					if res:
						self.assertIn("[pt]", res)
					if step % 3 == 0:
						local_server.close_connections()
			except Exception as exc:
				errors.append(exc)

		def closer():
			try:
				for _ in range(30):
					local_server.close_connections()
					time.sleep(0.002)
			except Exception as exc:
				errors.append(exc)

		threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
		threads.append(threading.Thread(target=closer))
		for t in threads:
			t.start()
		for t in threads:
			t.join(timeout=5.0)
		stop_event.set()
		local_server.close_connections()
		self.assertEqual(errors, [])


class TestLocalServerAddonWiring(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		builtins.__dict__.setdefault("_", lambda text: text)
		if "config" not in sys.modules:
			class _DummyConf:
				def __init__(self):
					self.spec = {}
					self.data = {
						"translate": {
							"engine": "local",
							"localTargetLang": "pt",
							"localServerUrl": local_server.DEFAULT_LOCAL_SERVER_URL,
							"timeout": 5,
						}
					}

				def __getitem__(self, key):
					return self.data[key]

			dummy_cfg = MagicMock()
			dummy_cfg.conf = _DummyConf()
			sys.modules["config"] = dummy_cfg
		if "gui" not in sys.modules:
			dummy_gui = MagicMock()

			class _DummySettingsPanel:
				pass

			dummy_gui.settingsDialogs.SettingsPanel = _DummySettingsPanel
			sys.modules["gui"] = dummy_gui
		if "globalPluginHandler" not in sys.modules:
			dummy_gph = MagicMock()

			class _DummyGlobalPlugin:
				pass

			dummy_gph.GlobalPlugin = _DummyGlobalPlugin
			sys.modules["globalPluginHandler"] = dummy_gph
		for mod_name in (
			"globalVars",
			"logHandler",
			"scriptHandler",
			"api",
			"ui",
			"wx",
			"speech",
			"speech.types",
			"speech.priorities",
			"addonHandler",
			"languageHandler",
		):
			sys.modules.setdefault(mod_name, MagicMock())

		speech_types = sys.modules["speech.types"]
		if not isinstance(getattr(speech_types, "SpeechSequence", None), type):
			class _DummySpeechSequence(list):
				pass

			speech_types.SpeechSequence = _DummySpeechSequence

		import globalPlugins.translate as translate_pkg

		cls.translate_pkg = translate_pkg

	def test_engine_local_wiring_and_no_mtranslate_fallback(self):
		pkg = self.translate_pkg
		engine_ids = [eid for eid, _label in pkg.TranslateSettingsPanel._ENGINE_CHOICES]
		self.assertIn(pkg.ENGINE_LOCAL, engine_ids)
		self.assertIn("localServerUrl", pkg.config.conf.spec["translate"])
		self.assertIn("127.0.0.1:11888/v1/translate", pkg.config.conf.spec["translate"]["localServerUrl"])

		pkg._gpObject = MagicMock()
		pkg._gpObject.language = "pt"
		pkg.config.conf["translate"]["engine"] = pkg.ENGINE_LOCAL
		pkg.config.conf["translate"]["localTargetLang"] = "pt"
		pkg.config.conf["translate"]["localServerUrl"] = "http://127.0.0.1:11888/v1/translate"
		pkg.config.conf["translate"]["timeout"] = 7

		with patch.object(pkg.local_server, "translate", return_value="Ola NVDA") as mock_local, patch.object(
			pkg.mtranslate, "translate"
		) as mock_google:
			result = pkg._execute_engine_translation("Hello NVDA", source_lang="en")
			self.assertEqual(result, "Ola NVDA")
			mock_local.assert_called_once_with(
				"Hello NVDA",
				"pt",
				from_language="en",
				url="http://127.0.0.1:11888/v1/translate",
				timeout=7,
			)
			mock_google.assert_not_called()

		with patch.object(pkg.local_server, "translate", return_value="") as mock_local_empty, patch.object(
			pkg.mtranslate, "translate"
		) as mock_google_fail:
			failed_result = pkg._execute_engine_translation("Hello NVDA", source_lang="en")
			self.assertEqual(failed_result, "")
			mock_local_empty.assert_called_once()
			mock_google_fail.assert_not_called()

	def test_on_test_local_server_done_destroyed_panel_and_engine_switch(self):
		pkg = self.translate_pkg

		class _DestroyedPanel(pkg.TranslateSettingsPanel):
			def __bool__(self):
				return False

		destroyed = _DestroyedPanel()
		destroyed.testLocalServerBtn = MagicMock()
		destroyed.engineChoice = MagicMock()
		with patch.object(pkg.gui, "messageBox") as mock_msg:
			destroyed.onTestLocalServerDone(True, "status=ok")
			destroyed.testLocalServerBtn.Enable.assert_not_called()
			destroyed.testLocalServerBtn.SetLabel.assert_not_called()
			mock_msg.assert_not_called()

		panel = pkg.TranslateSettingsPanel()
		panel.testLocalServerBtn = MagicMock()
		panel.engineChoice = MagicMock()
		google_idx = next(i for i, (eid, _) in enumerate(pkg.TranslateSettingsPanel._ENGINE_CHOICES) if eid == pkg.ENGINE_GOOGLE)
		panel.engineChoice.GetSelection.return_value = google_idx
		with patch.object(pkg.gui, "messageBox") as mock_msg:
			panel.onTestLocalServerDone(True, "status=ok")
			panel.testLocalServerBtn.Enable.assert_called_once_with(False)
			panel.testLocalServerBtn.SetLabel.assert_called_once()
			mock_msg.assert_called_once()

	def test_settings_panel_rejects_credentials_and_bad_scheme(self):
		pkg = self.translate_pkg
		panel = pkg.TranslateSettingsPanel()
		panel.engineChoice = MagicMock()
		local_idx = next(i for i, (eid, _) in enumerate(pkg.TranslateSettingsPanel._ENGINE_CHOICES) if eid == pkg.ENGINE_LOCAL)
		panel.engineChoice.GetSelection.return_value = local_idx
		panel.localServerUrl = MagicMock()
		panel.lingvaUrl = MagicMock()
		panel.libreTranslateUrl = MagicMock()
		panel.libreTranslateApiKey = MagicMock()
		panel.targetLangChoice = MagicMock()
		panel.targetLangChoice.GetSelection.return_value = 0
		panel._lang_codes = [""]
		pkg.config.conf["translate"]["localServerUrl"] = pkg.local_server.DEFAULT_LOCAL_SERVER_URL

		for bad_url in (
			"http://user:pass@127.0.0.1:11888",
			"ftp://127.0.0.1:11888/v1/translate",
		):
			panel.localServerUrl.GetValue.return_value = bad_url
			with patch.object(pkg.gui, "messageBox") as mock_msg:
				self.assertFalse(panel.isValid())
				mock_msg.assert_called_once()
			panel.onSave()
			self.assertEqual(
				pkg.config.conf["translate"]["localServerUrl"],
				pkg.local_server.DEFAULT_LOCAL_SERVER_URL,
			)

		panel.localServerUrl.GetValue.return_value = "http://127.0.0.1:11888"
		with patch.object(pkg.gui, "messageBox") as mock_msg:
			self.assertTrue(panel.isValid())
			mock_msg.assert_not_called()
		panel.onSave()
		self.assertEqual(
			pkg.config.conf["translate"]["localServerUrl"],
			"http://127.0.0.1:11888/v1/translate",
		)

		panel.localServerUrl.GetValue.return_value = "http://127.0.0.1:11888/v1/translate/stream"
		with patch.object(pkg.gui, "messageBox") as mock_msg:
			self.assertTrue(panel.isValid())
			mock_msg.assert_not_called()
		panel.onSave()
		self.assertEqual(
			pkg.config.conf["translate"]["localServerUrl"],
			"http://127.0.0.1:11888/v1/translate",
		)

	def test_global_plugin_terminate_closes_local_connections(self):
		pkg = self.translate_pkg
		plugin = pkg.GlobalPlugin.__new__(pkg.GlobalPlugin)
		plugin._autoSaveRunning = True
		plugin.saveLocalCache = MagicMock()
		pkg.gui.settingsDialogs.NVDASettingsDialog.categoryClasses = [pkg.TranslateSettingsPanel]
		with patch.object(pkg.local_server, "close_connections") as mock_close:
			plugin.terminate()
			mock_close.assert_called_once()
			plugin.saveLocalCache.assert_called_once()
			self.assertFalse(plugin._autoSaveRunning)


if __name__ == "__main__":
	unittest.main(verbosity=2)
