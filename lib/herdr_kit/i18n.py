# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Message catalogs: the texts herdr-kit sends to agents, per language.

Catalogs are TOML files in `locales/<language>.toml`. English (`en.toml`) is the base language: it has every
message and is the fallback. Another catalog may lack an id; that message is then English and `hk doctor`
warns. A message id is "<table>.<key>" ("compact.prepare" is [compact] prepare).

The language is `[ui] language` in the user's config (default "en"); config.py validates it against
available(). Explicit template keys in the config ([compact] prepare_template, [restart] *_template, ...)
always win over the catalog. Only the agent prompts come from catalogs today; CLI output is English.
How to add a language: docs/i18n.md.
"""
import functools
import re
import string
import tomllib
from pathlib import Path

DEFAULT = "en"
LOCALES = Path(__file__).resolve().parent / "locales"
LANG_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")


def available():
    """Language codes with a catalog, sorted ("en", "pl", ...)."""
    return sorted(p.stem for p in LOCALES.glob("*.toml") if LANG_RE.match(p.stem))


@functools.lru_cache(maxsize=None)
def catalog(lang):
    """{message id: text} of one catalog (only that file, no fallback)."""
    data = tomllib.loads((LOCALES / f"{lang}.toml").read_text(encoding="utf-8"))
    return {f"{table}.{key}": text for table, keys in data.items() if isinstance(keys, dict)
            for key, text in keys.items() if isinstance(text, str)}


def message(msg_id, lang=DEFAULT):
    """The text of `msg_id` in `lang`, or the English text when that catalog does not have it."""
    if lang != DEFAULT:
        text = catalog(lang).get(msg_id)
        if text is not None:
            return text
    return catalog(DEFAULT)[msg_id]


def missing(lang):
    """Ids the base catalog has and `lang` lacks (shown in English instead)."""
    return sorted(set(catalog(DEFAULT)) - set(catalog(lang)))


def placeholders(text):
    """The {names} a template uses."""
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def every(msg_id):
    """The texts of `msg_id` in every catalog (to recognise a built-in default in any language)."""
    return {message(msg_id, lang) for lang in available()}
