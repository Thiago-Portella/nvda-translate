# -*- coding: utf-8 -*-
# Role: policy
import builtins
import http.server
import importlib
import json
import os
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
	sys.path.insert(0, PROJECT_ROOT)


def _install_nvda_stubs():
	builtins.__dict__.setdefault("_", lambda text: text)

	if "config" not in sys.modules:
		class _DummyConf:
			def __init__(self):
				self.spec = {}
				self.data = {
					"translate": {
						"engine": "local",
						"localTargetLang": "pt",
						"localServerUrl": "http://127.0.0.1:11888/v1/translate",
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
	return speech_types.SpeechSequence


def _load_local_stream_module():
	_install_nvda_stubs()
	return importlib.import_module("globalPlugins.translate.local_stream")


def _load_translate_package():
	_install_nvda_stubs()
	return importlib.import_module("globalPlugins.translate")


class _FakeStreamHTTPServer(http.server.ThreadingHTTPServer):
	allow_reuse_address = True
	daemon_threads = True

	def __init__(self, server_address, handler_cls):
		super().__init__(server_address, handler_cls)
		self.reset_state()

	def reset_state(self):
		self.lock = threading.Lock()
		self.stream_requests = 0
		self.translate_requests = 0
		self.stream_payloads = []
		self.stream_status = 200
		self.stream_lines = ["Primeira linha.", "Segunda linha."]
		self.stream_done_only_text = None
		self.stream_done_cached = False
		self.hold_before_done_only = False
		self.done_only_started = threading.Event()
		self.release_done_only = threading.Event()
		self.first_line_sent = threading.Event()
		self.release_second_line = threading.Event()
		self.second_line_sent = threading.Event()
		self.hold_before_second_line = False
		self.hold_forever_after_first = False
		self.close_gate = threading.Event()


class _FakeStreamHandler(http.server.BaseHTTPRequestHandler):
	protocol_version = "HTTP/1.1"
	server_version = "FakeLocalStream/1.0"

	def log_message(self, format, *args):
		return

	def _send_json(self, status_code, payload):
		body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
		self.send_response(status_code)
		self.send_header("Content-Type", "application/json; charset=utf-8")
		self.send_header("Content-Length", str(len(body)))
		self.send_header("Connection", "close")
		self.end_headers()
		self.wfile.write(body)

	def do_POST(self):
		length = int(self.headers.get("Content-Length", "0"))
		raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
		data = json.loads(raw)

		if self.path == "/v1/translate":
			with self.server.lock:
				self.server.translate_requests += 1
			text = data.get("query.text", "")
			target = data.get("query.target_language", "")
			translated = f"[{target}] {text}"
			self._send_json(200, [translated, [[translated]]])
			return

		if self.path == "/v1/translate/stream":
			with self.server.lock:
				self.server.stream_requests += 1
				self.server.stream_payloads.append(dict(data))
				status = self.server.stream_status
				lines = list(self.server.stream_lines)
				done_only_text = self.server.stream_done_only_text
				done_cached = self.server.stream_done_cached
				hold_done_only = self.server.hold_before_done_only
				hold_second = self.server.hold_before_second_line
				hold_forever = self.server.hold_forever_after_first

			if status != 200:
				self._send_json(status, {"error": f"http {status}"})
				return

			self.send_response(200)
			self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
			self.send_header("Cache-Control", "no-cache")
			self.send_header("Connection", "close")
			self.end_headers()

			try:
				if done_only_text is not None:
					self.server.done_only_started.set()
					if hold_done_only:
						self.server.release_done_only.wait(timeout=3.0)
					done_chunk = (
						json.dumps(
							{"event": "done", "cached": done_cached, "text": done_only_text},
							ensure_ascii=False,
						)
						+ "\n"
					)
					self.wfile.write(done_chunk.encode("utf-8"))
					self.wfile.flush()
					return

				if lines:
					first_chunk = json.dumps({"event": "line", "text": lines[0]}, ensure_ascii=False) + "\n"
					self.wfile.write(first_chunk.encode("utf-8"))
					self.wfile.flush()
					self.server.first_line_sent.set()

				if hold_forever:
					self.server.close_gate.wait(timeout=3.0)
					return

				if hold_second:
					self.server.release_second_line.wait(timeout=3.0)

				for line in lines[1:]:
					chunk = json.dumps({"event": "line", "text": line}, ensure_ascii=False) + "\n"
					self.wfile.write(chunk.encode("utf-8"))
					self.wfile.flush()
				self.server.second_line_sent.set()

				full_text = "\n".join(lines)
				done_chunk = (
					json.dumps(
						{"event": "done", "cached": False, "text": full_text},
						ensure_ascii=False,
					)
					+ "\n"
				)
				self.wfile.write(done_chunk.encode("utf-8"))
				self.wfile.flush()
			except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
				return
			return

		self._send_json(404, {"error": "unknown endpoint"})


class TestLocalStreamAdapter(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.server = _FakeStreamHTTPServer(("127.0.0.1", 0), _FakeStreamHandler)
		cls.port = cls.server.server_address[1]
		cls.base_url = f"http://127.0.0.1:{cls.port}"
		cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
		cls.thread.start()

	@classmethod
	def tearDownClass(cls):
		cls.server.close_gate.set()
		cls.server.release_second_line.set()
		cls.server.release_done_only.set()
		cls.server.shutdown()
		cls.server.server_close()
		cls.thread.join(timeout=2.0)

	def setUp(self):
		self.server.reset_state()
		self.local_stream = _load_local_stream_module()
		self.local_stream.reset_stream_support_cache()

	def tearDown(self):
		self.server.close_gate.set()
		self.server.release_second_line.set()
		self.server.release_done_only.set()
		if hasattr(self, "local_stream"):
			self.local_stream.reset_stream_support_cache()

	def test_derive_stream_url_supported_and_incompatible_protocols(self):
		self.assertEqual(
			self.local_stream.derive_stream_url("http://127.0.0.1:11888/v1/translate"),
			"http://127.0.0.1:11888/v1/translate/stream",
		)
		self.assertEqual(
			self.local_stream.derive_stream_url("http://127.0.0.1:11888/v1/translate/"),
			"http://127.0.0.1:11888/v1/translate/stream",
		)
		self.assertEqual(
			self.local_stream.derive_stream_url("http://127.0.0.1:11888/v1/translate/stream"),
			"http://127.0.0.1:11888/v1/translate/stream",
		)
		self.assertEqual(
			self.local_stream.derive_stream_url("http://127.0.0.1:11888"),
			"http://127.0.0.1:11888/v1/translate/stream",
		)
		self.assertIsNone(
			self.local_stream.derive_stream_url("http://127.0.0.1:11888/translate_a/single")
		)
		self.assertIsNone(
			self.local_stream.derive_stream_url("http://127.0.0.1:11888/language/translate/v2")
		)
		self.assertIsNone(
			self.local_stream.derive_stream_url("ftp://127.0.0.1:11888/v1/translate")
		)
		self.assertIsNone(
			self.local_stream.derive_stream_url("http://user:pass@127.0.0.1:11888/v1/translate")
		)

	def test_incremental_ndjson_emits_first_line_before_second_line_is_sent(self):
		self.server.hold_before_second_line = True
		emitted = []
		first_line_received = threading.Event()
		second_sent_before_first_callback = []

		def on_line(line_text):
			emitted.append(line_text)
			if len(emitted) == 1:
				second_sent_before_first_callback.append(self.server.second_line_sent.is_set())
				first_line_received.set()
				self.server.release_second_line.set()

		result = self.local_stream.stream_translate(
			"First line.\nSecond line.",
			to_language="pt",
			from_language="en",
			url=f"{self.base_url}/v1/translate",
			timeout=3.0,
			on_line=on_line,
		)

		self.assertTrue(first_line_received.is_set())
		self.assertEqual(second_sent_before_first_callback, [False])
		self.assertEqual(emitted, ["Primeira linha.", "Segunda linha."])
		self.assertTrue(result.completed)
		self.assertEqual(result.text, "Primeira linha.\nSegunda linha.")
		self.assertTrue(result.emitted_any)
		self.assertFalse(result.aborted)
		self.assertFalse(result.unsupported)
		self.assertEqual(self.server.stream_requests, 1)

	def test_abort_mid_stream_unblocks_fast_and_marks_aborted(self):
		self.server.hold_forever_after_first = True
		emitted = []
		first_line_seen = threading.Event()
		result_holder = []

		handle = self.local_stream.StreamCancelHandle()

		def on_line(line_text):
			emitted.append(line_text)
			first_line_seen.set()

		def runner():
			res = self.local_stream.stream_translate(
				"Line one.\nLine two.",
				to_language="pt",
				from_language="en",
				url=f"{self.base_url}/v1/translate",
				timeout=3.0,
				on_line=on_line,
				cancel_handle=handle,
			)
			result_holder.append(res)

		worker = threading.Thread(target=runner, daemon=True)
		worker.start()
		self.assertTrue(first_line_seen.wait(timeout=1.5), "First NDJSON line never arrived.")

		t0 = time.monotonic()
		handle.abort()
		worker.join(timeout=1.5)
		elapsed = time.monotonic() - t0

		self.assertFalse(worker.is_alive(), "Stream reader did not unblock after abort().")
		self.assertLess(elapsed, 0.5)
		self.assertEqual(emitted, ["Primeira linha."])
		self.assertEqual(len(result_holder), 1)
		result = result_holder[0]
		self.assertTrue(result.aborted)
		self.assertFalse(result.completed)
		self.assertTrue(result.emitted_any)

	def test_unsupported_http_statuses_memorize_host_until_reset(self):
		for status_code in (404, 405, 501):
			with self.subTest(status_code=status_code):
				self.server.reset_state()
				self.server.stream_status = status_code
				self.local_stream.reset_stream_support_cache()

				emitted = []
				res1 = self.local_stream.stream_translate(
					"Hello world.",
					to_language="pt",
					from_language="en",
					url=f"{self.base_url}/v1/translate",
					timeout=2.0,
					on_line=emitted.append,
				)
				self.assertTrue(res1.unsupported)
				self.assertFalse(res1.completed)
				self.assertFalse(res1.emitted_any)
				self.assertEqual(emitted, [])
				self.assertEqual(self.server.stream_requests, 1)

				res2 = self.local_stream.stream_translate(
					"Second request.",
					to_language="pt",
					from_language="en",
					url=f"{self.base_url}/v1/translate",
					timeout=2.0,
					on_line=emitted.append,
				)
				self.assertTrue(res2.unsupported)
				self.assertEqual(self.server.stream_requests, 1)

				self.local_stream.reset_stream_support_cache()
				self.server.stream_status = 200
				self.server.stream_lines = ["Agora suportado."]
				res3 = self.local_stream.stream_translate(
					"Third request.",
					to_language="pt",
					from_language="en",
					url=f"{self.base_url}/v1/translate",
					timeout=2.0,
					on_line=emitted.append,
				)
				self.assertTrue(res3.completed)
				self.assertFalse(res3.unsupported)
				self.assertEqual(emitted, ["Agora suportado."])
				self.assertEqual(self.server.stream_requests, 2)


class TestLocalStreamAddonIntegration(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.server = _FakeStreamHTTPServer(("127.0.0.1", 0), _FakeStreamHandler)
		cls.port = cls.server.server_address[1]
		cls.base_url = f"http://127.0.0.1:{cls.port}"
		cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
		cls.thread.start()

	@classmethod
	def tearDownClass(cls):
		cls.server.close_gate.set()
		cls.server.release_second_line.set()
		cls.server.release_done_only.set()
		cls.server.shutdown()
		cls.server.server_close()
		cls.thread.join(timeout=2.0)

	def setUp(self):
		self.server.reset_state()
		self.pkg = _load_translate_package()
		self.local_stream = _load_local_stream_module()
		self.local_stream.reset_stream_support_cache()
		self.pkg.local_server.close_connections()

		self.pkg._translationCache.clear()
		self.pkg._enableTranslation = True
		self.pkg._lastTranslatedText = None
		self.pkg._gpObject = MagicMock()
		self.pkg._gpObject.language = "pt"
		self.pkg.globalVars.focusObject.appModule.appName = "testapp"
		self.pkg.config.conf["translate"]["engine"] = self.pkg.ENGINE_LOCAL
		self.pkg.config.conf["translate"]["localTargetLang"] = "pt"
		self.pkg.config.conf["translate"]["localServerUrl"] = f"{self.base_url}/v1/translate"
		self.pkg.config.conf["translate"]["timeout"] = 3

		self.spoken_sequences = []
		self._orig_speech_sequence = getattr(self.pkg, "SpeechSequence", None)
		speech_seq_cls = _install_nvda_stubs()
		self.pkg.SpeechSequence = speech_seq_cls
		self._orig_nvda_speak = self.pkg._nvdaSpeak
		self.pkg._nvdaSpeak = lambda seq, *args, **kwargs: self.spoken_sequences.append(list(seq))
		self._orig_nvda_cancel = getattr(self.pkg, "_nvdaCancelSpeech", None)
		if hasattr(self.pkg, "_nvdaCancelSpeech"):
			self.pkg._nvdaCancelSpeech = MagicMock()

	def tearDown(self):
		self.server.close_gate.set()
		self.server.release_second_line.set()
		self.server.release_done_only.set()
		if hasattr(self, "pkg"):
			self.pkg.SpeechSequence = self._orig_speech_sequence
			self.pkg._nvdaSpeak = self._orig_nvda_speak
			if hasattr(self.pkg, "_nvdaCancelSpeech"):
				self.pkg._nvdaCancelSpeech = self._orig_nvda_cancel
			self.pkg.local_server.close_connections()
		if hasattr(self, "local_stream"):
			self.local_stream.reset_stream_support_cache()

	def test_speak_streams_lines_incrementally_and_populates_cache(self):
		self.server.hold_before_second_line = True
		first_spoken_event = threading.Event()
		second_sent_at_first_speak = []

		def capture_speak(seq, *args, **kwargs):
			items = list(seq)
			self.spoken_sequences.append(items)
			if len(self.spoken_sequences) == 1:
				second_sent_at_first_speak.append(self.server.second_line_sent.is_set())
				first_spoken_event.set()
				self.server.release_second_line.set()

		self.pkg._nvdaSpeak = capture_speak

		source_text = "First paragraph.\nSecond paragraph."
		with patch.object(self.pkg.mtranslate, "translate") as mock_google:
			self.pkg.speak([source_text])
			mock_google.assert_not_called()

		self.assertTrue(first_spoken_event.is_set())
		self.assertEqual(second_sent_at_first_speak, [False])
		self.assertEqual(
			self.spoken_sequences,
			[["Primeira linha."], ["Segunda linha."]],
		)
		self.assertEqual(self.server.stream_requests, 1)
		self.assertEqual(self.server.translate_requests, 0)
		app_cache = self.pkg._translationCache.get("testapp", {})
		self.assertEqual(app_cache.get(source_text), "Primeira linha.\nSegunda linha.")

	def test_cancel_speech_aborts_active_stream_blocks_late_chunks_and_skips_partial_cache(self):
		self.assertTrue(
			hasattr(self.pkg, "cancelSpeech"),
			"Expected cancelSpeech hook in globalPlugins.translate.__init__",
		)
		self.server.hold_forever_after_first = True
		first_spoken = threading.Event()
		late_chunks = []

		def capture_speak(seq, *args, **kwargs):
			items = list(seq)
			self.spoken_sequences.append(items)
			if len(self.spoken_sequences) == 1:
				first_spoken.set()
			else:
				late_chunks.append(items)

		self.pkg._nvdaSpeak = capture_speak

		source_text = "First long paragraph.\nSecond long paragraph."
		worker = threading.Thread(target=self.pkg.speak, args=([source_text],), daemon=True)
		worker.start()

		self.assertTrue(first_spoken.wait(timeout=1.5), "First streamed line was not spoken.")

		t0 = time.monotonic()
		self.pkg.cancelSpeech()
		worker.join(timeout=1.5)
		elapsed = time.monotonic() - t0

		self.assertFalse(worker.is_alive(), "speak() did not abort quickly after cancelSpeech().")
		self.assertLess(elapsed, 0.5)
		self.assertEqual(self.spoken_sequences, [["Primeira linha."]])
		self.assertEqual(late_chunks, [])
		app_cache = self.pkg._translationCache.get("testapp", {})
		self.assertNotIn(source_text, app_cache)
		self.assertNotIn("First long paragraph.", app_cache)

	def test_cancel_speech_generation_id_blocks_delayed_on_line_callback(self):
		self.assertTrue(
			hasattr(self.pkg, "cancelSpeech"),
			"Expected cancelSpeech hook in globalPlugins.translate.__init__",
		)
		captured_on_line = []
		first_emitted = threading.Event()
		allow_late_chunk = threading.Event()

		def fake_stream_translate(text, to_language, from_language="auto", url="", timeout=5.0, on_line=None, cancel_handle=None):
			captured_on_line.append(on_line)
			if on_line is not None:
				on_line("Linha antes do cancelamento.")
			first_emitted.set()
			allow_late_chunk.wait(timeout=1.5)
			if on_line is not None:
				on_line("Chunk atrasado apos cancelSpeech.")
			return self.local_stream.StreamResult(
				text="Linha antes do cancelamento.",
				completed=False,
				emitted_any=True,
				aborted=True,
				unsupported=False,
			)

		source_text = "First delayed line.\nSecond delayed line."
		with patch.object(self.local_stream, "stream_translate", side_effect=fake_stream_translate):
			worker = threading.Thread(target=self.pkg.speak, args=([source_text],), daemon=True)
			worker.start()
			self.assertTrue(first_emitted.wait(timeout=1.5))
			self.pkg.cancelSpeech()
			allow_late_chunk.set()
			worker.join(timeout=1.5)

		self.assertFalse(worker.is_alive())
		self.assertEqual(self.spoken_sequences, [["Linha antes do cancelamento."]])
		app_cache = self.pkg._translationCache.get("testapp", {})
		self.assertNotIn(source_text, app_cache)

	def test_fallback_to_v1_translate_on_404_memorizes_host_and_never_calls_mtranslate(self):
		self.server.stream_status = 404

		with patch.object(self.pkg.mtranslate, "translate") as mock_google:
			self.pkg.speak(["Hello fallback one."])
			self.pkg.speak(["Hello fallback two."])
			mock_google.assert_not_called()

		self.assertEqual(self.server.stream_requests, 1)
		self.assertEqual(self.server.translate_requests, 2)
		self.assertEqual(
			self.spoken_sequences,
			[["[pt] Hello fallback one."], ["[pt] Hello fallback two."]],
		)

		self.local_stream.reset_stream_support_cache()
		self.server.stream_status = 200
		self.server.stream_lines = ["Voltou a fazer stream."]
		with patch.object(self.pkg.mtranslate, "translate") as mock_google:
			self.pkg.speak(["Hello stream restored."])
			mock_google.assert_not_called()

		self.assertEqual(self.server.stream_requests, 2)
		self.assertEqual(self.spoken_sequences[-1], ["Voltou a fazer stream."])

	def test_ram_cache_hit_makes_zero_http_requests(self):
		cached_source = "Already translated text.\nSecond cached line."
		self.pkg._translationCache["testapp"] = {
			cached_source: "Texto ja traduzido.\nSegunda linha em cache.",
			"Already translated text.": "Texto ja traduzido.",
			"Second cached line.": "Segunda linha em cache.",
		}

		self.pkg.speak([cached_source])

		self.assertEqual(self.server.stream_requests, 0)
		self.assertEqual(self.server.translate_requests, 0)
		self.assertEqual(
			self.spoken_sequences,
			[["Texto ja traduzido.\nSegunda linha em cache."]],
		)

	def test_speech_sequence_with_commands_stays_synchronous_and_preserves_order(self):
		class IndexCommand:
			def __init__(self, index):
				self.index = index

		class CallbackCommand:
			pass

		class BeepCommand:
			def __init__(self, hz=440, length=50):
				self.hz = hz
				self.length = length

		class WaveFileCommand:
			def __init__(self, file_name="click.wav"):
				self.fileName = file_name

		idx1 = IndexCommand(1)
		cb = CallbackCommand()
		beep = BeepCommand(880, 40)
		wave = WaveFileCommand("notify.wav")
		idx2 = IndexCommand(2)

		with patch.object(self.pkg.mtranslate, "translate") as mock_google:
			self.pkg.speak([idx1, "First segment.", cb, beep, "Second segment.", wave, idx2])
			mock_google.assert_not_called()

		self.assertEqual(self.server.stream_requests, 0)
		self.assertEqual(self.server.translate_requests, 2)
		self.assertEqual(len(self.spoken_sequences), 1)
		self.assertEqual(
			self.spoken_sequences[0],
			[idx1, "[pt] First segment.", cb, beep, "[pt] Second segment.", wave, idx2],
		)

	def test_speech_sequence_with_lightweight_commands_uses_stream_and_populates_cache(self):
		class LangChangeCommand:
			def __init__(self, lang):
				self.lang = lang

		class BreakCommand:
			def __init__(self, time_ms=50):
				self.time = time_ms

		class PitchCommand:
			def __init__(self, offset=10):
				self.offset = offset

		class CharacterModeCommand:
			def __init__(self, state=False):
				self.state = state

		class EndUtteranceCommand:
			pass

		# Case 1: Typical NVDA speech sequence with lightweight wrapper commands around multiline text
		self.server.stream_lines = ["Primeira frase aqui.", "Segunda frase aqui."]
		seq_single_block = [
			LangChangeCommand("en"),
			PitchCommand(5),
			CharacterModeCommand(False),
			"First sentence here.\nSecond sentence here.",
			BreakCommand(50),
			EndUtteranceCommand(),
		]
		with patch.object(self.pkg.mtranslate, "translate") as mock_google:
			self.pkg.speak(seq_single_block)
			mock_google.assert_not_called()

		self.assertEqual(self.server.stream_requests, 1)
		self.assertEqual(self.server.translate_requests, 0)
		self.assertEqual(
			self.spoken_sequences,
			[["Primeira frase aqui."], ["Segunda frase aqui."]],
		)
		self.assertEqual(len(self.server.stream_payloads), 1)
		sent_text_1 = self.server.stream_payloads[0].get("query.text", "")
		self.assertIn("First sentence here.", sent_text_1)
		self.assertIn("Second sentence here.", sent_text_1)
		app_cache = self.pkg._translationCache.get("testapp", {})
		self.assertEqual(
			app_cache.get(sent_text_1),
			"Primeira frase aqui.\nSegunda frase aqui.",
		)

		# Case 2: Multiple text chunks separated by lightweight BreakCommand
		self.spoken_sequences.clear()
		self.server.stream_lines = ["Normalizacao de URL de stream funciona de forma limpa."]
		seq_split_chunks = [
			"Stream ",
			BreakCommand(20),
			"URL normalization works cleanly.",
			EndUtteranceCommand(),
		]
		with patch.object(self.pkg.mtranslate, "translate") as mock_google:
			self.pkg.speak(seq_split_chunks)
			mock_google.assert_not_called()

		self.assertEqual(self.server.stream_requests, 2)
		self.assertEqual(self.server.translate_requests, 0)
		self.assertEqual(
			self.spoken_sequences,
			[["Normalizacao de URL de stream funciona de forma limpa."]],
		)
		self.assertEqual(len(self.server.stream_payloads), 2)
		sent_text_2 = self.server.stream_payloads[1].get("query.text", "")
		self.assertIn("Stream", sent_text_2)
		self.assertIn("URL normalization works cleanly.", sent_text_2)
		app_cache = self.pkg._translationCache.get("testapp", {})
		self.assertEqual(
			app_cache.get(sent_text_2),
			"Normalizacao de URL de stream funciona de forma limpa.",
		)

	def test_stream_logs_diagnostic_info_entry_on_completion_and_cache_hit(self):
		# Streaming completion log (non-cached incremental lines)
		self.server.stream_lines = ["Linha um.", "Linha dois."]

		with patch.object(self.pkg.logHandler.log, "info", new=MagicMock()) as mock_info, patch.object(
			self.pkg.mtranslate, "translate"
		) as mock_google:
			self.pkg.speak(["Line one.\nLine two."])
			mock_google.assert_not_called()

			info_messages = [
				call.args[0] if call.args else ""
				for call in mock_info.call_args_list
			]
		stream_logs = [msg for msg in info_messages if "Translate stream:" in str(msg)]
		self.assertTrue(
			stream_logs,
			f"Expected INFO log containing 'Translate stream:', got: {info_messages!r}",
		)
		self.assertTrue(
			any("ms" in str(msg) or "Line one." in str(msg) for msg in stream_logs),
			f"Expected timing or snippet details in stream INFO log, got: {stream_logs!r}",
		)

		# Streaming server-side cache hit log (done-only with cached=True)
		self.server.reset_state()
		self.server.stream_done_only_text = "Medicoes cientificas"
		self.server.stream_done_cached = True

		with patch.object(self.pkg.logHandler.log, "info", new=MagicMock()) as mock_info, patch.object(
			self.pkg.mtranslate, "translate"
		) as mock_google:
			self.pkg.speak(["Scientific measurements log check"])
			mock_google.assert_not_called()

			cached_info_messages = [
				call.args[0] if call.args else ""
				for call in mock_info.call_args_list
			]
		cached_stream_logs = [msg for msg in cached_info_messages if "Translate stream:" in str(msg)]
		self.assertTrue(
			cached_stream_logs,
			f"Expected INFO log containing 'Translate stream:' for cached done event, got: {cached_info_messages!r}",
		)
		self.assertTrue(
			any("cached" in str(msg).lower() for msg in cached_stream_logs),
			f"Expected 'cached' status in stream INFO log, got: {cached_stream_logs!r}",
		)

	def test_non_local_engine_never_calls_local_stream(self):
		self.pkg.config.conf["translate"]["engine"] = self.pkg.ENGINE_GOOGLE

		with patch.object(
			self.local_stream, "stream_translate", side_effect=AssertionError("local_stream must not be called")
		) as mock_stream, patch.object(
			self.pkg.mtranslate, "translate", return_value="Traducao Google"
		) as mock_google:
			self.pkg.speak(["Hello from Google engine."])
			mock_stream.assert_not_called()
			mock_google.assert_called_once()

		self.assertEqual(self.server.stream_requests, 0)
		self.assertEqual(self.server.translate_requests, 0)
		self.assertEqual(self.spoken_sequences, [["Traducao Google"]])

	def test_configured_stream_url_works_for_both_sync_and_stream_paths(self):
		class IndexCommand:
			def __init__(self, index):
				self.index = index

		stream_configured_url = f"{self.base_url}/v1/translate/stream"
		self.pkg.config.conf["translate"]["localServerUrl"] = stream_configured_url

		self.assertEqual(
			self.local_stream.derive_stream_url(stream_configured_url),
			stream_configured_url,
		)

		idx = IndexCommand(7)
		with patch.object(self.pkg.mtranslate, "translate") as mock_google:
			self.pkg.speak([idx, "Command bound text."])
			mock_google.assert_not_called()

		self.assertEqual(self.server.stream_requests, 0)
		self.assertEqual(self.server.translate_requests, 1)
		self.assertEqual(self.spoken_sequences, [[idx, "[pt] Command bound text."]])

		self.assertEqual(
			self.pkg.local_server.normalize_endpoint_url(stream_configured_url),
			f"{self.base_url}/v1/translate",
		)

		self.server.stream_lines = ["Texto via stream configurado."]
		with patch.object(self.pkg.mtranslate, "translate") as mock_google:
			self.pkg.speak(["Plain text over configured stream URL."])
			mock_google.assert_not_called()

		self.assertEqual(self.server.stream_requests, 1)
		self.assertEqual(self.server.translate_requests, 1)
		self.assertEqual(self.spoken_sequences[-1], ["Texto via stream configurado."])

	def test_stream_done_only_cache_hit_speaks_updates_last_text_and_cache(self):
		self.server.stream_done_only_text = "Medições científicas"
		self.server.stream_done_cached = True

		source_text = "Scientific measurements"
		with patch.object(self.pkg.mtranslate, "translate") as mock_google:
			self.pkg.speak([source_text])
			mock_google.assert_not_called()

		self.assertEqual(self.server.stream_requests, 1)
		self.assertEqual(self.server.translate_requests, 0)
		self.assertEqual(self.spoken_sequences, [["Medições científicas"]])
		self.assertEqual(self.pkg._lastTranslatedText, "Medições científicas")
		app_cache = self.pkg._translationCache.get("testapp", {})
		self.assertEqual(app_cache.get(source_text), "Medições científicas")

	def test_stream_done_only_cache_hit_respects_prior_cancel_speech(self):
		self.server.stream_done_only_text = "Medições científicas"
		self.server.stream_done_cached = True
		self.server.hold_before_done_only = True

		source_text = "Scientific measurements cancelled"
		worker = threading.Thread(target=self.pkg.speak, args=([source_text],), daemon=True)
		worker.start()

		self.assertTrue(
			self.server.done_only_started.wait(timeout=1.5),
			"Stream request did not reach fake server.",
		)
		self.pkg.cancelSpeech()
		self.server.release_done_only.set()
		worker.join(timeout=1.5)

		self.assertFalse(worker.is_alive())
		self.assertEqual(self.spoken_sequences, [])
		self.assertIsNone(self.pkg._lastTranslatedText)
		app_cache = self.pkg._translationCache.get("testapp", {})
		self.assertNotIn(source_text, app_cache)


if __name__ == "__main__":
	unittest.main(verbosity=2)
