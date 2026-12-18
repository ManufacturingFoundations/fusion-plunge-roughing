# 表示言語。FORCE_LANGUAGE が None または空のときは Fusion の表示言語。
# 開発時だけ 'ja' 'en' 'de' 'it' 'zh-CN' 'zh-TW' 'ru' 'ko' を入れる。
# この8つ以外は英語。キーが無いときは英語、英語も無ければキー名。

import json
import os

FORCE_LANGUAGE = None

_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'locales')
_FILES = {
    'ja': 'ja.json',
    'en': 'en.json',
    'de': 'de.json',
    'it': 'it.json',
    'zh-CN': 'zh-CN.json',
    'zh-TW': 'zh-TW.json',
    'ru': 'ru.json',
    'ko': 'ko.json',
}
_FUSION = {
    'JapaneseLanguage': 'ja',
    'EnglishLanguage': 'en',
    'GermanLanguage': 'de',
    'ItalianLanguage': 'it',
    'ChinesePRCLanguage': 'zh-CN',
    'ChineseTaiwanLanguage': 'zh-TW',
    'RussianLanguage': 'ru',
    'KoreanLanguage': 'ko',
}
_cache = {}


def language_code():
    forced = '' if FORCE_LANGUAGE is None else str(FORCE_LANGUAGE).strip()
    if forced:
        return forced if forced in _FILES else 'en'
    try:
        import adsk.core
        value = adsk.core.Application.get().preferences.generalPreferences.userLanguage
    except Exception:
        return 'en'
    name = getattr(value, 'name', '') or ''
    if name in _FUSION:
        return _FUSION[name]
    text = str(value)
    for token, code in _FUSION.items():
        if token in text:
            return code
    try:
        import adsk.core
        enums = adsk.core.UserLanguages
        for token, code in _FUSION.items():
            member = getattr(enums, token, None)
            if member is not None and value == member:
                return code
    except Exception:
        pass
    return 'en'


def _load(code):
    if code in _cache:
        return _cache[code]
    filename = _FILES.get(code)
    table = {}
    if filename:
        path = os.path.join(_DIR, filename)
        try:
            with open(path, encoding='utf-8') as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                table = {str(key): '' if value is None else str(value) for key, value in loaded.items()}
        except Exception:
            table = {}
    _cache[code] = table
    return table


def t(key, **names):
    code = language_code()
    text = _load(code).get(key) or ''
    if not text and code != 'en':
        text = _load('en').get(key) or ''
    if not text:
        text = str(key)
    if not names:
        return text
    try:
        return text.format(**names)
    except Exception:
        return text
