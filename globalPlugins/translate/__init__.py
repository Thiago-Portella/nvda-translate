# *-* coding: utf-8 *-*
import os, sys, codecs, re
import globalVars
import globalPluginHandler, logHandler, scriptHandler
import api
import ui, wx, gui
import config
import speech
from speech.types import SpeechSequence
from speech.priorities import Spri
import json
curDir = os.path.abspath(os.path.dirname(__file__))
logHandler.log.info("Importing modules from %s" % curDir)
sys.path.insert(0, curDir)
import mtranslate
import libretrans
import lingva
import deepl
import openai_api
import gemini_api
import bing_api
import openrouter_api
from . import local_server
from . import local_stream
import addonHandler, languageHandler

addonHandler.initTranslation()

import threading

ENGINE_GOOGLE = "google"
ENGINE_LINGVA = "lingva"
ENGINE_LIBRETRANSLATE = "libretranslate"
ENGINE_DEEPL = "deepl"
ENGINE_OPENAI = "openai"
ENGINE_GEMINI = "gemini"
ENGINE_LOCAL = "local"
ENGINE_BING = "bing"
ENGINE_OPENROUTER = "openrouter"

config.conf.spec["translate"] = {
	"engine": 'string(default="google")',
	"lingvaUrl": 'string(default="https://lingva.ml")',
	"libretranslateUrl": 'string(default="https://libretranslate.com")',
	"libretranslateApiKey": 'string(default="")',
	"deeplApiKey": 'string(default="")',
	"openaiApiKey": 'string(default="")',
	"openaiModel": 'string(default="gpt-5.4-mini")',
	"openaiModelsList": 'string(default="gpt-5.4-mini,gpt-5.5-pro")',
	"geminiApiKey": 'string(default="")',
	"geminiModel": 'string(default="gemini-3.5-flash")',
	"geminiModelsList": 'string(default="gemini-3.5-flash,gemini-3.5-pro")',
	"bingApiKey": 'string(default="")',
	"bingRegion": 'string(default="")',
	"openrouterApiKey": 'string(default="")',
	"openrouterModel": 'string(default="deepseek/deepseek-chat")',
	"openrouterModelsList": 'string(default="deepseek/deepseek-chat,google/gemini-2.5-flash")',
	"localServerUrl": 'string(default="http://127.0.0.1:11888/v1/translate")',
	"localTargetLang": 'string(default="")',
	"timeout": 'integer(default=5, min=1, max=30)',
	"localModelId": 'string(default="")',
	"localDevice": 'string(default="auto")',
	"modelsDrive": 'string(default="")',
	"localIdleTimeout": 'integer(default=5)',
	"localBeamSize": 'string(default="quality")',
}

_translationCache = {}
_cacheLock = threading.Lock()
_cacheModified = False

def update_cache(appTable, key, value):
        global _cacheModified, _cacheLock
        if not key or not value or str(key).strip() == str(value).strip():
                return
        with _cacheLock:
                if appTable.get(key) != value:
                        appTable[key] = value
                        _cacheModified = True

_nvdaSpeak = None
_nvdaCancelSpeech = None
_gpObject = None
_lastError = 0
_enableTranslation = False
_lastTranslatedText = None
_lastTranslatedTextTime = 0
_localTranslateWarningShown = False
_streamLock = threading.Lock()
_streamGeneration = 0
_activeStreamHandle = None
_streamDispatch = None
_STREAM_BLOCKING_COMMANDS = frozenset({"IndexCommand", "CallbackCommand", "BeepCommand", "WaveFileCommand"})




def _placeholders_survived(template_str, count):
        if not template_str:
                return False
        for i in range(count):
                if ("{%d}" % i) not in template_str:
                        return False
        return True


def _execute_engine_translation(text, source_lang="auto"):
        global _gpObject, _localTranslateWarningShown
        engine = config.conf["translate"]["engine"]
        target_lang = config.conf["translate"]["localTargetLang"]
        if not target_lang:
                target_lang = _gpObject.language

        try:
                timeout = int(config.conf["translate"]["timeout"])
        except Exception:
                timeout = 5

        if engine == ENGINE_LINGVA:
                url = config.conf["translate"]["lingvaUrl"]
                return lingva.translate(text, target_lang, source_language=source_lang, instance_url=url, timeout=timeout)
        elif engine == ENGINE_LIBRETRANSLATE:
                url = config.conf["translate"]["libretranslateUrl"]
                api_key = config.conf["translate"]["libretranslateApiKey"]
                return libretrans.translate(text, target_lang, source_language=source_lang, url=url, api_key=api_key, timeout=timeout)
        elif engine == ENGINE_DEEPL:
                api_key = config.conf["translate"]["deeplApiKey"]
                return deepl.translate(text, target_lang, api_key, timeout=timeout)
        elif engine == ENGINE_OPENAI:
                api_key = config.conf["translate"]["openaiApiKey"]
                model = config.conf["translate"]["openaiModel"]
                return openai_api.translate(text, target_lang, api_key, model=model, timeout=timeout)
        elif engine == ENGINE_GEMINI:
                api_key = config.conf["translate"]["geminiApiKey"]
                model = config.conf["translate"]["geminiModel"]
                return gemini_api.translate(text, target_lang, api_key, model=model, timeout=timeout)
        elif engine == ENGINE_BING:
                api_key = config.conf["translate"]["bingApiKey"]
                region = config.conf["translate"]["bingRegion"]
                return bing_api.translate(text, target_lang, api_key, region=region, timeout=timeout)
        elif engine == ENGINE_OPENROUTER:
                api_key = config.conf["translate"]["openrouterApiKey"]
                model = config.conf["translate"]["openrouterModel"]
                return openrouter_api.translate(text, target_lang, api_key, model=model, timeout=timeout)
        elif engine == ENGINE_LOCAL:
                url = config.conf["translate"]["localServerUrl"]
                return local_server.translate(text, target_lang, from_language=source_lang, url=url, timeout=timeout)
        else:
                return mtranslate.translate(text, target_lang, from_language=source_lang, timeout=timeout)


def normalize_placeholders(translated_text):
        if not translated_text:
                return translated_text
        import re
        # Match curly, square, or round brackets containing English, Arabic, or Persian digits
        pattern = r'([\{\[\(])\s*([0-9\u0660-\u0669\u06f0-\u06f9]+)\s*([\}\]\)])'
        
        digit_map = {
                '٠': '0', '١': '1', '٢': '2', '٣': '3', '٤': '4', '٥': '5', '٦': '6', '٧': '7', '٨': '8', '٩': '9',
                '۰': '0', '۱': '1', '۲': '2', '۳': '3', '۴': '4', '۵': '5', '۶': '6', '۷': '7', '۸': '8', '٩': '9'
        }
        
        def replace_placeholder(match):
                digit_str = match.group(2)
                english_digit = "".join(digit_map.get(c, c) for c in digit_str)
                return "{" + english_digit + "}"
                
        normalized = re.sub(pattern, replace_placeholder, translated_text)
        normalized = re.sub(r'\{\s*(\d+)\s*\}', r'{\1}', normalized)
        return normalized


def safe_format(template_str, numbers):
        if not numbers:
                return template_str
        result = template_str
        for i, num in enumerate(numbers):
                placeholder = "{%d}" % i
                if placeholder in result:
                        result = result.replace(placeholder, num)
                else:
                        result += " (%s)" % num
        return result



def is_already_target_language(text, target_lang):
        if not text or not target_lang:
                return False
        tl = target_lang.lower().replace("_", "-")
        
        # Arabic target: if text contains Arabic characters and no foreign alphabets (or >= foreign alphabets)
        if tl.startswith("ar"):
                arabic_count = sum(1 for c in text if '\u0600' <= c <= '\u06FF' or '\u0750' <= c <= '\u077F' or '\u08A0' <= c <= '\u08FF' or '\uFB50' <= c <= '\uFDFF' or '\uFE70' <= c <= '\uFEFF')
                if arabic_count > 0:
                        latin_count = sum(1 for c in text if c.isascii() and c.isalpha())
                        cyrillic_count = sum(1 for c in text if '\u0400' <= c <= '\u04FF')
                        cjk_count = sum(1 for c in text if '\u4E00' <= c <= '\u9FFF' or '\u3040' <= c <= '\u30FF' or '\uAC00' <= c <= '\uD7AF')
                        foreign_count = latin_count + cyrillic_count + cjk_count
                        if foreign_count == 0 or arabic_count >= foreign_count:
                                return True
        elif tl.startswith("he") or tl.startswith("iw"):
                hebrew_count = sum(1 for c in text if '\u0590' <= c <= '\u05FF')
                if hebrew_count > 0 and sum(1 for c in text if c.isascii() and c.isalpha()) == 0:
                        return True
        elif tl.startswith("el"):
                greek_count = sum(1 for c in text if '\u0370' <= c <= '\u03FF')
                if greek_count > 0 and sum(1 for c in text if c.isascii() and c.isalpha()) == 0:
                        return True
        elif tl.startswith("ko"):
                hangul_count = sum(1 for c in text if '\uAC00' <= c <= '\uD7AF' or '\u1100' <= c <= '\u11FF')
                if hangul_count > 0 and sum(1 for c in text if c.isascii() and c.isalpha()) == 0:
                        return True
        elif tl.startswith("ja"):
                kana_count = sum(1 for c in text if '\u3040' <= c <= '\u309F' or '\u30A0' <= c <= '\u30FF')
                if kana_count > 0 and sum(1 for c in text if c.isascii() and c.isalpha()) == 0:
                        return True
        return False


def translate_single_line_core(line, appTable, target_lang):
        stripped_line = line.strip()
        if not stripped_line:
                return line

        # Rule 1: Skip translation entirely if the line contains no alphabetic characters.
        if not any(c.isalpha() for c in stripped_line):
                return line

        # Rule 2: Skip translation entirely if the line contains exactly one Latin character (e.g. isolated keys like "g" or "A").
        letters = [c for c in stripped_line if c.isalpha()]
        if len(letters) == 1 and letters[0].isascii():
                return line

        # Rule 3: Skip translation entirely (0ms) if the text is already written in the target language script.
        if is_already_target_language(stripped_line, target_lang):
                return line

        # Check exact RAM cache hit
        cached_line = appTable.get(line, None)
        if cached_line is not None:
                return cached_line

        # Number isolation logic to maximize cache hits and eliminate latency on dynamic numbers
        has_digits = any(c.isdigit() for c in stripped_line)
        if has_digits:
                import re
                numbers = re.findall(r'\d+(?:\.\d+)?', stripped_line)
                if numbers:
                        # Replace numbers with placeholders {0}, {1}, etc.
                        template_parts = []
                        last_idx = 0
                        for i, match in enumerate(re.finditer(r'\d+(?:\.\d+)?', stripped_line)):
                                template_parts.append(stripped_line[last_idx:match.start()])
                                template_parts.append("{%d}" % i)
                                last_idx = match.end()
                        template_parts.append(stripped_line[last_idx:])
                        line_template = "".join(template_parts)

                # If template has no letters (e.g. "{0}"), format and return immediately
                if not any(c.isalpha() for c in line_template):
                        return safe_format(line_template, numbers)

                # Check template RAM cache hit
                cached_template = appTable.get(line_template, None)
                if cached_template is not None:
                        result = safe_format(cached_template, numbers)
                        update_cache(appTable, line, result)
                        return result

                # Cache miss: translate the template using neural engine auto-detection
                try:
                        translated_template = _execute_engine_translation(line_template, source_lang="auto")
                        if translated_template and translated_template.strip() and translated_template.strip() != line_template.strip():
                                normalized = normalize_placeholders(translated_template)
                                if _placeholders_survived(normalized, len(numbers)):
                                        update_cache(appTable, line_template, normalized)
                                        result = safe_format(normalized, numbers)
                                        update_cache(appTable, line, result)
                                        return result
                                else:
                                        # Placeholders were dropped/corrupted by engine: fallback to direct literal line translation
                                        translated_direct = _execute_engine_translation(stripped_line, source_lang="auto")
                                        if translated_direct and translated_direct.strip() and translated_direct.strip() != stripped_line:
                                                update_cache(appTable, line, translated_direct)
                                                return translated_direct
                                        return line
                        else:
                                # Failed to translate or returned identical template: don't cache failure in RAM
                                return safe_format(line_template, numbers)
                except Exception as e:
                        logHandler.log.error("Template translation failed: %s" % e)
                        return line

        # No digits: translate directly using engine auto-detection
        try:
                translated_val = _execute_engine_translation(stripped_line, source_lang="auto")
                if translated_val and translated_val.strip() and translated_val.strip() != stripped_line:
                        update_cache(appTable, line, translated_val)
                        return translated_val
                else:
                        # Failed to translate or returned identical text: don't cache failure in RAM
                        return line
        except Exception as e:
                logHandler.log.error("Direct translation failed: %s" % e)
                return line


def translate_single_line(line, appTable, target_lang):
        return translate_single_line_core(line, appTable, target_lang)



def translate(text):
        global _translationCache, _enableTranslation, _gpObject

        try:
                appName = globalVars.focusObject.appModule.appName
        except:
                appName = "__global__"
                
        if _gpObject is None or _enableTranslation is False:
                return text

        if not text or not text.strip():
                return text

        appTable = _translationCache.get(appName, None)
        if appTable is None:
                appTable = {}
                _translationCache[appName] = appTable

        target_lang = config.conf["translate"]["localTargetLang"]
        if not target_lang:
                target_lang = _gpObject.language

        # Split line by line for precise caching, zero repetition loops, and instant response times
        lines = text.splitlines()
        translated_lines = []
        import time
        t0 = time.time()
        
        # Globally swap execute helper during this call to track engine calls
        global _execute_engine_translation
        original_execute = _execute_engine_translation
        engine_calls = [0]
        
        def tracked_execute(*args, **kwargs):
                engine_calls[0] += 1
                return original_execute(*args, **kwargs)
                
        _execute_engine_translation = tracked_execute
        
        try:
                for line in lines:
                        translated_lines.append(translate_single_line(line, appTable, target_lang))
        finally:
                _execute_engine_translation = original_execute

        # Log total latency if we hit the engine
        if engine_calls[0] > 0:
                elapsed = (time.time() - t0) * 1000
                logHandler.log.info("SNELL: Translate call took %.1fms for text: %r" % (elapsed, text))

        if "\r\n" in text:
                return "\r\n".join(translated_lines)
        return "\n".join(translated_lines)





def _get_current_app_name():
        try:
                return globalVars.focusObject.appModule.appName
        except Exception as exc:
                logHandler.log.debug("Falling back to global app cache key: %s" % exc)
                return "__global__"


def _line_needs_remote_translation(line, appTable, target_lang):
        stripped = line.strip()
        if not stripped or not any(c.isalpha() for c in stripped):
                return False
        letters = [c for c in stripped if c.isalpha()]
        if len(letters) == 1 and letters[0].isascii():
                return False
        if is_already_target_language(stripped, target_lang):
                return False
        return appTable.get(line, None) is None


def _text_needs_remote_translation(text, appTable, target_lang):
        if not text or not text.strip():
                return False
        if appTable.get(text, None) is not None:
                return False
        return any(_line_needs_remote_translation(line, appTable, target_lang) for line in text.splitlines())


def _dispatch_stream_chunk(generation_id, line_text, *args, **kwargs):
        def _emit():
                global _lastTranslatedText
                with _streamLock:
                        if generation_id != _streamGeneration:
                                return
                _lastTranslatedText = line_text
                _nvdaSpeak(SpeechSequence([line_text]), *args, **kwargs)

        if _streamDispatch is not None:
                _streamDispatch(_emit)
                return
        # Only defer to wx.CallAfter when a real wx app exists and we are off the UI thread.
        wx_app = getattr(wx, "GetApp", None)
        wx_is_main = getattr(wx, "IsMainThread", None)
        wx_call_after = getattr(wx, "CallAfter", None)
        if callable(wx_app) and callable(wx_is_main) and callable(wx_call_after):
                app_instance = wx_app()
                if app_instance is not None and type(app_instance).__module__.startswith("wx") and not wx_is_main():
                        wx_call_after(_emit)
                        return
        _emit()


def cancelSpeech(*args, **kwargs):
        global _streamGeneration, _activeStreamHandle
        with _streamLock:
                _streamGeneration += 1
                handle = _activeStreamHandle
                _activeStreamHandle = None
        if handle is not None:
                handle.abort()
        local_stream.abort_active_streams()
        if _nvdaCancelSpeech is not None:
                return _nvdaCancelSpeech(*args, **kwargs)
        return None


def _join_stream_text_items(text_items):
        if len(text_items) == 1:
                return text_items[0]
        parts = []
        for item in text_items:
                if not item:
                        continue
                if parts and not parts[-1][-1].isspace() and not item[0].isspace():
                        parts.append("\n")
                parts.append(item)
        return "".join(parts)


def _try_stream_local_speak(speechSequence, *args, **kwargs):
        global _activeStreamHandle, _lastTranslatedText
        if _gpObject is None or config.conf["translate"]["engine"] != ENGINE_LOCAL:
                return False
        seq_items = list(speechSequence)
        if not seq_items:
                return False
        if any(not isinstance(item, str) and type(item).__name__ in _STREAM_BLOCKING_COMMANDS for item in seq_items):
                return False
        text_items = [item for item in seq_items if isinstance(item, str)]
        if not text_items:
                return False
        source_text = _join_stream_text_items(text_items)

        target_lang = config.conf["translate"]["localTargetLang"] or _gpObject.language
        appName = _get_current_app_name()
        appTable = _translationCache.get(appName)
        if appTable is None:
                appTable = {}
                _translationCache[appName] = appTable

        if not _text_needs_remote_translation(source_text, appTable, target_lang):
                return False

        raw_url = config.conf["translate"]["localServerUrl"]
        if not local_stream.is_stream_supported(raw_url):
                return False

        try:
                timeout = float(config.conf["translate"]["timeout"])
        except Exception as exc:
                logHandler.log.debug("Invalid local stream timeout config; defaulting to 5s: %s" % exc)
                timeout = 5.0

        handle = local_stream.StreamCancelHandle()
        with _streamLock:
                generation_id = _streamGeneration
                prev_handle = _activeStreamHandle
                _activeStreamHandle = handle
        if prev_handle is not None:
                prev_handle.abort()

        def on_line(line_text):
                _dispatch_stream_chunk(generation_id, line_text, *args, **kwargs)

        import time
        t0 = time.monotonic()
        try:
                result = local_stream.stream_translate(
                        source_text,
                        to_language=target_lang,
                        from_language="auto",
                        url=raw_url,
                        timeout=timeout,
                        on_line=on_line,
                        cancel_handle=handle,
                )
        finally:
                with _streamLock:
                        if _activeStreamHandle is handle:
                                _activeStreamHandle = None

        if result.completed and not result.aborted:
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                with _streamLock:
                        still_current = generation_id == _streamGeneration
                if still_current and result.text and result.text.strip():
                        if not result.emitted_any:
                                _dispatch_stream_chunk(generation_id, result.text, *args, **kwargs)
                        _lastTranslatedText = result.text
                        update_cache(appTable, source_text, result.text)
                logHandler.log.info(
                        f"Translate stream: {elapsed_ms:.1f}ms (cached={result.cached}) for text: {source_text[:60]!r}"
                )
                return True
        if result.aborted or result.emitted_any:
                return True
        # Fall back to synchronous /v1/translate only when nothing was spoken yet.
        return False


def speak(speechSequence, *args, **kwargs):
        global _enableTranslation, _lastTranslatedText

        if _enableTranslation is False:
                return _nvdaSpeak(speechSequence, *args, **kwargs)
        if _try_stream_local_speak(speechSequence, *args, **kwargs):
                return None
        newSpeechSequence = []
        for val in speechSequence:
                if isinstance(val, str):
                        v = translate(val)
                        newSpeechSequence.append(v if v is not None else val)
                else:
                        newSpeechSequence.append(val)
        _lastTranslatedText = " ".join(x if isinstance(x, str) else ""        for x in newSpeechSequence)
        return _nvdaSpeak(SpeechSequence(newSpeechSequence), *args, **kwargs)

LANG_NAMES = {
	"af": "Afrikaans", "am": "Amharic", "ar": "Arabic", "as": "Assamese",
	"az": "Azerbaijani", "be": "Belarusian", "bg": "Bulgarian", "bn": "Bengali",
	"bo": "Tibetan", "bs": "Bosnian", "ca": "Catalan", "cs": "Czech",
	"cy": "Welsh", "da": "Danish", "de": "German", "el": "Greek",
	"en": "English", "eo": "Esperanto", "es": "Spanish", "et": "Estonian",
	"eu": "Basque", "fa": "Persian", "fi": "Finnish", "fr": "French",
	"ga": "Irish", "gl": "Galician", "gu": "Gujarati", "ha": "Hausa",
	"he": "Hebrew", "hi": "Hindi", "hr": "Croatian", "hu": "Hungarian",
	"hy": "Armenian", "id": "Indonesian", "ig": "Igbo", "is": "Icelandic",
	"it": "Italian", "ja": "Japanese", "jv": "Javanese", "ka": "Georgian",
	"kk": "Kazakh", "km": "Khmer", "kn": "Kannada", "ko": "Korean",
	"ku": "Kurdish", "ky": "Kyrgyz", "lo": "Lao", "lt": "Lithuanian",
	"lv": "Latvian", "mg": "Malagasy", "mk": "Macedonian", "ml": "Malayalam",
	"mn": "Mongolian", "mr": "Marathi", "ms": "Malay", "mt": "Maltese",
	"my": "Burmese", "nb": "Norwegian Bokmal", "ne": "Nepali", "nl": "Dutch",
	"nn": "Norwegian Nynorsk", "no": "Norwegian", "or": "Odia", "pa": "Punjabi",
	"pl": "Polish", "pt": "Portuguese", "ro": "Romanian", "ru": "Russian",
	"si": "Sinhala", "sk": "Slovak", "sl": "Slovenian", "so": "Somali",
	"sq": "Albanian", "sr": "Serbian", "su": "Sundanese", "sv": "Swedish",
	"sw": "Swahili", "ta": "Tamil", "te": "Telugu", "tg": "Tajik",
	"th": "Thai", "tl": "Filipino", "tr": "Turkish", "uk": "Ukrainian",
	"ur": "Urdu", "uz": "Uzbek", "vi": "Vietnamese", "xh": "Xhosa",
	"yo": "Yoruba", "zh": "Chinese", "zu": "Zulu",
}

def get_supported_languages():
	return sorted(LANG_NAMES.items(), key=lambda x: x[1])


class TranslateSettingsPanel(gui.settingsDialogs.SettingsPanel):
	title = _("Translate")

	_ENGINE_CHOICES = [
		(ENGINE_GOOGLE, "Google Translate"),
		(ENGINE_LOCAL, _("Local Translate Server")),
		(ENGINE_LINGVA, "Lingva Translate"),
		(ENGINE_LIBRETRANSLATE, "LibreTranslate"),
		(ENGINE_DEEPL, "DeepL Translate"),
		(ENGINE_BING, "Bing Translate"),
		(ENGINE_OPENAI, "OpenAI ChatGPT"),
		(ENGINE_GEMINI, "Google Gemini"),
		(ENGINE_OPENROUTER, "OpenRouter (DeepSeek/Other)"),
	]

	def makeSettings(self, settingsSizer):
		sHelper = gui.guiHelper.BoxSizerHelper(self, sizer=settingsSizer)

		self.engineChoice = sHelper.addLabeledControl(
			_("Translation &engine:"),
			wx.Choice,
			choices=[label for _id, label in self._ENGINE_CHOICES]
		)
		engine = config.conf["translate"]["engine"]
		idx = next((i for i, (eid, _) in enumerate(self._ENGINE_CHOICES) if eid == engine), 0)
		self.engineChoice.SetSelection(idx)
		self.engineChoice.Bind(wx.EVT_CHOICE, self.onEngineChange)

		self.localServerUrl = sHelper.addLabeledControl(
			_("Local Server URL:"),
			wx.TextCtrl
		)
		self.localServerUrl.SetValue(config.conf["translate"]["localServerUrl"])

		self.testLocalServerBtn = wx.Button(self, label=_("Test Local Server"))
		self.testLocalServerBtn.Bind(wx.EVT_BUTTON, self.onTestLocalServer)
		sHelper.sizer.Add(self.testLocalServerBtn)

		self.lingvaUrl = sHelper.addLabeledControl(
			_("Lingva Translate &instance URL:"),
			wx.TextCtrl
		)
		self.lingvaUrl.SetValue(config.conf["translate"]["lingvaUrl"])

		self.libreTranslateUrl = sHelper.addLabeledControl(
			_("LibreTranslate &URL:"),
			wx.TextCtrl
		)
		self.libreTranslateUrl.SetValue(config.conf["translate"]["libretranslateUrl"])

		self.libreTranslateApiKey = sHelper.addLabeledControl(
			_("LibreTranslate API &key (optional):"),
			wx.TextCtrl
		)
		self.libreTranslateApiKey.SetValue(config.conf["translate"]["libretranslateApiKey"])

		# DeepL API Key
		self.deeplApiKey = sHelper.addLabeledControl(
			_("DeepL API &key:"),
			wx.TextCtrl
		)
		self.deeplApiKey.SetValue(config.conf["translate"]["deeplApiKey"])

		# OpenAI API Key
		self.openaiApiKey = sHelper.addLabeledControl(
			_("OpenAI API &key:"),
			wx.TextCtrl
		)
		self.openaiApiKey.SetValue(config.conf["translate"]["openaiApiKey"])

		# OpenAI Fetch Button and Choice
		self.openaiFetchBtn = wx.Button(self, label=_("Fetch OpenAI Models"))
		self.openaiFetchBtn.Bind(wx.EVT_BUTTON, self.onOpenAIFetch)
		sHelper.sizer.Add(self.openaiFetchBtn)

		self.openaiModelChoice = sHelper.addLabeledControl(
			_("OpenAI &model:"),
			wx.Choice,
			choices=[]
		)

		# Populate OpenAI models list from configuration
		openai_list = [x.strip() for x in config.conf["translate"]["openaiModelsList"].split(",") if x.strip()]
		if not openai_list:
			openai_list = ["gpt-5.4-mini", "gpt-5.5-pro"]
		self.openaiModelChoice.AppendItems(openai_list)
		saved_openai_model = config.conf["translate"]["openaiModel"]
		idx_openai = openai_list.index(saved_openai_model) if saved_openai_model in openai_list else 0
		self.openaiModelChoice.SetSelection(idx_openai)

		# Gemini API Key
		self.geminiApiKey = sHelper.addLabeledControl(
			_("Gemini API &key:"),
			wx.TextCtrl
		)
		self.geminiApiKey.SetValue(config.conf["translate"]["geminiApiKey"])

		# Gemini Fetch Button and Choice
		self.geminiFetchBtn = wx.Button(self, label=_("Fetch Gemini Models"))
		self.geminiFetchBtn.Bind(wx.EVT_BUTTON, self.onGeminiFetch)
		sHelper.sizer.Add(self.geminiFetchBtn)

		self.geminiModelChoice = sHelper.addLabeledControl(
			_("Gemini &model:"),
			wx.Choice,
			choices=[]
		)

		# Populate Gemini models list from configuration
		gemini_list = [x.strip() for x in config.conf["translate"]["geminiModelsList"].split(",") if x.strip()]
		if not gemini_list:
			gemini_list = ["gemini-3.5-flash", "gemini-3.5-pro"]
		self.geminiModelChoice.AppendItems(gemini_list)
		saved_gemini_model = config.conf["translate"]["geminiModel"]
		idx_gemini = gemini_list.index(saved_gemini_model) if saved_gemini_model in gemini_list else 0
		self.geminiModelChoice.SetSelection(idx_gemini)

		# Bing API Key & Region
		self.bingApiKey = sHelper.addLabeledControl(
			_("Bing API key:"),
			wx.TextCtrl
		)
		self.bingApiKey.SetValue(config.conf["translate"]["bingApiKey"])

		self.bingRegion = sHelper.addLabeledControl(
			_("Bing API region (optional):"),
			wx.TextCtrl
		)
		self.bingRegion.SetValue(config.conf["translate"]["bingRegion"])

		# OpenRouter API Key
		self.openrouterApiKey = sHelper.addLabeledControl(
			_("OpenRouter API key:"),
			wx.TextCtrl
		)
		self.openrouterApiKey.SetValue(config.conf["translate"]["openrouterApiKey"])

		# OpenRouter Fetch Button and Choice
		self.openrouterFetchBtn = wx.Button(self, label=_("Fetch OpenRouter Models"))
		self.openrouterFetchBtn.Bind(wx.EVT_BUTTON, self.onOpenRouterFetch)
		sHelper.sizer.Add(self.openrouterFetchBtn)

		self.openrouterModelChoice = sHelper.addLabeledControl(
			_("OpenRouter model:"),
			wx.Choice,
			choices=[]
		)

		# Populate OpenRouter models list from configuration
		openrouter_list = [x.strip() for x in config.conf["translate"]["openrouterModelsList"].split(",") if x.strip()]
		if not openrouter_list:
			openrouter_list = ["deepseek/deepseek-chat", "google/gemini-2.5-flash"]
		self.openrouterModelChoice.AppendItems(openrouter_list)
		saved_openrouter_model = config.conf["translate"]["openrouterModel"]
		idx_openrouter = openrouter_list.index(saved_openrouter_model) if saved_openrouter_model in openrouter_list else 0
		self.openrouterModelChoice.SetSelection(idx_openrouter)

		self._lang_codes = [""]  # empty = match NVDA language
		self._lang_labels = [_("Match NVDA language")]
		for code, name in get_supported_languages():
			self._lang_codes.append(code)
			self._lang_labels.append("{name} ({code})".format(name=name, code=code))

		self.targetLangChoice = sHelper.addLabeledControl(
			_("&Target language:"),
			wx.Choice,
			choices=self._lang_labels
		)
		saved_lang = config.conf["translate"]["localTargetLang"]
		if saved_lang in self._lang_codes:
			self.targetLangChoice.SetSelection(self._lang_codes.index(saved_lang))
		else:
			self.targetLangChoice.SetSelection(0)

		# Translation Timeout in seconds
		try:
			saved_timeout = int(config.conf["translate"]["timeout"])
		except Exception:
			saved_timeout = 5
		self.timeoutCtrl = sHelper.addLabeledControl(
			_("Translation &timeout in seconds (1 - 30):"),
			wx.SpinCtrl,
			min=1,
			max=30,
			initial=saved_timeout
		)

		self._updateFieldsVisibility()

	def onEngineChange(self, evt):
		self._updateFieldsVisibility()

	def onTestLocalServer(self, evt):
		url = self.localServerUrl.GetValue().strip()
		self.testLocalServerBtn.Disable()
		self.testLocalServerBtn.SetLabel(_("Testing..."))

		def run():
			ok, detail = local_server.check_health(url)
			wx.CallAfter(self.onTestLocalServerDone, ok, detail)

		threading.Thread(target=run, daemon=True).start()

	def onTestLocalServerDone(self, ok, detail):
		if not self or not getattr(self, "testLocalServerBtn", None):
			return
		current_engine = None
		if getattr(self, "engineChoice", None):
			sel = self.engineChoice.GetSelection()
			if 0 <= sel < len(self._ENGINE_CHOICES):
				current_engine = self._ENGINE_CHOICES[sel][0]
		self.testLocalServerBtn.Enable(current_engine == ENGINE_LOCAL)
		self.testLocalServerBtn.SetLabel(_("Test Local Server"))
		if ok:
			gui.messageBox(
				_("Local Translate Server is online: {detail}").format(detail=detail),
				_("Success"),
				style=wx.OK | wx.ICON_INFORMATION
			)
		else:
			gui.messageBox(
				_("Local Translate Server is unreachable: {detail}").format(detail=detail),
				_("Error"),
				style=wx.OK | wx.ICON_ERROR
			)

	def _updateFieldsVisibility(self):
		if not all(hasattr(self, attr) for attr in ("engineChoice", "lingvaUrl", "libreTranslateUrl", "libreTranslateApiKey", "targetLangChoice")):
			return
		engineId = self._ENGINE_CHOICES[self.engineChoice.GetSelection()][0]
		if hasattr(self, "localServerUrl"):
			self.localServerUrl.Enable(engineId == ENGINE_LOCAL)
		if hasattr(self, "testLocalServerBtn"):
			self.testLocalServerBtn.Enable(engineId == ENGINE_LOCAL)
		self.lingvaUrl.Enable(engineId == ENGINE_LINGVA)
		self.libreTranslateUrl.Enable(engineId == ENGINE_LIBRETRANSLATE)
		self.libreTranslateApiKey.Enable(engineId == ENGINE_LIBRETRANSLATE)
		
		# DeepL
		if hasattr(self, "deeplApiKey"):
			self.deeplApiKey.Enable(engineId == ENGINE_DEEPL)
			
		# OpenAI
		if hasattr(self, "openaiApiKey"):
			self.openaiApiKey.Enable(engineId == ENGINE_OPENAI)
			self.openaiFetchBtn.Enable(engineId == ENGINE_OPENAI)
			self.openaiModelChoice.Enable(engineId == ENGINE_OPENAI)
			
		# Gemini
		if hasattr(self, "geminiApiKey"):
			self.geminiApiKey.Enable(engineId == ENGINE_GEMINI)
			self.geminiFetchBtn.Enable(engineId == ENGINE_GEMINI)
			self.geminiModelChoice.Enable(engineId == ENGINE_GEMINI)
			
		# Bing
		if hasattr(self, "bingApiKey"):
			self.bingApiKey.Enable(engineId == ENGINE_BING)
			self.bingRegion.Enable(engineId == ENGINE_BING)
			
		# OpenRouter
		if hasattr(self, "openrouterApiKey"):
			self.openrouterApiKey.Enable(engineId == ENGINE_OPENROUTER)
			self.openrouterFetchBtn.Enable(engineId == ENGINE_OPENROUTER)
			self.openrouterModelChoice.Enable(engineId == ENGINE_OPENROUTER)
			
		self.targetLangChoice.Enable(True)

	def onOpenAIFetch(self, evt):
		api_key = self.openaiApiKey.GetValue().strip()
		if not api_key:
			gui.messageBox(
				_("Please enter an OpenAI API key first."),
				_("Error"),
				style=wx.OK | wx.ICON_ERROR
			)
			return
		self.openaiFetchBtn.Disable()
		self.openaiFetchBtn.SetLabel(_("Fetching..."))
		
		def run():
			try:
				models = openai_api.fetch_models(api_key)
				wx.CallAfter(self.onOpenAIFetchSuccess, models)
			except Exception as e:
				wx.CallAfter(self.onOpenAIFetchFail, str(e))
				
		threading.Thread(target=run, daemon=True).start()

	def onOpenAIFetchSuccess(self, models):
		self.openaiFetchBtn.Enable()
		self.openaiFetchBtn.SetLabel(_("Fetch OpenAI Models"))
		if not models:
			gui.messageBox(
				_("No compatible OpenAI models found."),
				_("Info"),
				style=wx.OK | wx.ICON_INFORMATION
			)
			return
		self.openaiModelChoice.Clear()
		self.openaiModelChoice.AppendItems(models)
		self.openaiModelChoice.SetSelection(0)
		self._openai_fetched_list = models
		gui.messageBox(
			_("Successfully fetched {count} OpenAI models!").format(count=len(models)),
			_("Success"),
			style=wx.OK | wx.ICON_INFORMATION
		)

	def onOpenAIFetchFail(self, err_msg):
		self.openaiFetchBtn.Enable()
		self.openaiFetchBtn.SetLabel(_("Fetch OpenAI Models"))
		gui.messageBox(
			_("Failed to fetch OpenAI models: {error}").format(error=err_msg),
			_("Error"),
			style=wx.OK | wx.ICON_ERROR
		)

	def onGeminiFetch(self, evt):
		api_key = self.geminiApiKey.GetValue().strip()
		if not api_key:
			gui.messageBox(
				_("Please enter a Gemini API key first."),
				_("Error"),
				style=wx.OK | wx.ICON_ERROR
			)
			return
		self.geminiFetchBtn.Disable()
		self.geminiFetchBtn.SetLabel(_("Fetching..."))
		
		def run():
			try:
				models = gemini_api.fetch_models(api_key)
				wx.CallAfter(self.onGeminiFetchSuccess, models)
			except Exception as e:
				wx.CallAfter(self.onGeminiFetchFail, str(e))
				
		threading.Thread(target=run, daemon=True).start()

	def onGeminiFetchSuccess(self, models):
		self.geminiFetchBtn.Enable()
		self.geminiFetchBtn.SetLabel(_("Fetch Gemini Models"))
		if not models:
			gui.messageBox(
				_("No compatible Gemini models found."),
				_("Info"),
				style=wx.OK | wx.ICON_INFORMATION
			)
			return
		self.geminiModelChoice.Clear()
		self.geminiModelChoice.AppendItems(models)
		self.geminiModelChoice.SetSelection(0)
		self._gemini_fetched_list = models
		gui.messageBox(
			_("Successfully fetched {count} Gemini models!").format(count=len(models)),
			_("Success"),
			style=wx.OK | wx.ICON_INFORMATION
		)

	def onGeminiFetchFail(self, err_msg):
		self.geminiFetchBtn.Enable()
		self.geminiFetchBtn.SetLabel(_("Fetch Gemini Models"))
		gui.messageBox(
			_("Failed to fetch Gemini models: {error}").format(error=err_msg),
			_("Error"),
			style=wx.OK | wx.ICON_ERROR
		)

	def onOpenRouterFetch(self, evt):
		api_key = self.openrouterApiKey.GetValue().strip()
		if not api_key:
			gui.messageBox(
				_("Please enter an OpenRouter API key first."),
				_("Error"),
				style=wx.OK | wx.ICON_ERROR
			)
			return
		self.openrouterFetchBtn.Disable()
		self.openrouterFetchBtn.SetLabel(_("Fetching..."))
		
		def run():
			try:
				models = openrouter_api.fetch_models(api_key)
				wx.CallAfter(self.onOpenRouterFetchSuccess, models)
			except Exception as e:
				wx.CallAfter(self.onOpenRouterFetchFail, str(e))
				
		threading.Thread(target=run, daemon=True).start()

	def onOpenRouterFetchSuccess(self, models):
		self.openrouterFetchBtn.Enable()
		self.openrouterFetchBtn.SetLabel(_("Fetch OpenRouter Models"))
		if not models:
			gui.messageBox(
				_("No compatible OpenRouter models found."),
				_("Info"),
				style=wx.OK | wx.ICON_INFORMATION
			)
			return
		self.openrouterModelChoice.Clear()
		self.openrouterModelChoice.AppendItems(models)
		self.openrouterModelChoice.SetSelection(0)
		self._openrouter_fetched_list = models
		gui.messageBox(
			_("Successfully fetched {count} OpenRouter models!").format(count=len(models)),
			_("Success"),
			style=wx.OK | wx.ICON_INFORMATION
		)

	def onOpenRouterFetchFail(self, err_msg):
		self.openrouterFetchBtn.Enable()
		self.openrouterFetchBtn.SetLabel(_("Fetch OpenRouter Models"))
		gui.messageBox(
			_("Failed to fetch OpenRouter models: {error}").format(error=err_msg),
			_("Error"),
			style=wx.OK | wx.ICON_ERROR
		)

	def isValid(self):
		if hasattr(self, "localServerUrl"):
			raw_url = self.localServerUrl.GetValue()
			try:
				local_server.normalize_endpoint_url(raw_url)
			except ValueError as exc:
				gui.messageBox(
					_("Invalid Local Server URL: {error}").format(error=exc),
					_("Error"),
					style=wx.OK | wx.ICON_ERROR
				)
				return False
		return True

	def onSave(self):
		engineId = self._ENGINE_CHOICES[self.engineChoice.GetSelection()][0]
		config.conf["translate"]["engine"] = engineId
		if hasattr(self, "localServerUrl"):
			raw_url = self.localServerUrl.GetValue()
			try:
				config.conf["translate"]["localServerUrl"] = local_server.normalize_endpoint_url(raw_url)
			except ValueError as exc:
				logHandler.log.warning("Refusing to persist invalid Local Server URL: %s" % exc)
		config.conf["translate"]["lingvaUrl"] = self.lingvaUrl.GetValue()
		config.conf["translate"]["libretranslateUrl"] = self.libreTranslateUrl.GetValue()
		config.conf["translate"]["libretranslateApiKey"] = self.libreTranslateApiKey.GetValue()
		
		if hasattr(self, "deeplApiKey"):
			config.conf["translate"]["deeplApiKey"] = self.deeplApiKey.GetValue()
		if hasattr(self, "openaiApiKey"):
			config.conf["translate"]["openaiApiKey"] = self.openaiApiKey.GetValue()
			sel_op = self.openaiModelChoice.GetSelection()
			if sel_op != wx.NOT_FOUND:
				config.conf["translate"]["openaiModel"] = self.openaiModelChoice.GetString(sel_op)
			if hasattr(self, "_openai_fetched_list"):
				config.conf["translate"]["openaiModelsList"] = ",".join(self._openai_fetched_list)
				
		if hasattr(self, "geminiApiKey"):
			config.conf["translate"]["geminiApiKey"] = self.geminiApiKey.GetValue()
			sel_gem = self.geminiModelChoice.GetSelection()
			if sel_gem != wx.NOT_FOUND:
				config.conf["translate"]["geminiModel"] = self.geminiModelChoice.GetString(sel_gem)
			if hasattr(self, "_gemini_fetched_list"):
				config.conf["translate"]["geminiModelsList"] = ",".join(self._gemini_fetched_list)
				
		if hasattr(self, "bingApiKey"):
			config.conf["translate"]["bingApiKey"] = self.bingApiKey.GetValue()
		if hasattr(self, "bingRegion"):
			config.conf["translate"]["bingRegion"] = self.bingRegion.GetValue()
		if hasattr(self, "openrouterApiKey"):
			config.conf["translate"]["openrouterApiKey"] = self.openrouterApiKey.GetValue()
			sel_or = self.openrouterModelChoice.GetSelection()
			if sel_or != wx.NOT_FOUND:
				config.conf["translate"]["openrouterModel"] = self.openrouterModelChoice.GetString(sel_or)
			if hasattr(self, "_openrouter_fetched_list"):
				config.conf["translate"]["openrouterModelsList"] = ",".join(self._openrouter_fetched_list)

		sel = self.targetLangChoice.GetSelection()
		config.conf["translate"]["localTargetLang"] = self._lang_codes[sel] if sel > 0 else ""

		if hasattr(self, "timeoutCtrl"):
			config.conf["translate"]["timeout"] = self.timeoutCtrl.GetValue()


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
        scriptCategory = _("Translate")
        language = None

        def __init__(self):
                super(globalPluginHandler.GlobalPlugin, self).__init__()
                global _gpObject
                
                if globalVars.appArgs.secure: return
                _gpObject = self
                try:
                        self.language = config.conf["general"]["language"]
                except:
                        self.language = None
                        pass
                if self.language is not None and self.language != 'Windows':
                        self.language = self.language.split("_")[0]
                else:
                        try:
                                self.language = languageHandler.getWindowsLanguage()[:2]
                        except:
                                self.language = 'en'
                import addonHandler
                version = None
                for addon in addonHandler.getAvailableAddons():
                        if addon.name == "translate":
                                version = addon.version
                if version is None:
                        version = 'unknown'
                logHandler.log.info("Translate (%s) initialized, translating to %s" %(version, self.language))
                global _nvdaSpeak, _nvdaCancelSpeech
                try:
                        import speech.speech as speech_module
                except ImportError:
                        import speech as speech_module

                _nvdaSpeak = speech_module.speak
                speech_module.speak = speak
                speech.speak = speak
                _nvdaCancelSpeech = getattr(speech_module, "cancelSpeech", None) or getattr(speech, "cancelSpeech", None)
                if _nvdaCancelSpeech is not None:
                        speech_module.cancelSpeech = cancelSpeech
                        speech.cancelSpeech = cancelSpeech

                # Patch sayAll to support translation during continuous reading
                try:
                        import speech.sayAll as speech_sayAll
                        if speech_sayAll.SayAllHandler is not None:
                                speech_sayAll.SayAllHandler.speechWithoutPausesInstance.speak = speak
                except Exception as e:
                        logHandler.log.error("Translate: Failed to patch sayAll speak: %s" % e)

                self.loadLocalCache()
                self._autoSaveRunning = True
                self._autoSaveThread = threading.Thread(target=self._autoSaveLoop, daemon=True)
                self._autoSaveThread.start()
                gui.settingsDialogs.NVDASettingsDialog.categoryClasses.append(TranslateSettingsPanel)

        def _autoSaveLoop(self):
                global _cacheModified
                import time
                while getattr(self, "_autoSaveRunning", False):
                        time.sleep(15)
                        if _cacheModified:
                                try:
                                        self.saveLocalCache()
                                        _cacheModified = False
                                except Exception as e:
                                        logHandler.log.error("Failed to auto-save translation cache: %s" % e)

        def terminate(self):
                global _nvdaSpeak, _nvdaCancelSpeech
                try:
                        import speech.speech as speech_module
                except ImportError:
                        import speech as speech_module

                if _nvdaSpeak is not None:
                        speech_module.speak = _nvdaSpeak
                        speech.speak = _nvdaSpeak
                        try:
                                import speech.sayAll as speech_sayAll
                                if speech_sayAll.SayAllHandler is not None:
                                        speech_sayAll.SayAllHandler.speechWithoutPausesInstance.speak = _nvdaSpeak
                        except Exception as e:
                                logHandler.log.debug("Failed to restore sayAll speak hook: %s" % e)
                if _nvdaCancelSpeech is not None:
                        speech_module.cancelSpeech = _nvdaCancelSpeech
                        speech.cancelSpeech = _nvdaCancelSpeech
                        _nvdaCancelSpeech = None
                self._autoSaveRunning = False
                local_server.close_connections()
                self.saveLocalCache()
                gui.settingsDialogs.NVDASettingsDialog.categoryClasses.remove(TranslateSettingsPanel)
        def loadLocalCache(self):
                global _translationCache

                path = os.path.join(globalVars.appArgs.configPath, "translation-cache")
                if os.path.exists(path) is False:
                        try:
                                os.mkdir(path)
                        except Exception as e:
                                logHandler.log.error("Failed to create storage path: {path} ({error})".format(path=path, error=e))
                                return
                                                                                                
                for entry in os.listdir(path):
                        m = re.match("(.*).json$", entry)
                        if m is not None:
                                appName = m.group(1)
                                try:
                                        cacheFile = codecs.open(os.path.join(path, entry), "r", "utf-8")
                                except Exception as e:
                                        logHandler.log.debug("Failed to open cache file %s: %s" % (entry, e))
                                        continue
                                try:
                                        values = json.load(cacheFile)
                                        cacheFile.close()
                                except Exception as e:
                                        logHandler.log.error("Cannot read or decode data from {path}: {e}".format(path=path, e=e))
                                        cacheFile.close()
                                        continue
                                _translationCache[appName] = values
                                cacheFile.close()
        def saveLocalCache(self):
                global _translationCache, _cacheLock

                with _cacheLock:
                        cache_copy = {appName: dict(table) for appName, table in _translationCache.items()}

                path = os.path.join(globalVars.appArgs.configPath, "translation-cache")
                for appName, table in cache_copy.items():
                        file = os.path.join(path, "%s.json" % appName)
                        try:
                                # Filter out any identity translations (temporary failures) to prevent them from persisting
                                cleaned_table = {k: v for k, v in table.items() if k.strip() != v.strip()}
                                if not cleaned_table:
                                        # If table is empty after cleaning, remove the file if it exists
                                        if os.path.exists(file):
                                                try:
                                                        os.unlink(file)
                                                except Exception as e:
                                                        logHandler.log.debug("Failed to remove empty cache file %s: %s" % (file, e))
                                        continue

                                cacheFile = codecs.open(file, "w", "utf-8")
                                json.dump(cleaned_table, cacheFile)
                                cacheFile.close()
                        except Exception as e:
                                logHandler.log.error("Failed to save translation cache for {app} to {file}: {error}".format(app=appName, file=file, error=e))
                                continue

        def script_toggleTranslate(self, gesture):
                global _enableTranslation, _localTranslateWarningShown
                
                _enableTranslation = not _enableTranslation
                _localTranslateWarningShown = False
                if _enableTranslation:
                        ui.message(_("Translation enabled."))
                else:
                        ui.message(_("Translation disabled."))

        script_toggleTranslate.__doc__ = _("Enables translation to the desired language.")

        def script_copyLastTranslation(self, gesture):
                global _lastTranslatedText

                if _lastTranslatedText is not None and len(_lastTranslatedText) > 0:
                        api.copyToClip(_lastTranslatedText)
                        ui.message(_("translation {text} ¨copied to clipboard").format(text=_lastTranslatedText))
                else:
                        ui.message(_("No translation to copy"))
        script_copyLastTranslation.__doc__ = _("Copy the latest translated text to the clipboard.")
                                                                 
        def script_flushAllCache(self, gesture):
                if scriptHandler.getLastScriptRepeatCount() == 0:
                        ui.message(_("Press twice to delete all cached translations for all applications."))
                        return
                global _translationCache
                _translationCache = {}
                path = os.path.join(globalVars.appArgs.configPath, "translation-cache")
                error = False
                for entry in os.listdir(path):
                        try:
                                os.unlink(os.path.join(path, entry))
                        except Exception as e:
                                logHandler.log.error("Failed to remove {entry}".format(entry=entry))
                                error = True
                if not error:
                        ui.message(_("All translations have been deleted."))
                else:
                        ui.message(_("Some caches failed to be removed."))
        script_flushAllCache.__doc__ = _("Remove all cached translations for all applications.")

        def script_flushCurrentAppCache(self, gesture):
                try:
                        appName = globalVars.focusObject.appModule.appName
                except:
                        ui.message(_("No focused application"))
                        return
                if scriptHandler.getLastScriptRepeatCount() == 0:
                        ui.message(_("Press twice to delete all translations for {app}").format(app=appName))
                        return
                
                global _translationCache
                        
                _translationCache[appName] = {}
                fullPath = os.path.join(globalVars.appArgs.configPath, "translation-cache", "{app}.json".format(app=appName))
                if os.path.exists(fullPath):
                        try:
                                os.unlink(fullPath)
                        except Exception as e:
                                logHandler.log.error("Failed to remove cache for {appName}: {e}".format(appName=appName, e=e))
                                ui.message(_("Error while deleting application's translation cache."))
                                return
                        ui.message(_("Translation cache for {app} has been deleted.").format(app=appName))
                else:
                        ui.message(_("No saved translations for {app}").format(app=appName))
                        
        script_flushCurrentAppCache.__doc__ = _("Remove translation cache for the currently focused application")
                                                                                                                                
                                                                                                                                 

        __gestures = {
                "kb:nvda+shift+control+t": "toggleTranslate",
                "kb:nvda+shift+c": "copyLastTranslation",
                "kb:nvda+shift+control+f": "flushAllCache",
                "kb:nvda+shift+f": "flushCurrentAppCache",
        }
