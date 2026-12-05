# NVDA Translate

Hey there! This is a simple, super-fast translation addon for NVDA. It's designed to translate any spoken text, game dialogues, or chat messages in real-time, instantly. Whether you are gaming, chatting, or browsing, this addon has got your back.

---

## What makes it great?

- **Real-Time Translation**: Translates text instantly as soon as NVDA speaks it.
- **Choose Your Target Language**: You can set the translation language to be completely different from your NVDA interface language! For example, if your NVDA is set to Arabic, you can still translate spoken text into English or any of the 80+ supported languages.
- **Super Fast & Lightweight**: No lag, no system bloat. It's built to run in the background without you even noticing.
- **Smart Caching**: It remembers previous translations. If a phrase is spoken again, it loads instantly from memory without waiting for the internet.
- **Multiple Translation Engines**: Easily switch between Google Translate, **Local Translate Server** (strictly offline), Lingva, LibreTranslate, DeepL, Bing, OpenAI, Gemini, or OpenRouter right from the settings.

---

## How to Install

1. Download the `translate.nvda-addon` file.
2. Double-click or press Enter on the file.
3. Click **Yes** when NVDA asks if you want to install it.
4. Restart NVDA, and you are good to go!

---

## Hotkeys (Gestures)

Here are the default shortcuts to control the addon (you can customize them in NVDA Preferences -> Command Gestures):
- **NVDA+Shift+Control+T**: Turn translation on or off.
- **NVDA+Shift+C**: Copy the last translated text to your clipboard.
- **NVDA+Shift+F** (press twice quickly): Clear the translation memory for the active app.
- **NVDA+Shift+Control+F** (press twice quickly): Clear all translation memory on your system.

---

## Settings & Customization

Go to **NVDA Menu -> Preferences -> Settings -> Translate** to configure:
1. **Translation Engine**: Choose **Local Translate Server** (strictly offline), Google Translate, Lingva, LibreTranslate, DeepL, Bing, OpenAI, Gemini, or OpenRouter.
2. **Local Server URL** *(enabled when **Local Translate Server** is selected)*: Set the HTTP/HTTPS endpoint of your local translation server.
   - **Default**: `http://127.0.0.1:11888/v1/translate`
   - **Supported URL formats**:
     - Base URL (automatically appends `/v1/translate`): `http://127.0.0.1:11888`
     - Default JSON API endpoint: `http://127.0.0.1:11888/v1/translate`
     - Single-endpoint compatibility format: `/translate_a/single`
     - V2 translation API compatibility format: `/language/translate/v2`
3. **Test Local Server**: Click this button to probe the server's `/health` endpoint (with fallback to `/status`) and verify that your local server is online before translating.
4. **Target Language**: Choose your destination language (can be different from NVDA's active language!).

### Strictly Offline Mode (Local Translate Server)

When **Local Translate Server** is selected, all translation requests are sent exclusively to the configured **Local Server URL**. The addon runs in strictly offline mode and **never falls back to external or cloud translation services** if the local server is offline or unreachable (untranslated text is spoken as-is without contacting third-party servers).

---

## Credits & Thanks

This addon is built upon the wonderful original work by **Yannick Plassiard**. A huge shoutout and thanks to him for making on-the-fly translation accessible to the blind community!
