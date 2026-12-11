"""Fallback modules for optional third-party dependencies used by Heroku.

The compatibility layer must work in an installation that only has TeleSender's
own requirements (Telethon, aiohttp, ...).  Heroku's source tree imports a
handful of optional packages at module import time, so we register small,
self-contained stand-ins in :data:`sys.modules` *only* when the real package is
not installed.  Nothing here shadows an installed dependency.
"""

from __future__ import annotations

import io
import json
import re
import sys
import types
import unicodedata
import urllib.error
import urllib.request
from typing import Any


# ---------------------------------------------------------------------------
# grapheme
# ---------------------------------------------------------------------------
def _graphemes(value: str):
    """Yield a reasonable approximation of extended grapheme clusters."""
    cluster = ""
    for char in value:
        if cluster and (
            unicodedata.combining(char)
            or unicodedata.category(char) in {"Mn", "Me", "Mc"}
            or char == "\u200d"
            or cluster.endswith("\u200d")
            or char in {"\ufe0f", "\ufe0e"}
        ):
            cluster += char
            continue
        if cluster:
            yield cluster
        cluster = char
    if cluster:
        yield cluster


def _grapheme_length(value: str) -> int:
    return sum(1 for _ in _graphemes(value))


def _safe_split_index(value: str, index: int) -> int:
    if index <= 0:
        return 0
    position = 0
    for cluster in _graphemes(value):
        if position + len(cluster) > index:
            return position
        position += len(cluster)
    return position


def _make_grapheme() -> types.ModuleType:
    module = types.ModuleType("grapheme")
    module.graphemes = _graphemes
    module.length = _grapheme_length
    module.safe_split_index = _safe_split_index
    return module


# ---------------------------------------------------------------------------
# emoji
# ---------------------------------------------------------------------------
_EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),
    (0x2600, 0x27BF),
    (0x2B00, 0x2BFF),
    (0x1F1E6, 0x1F1FF),
    (0x2190, 0x21FF),
    (0x2900, 0x297F),
    (0x3030, 0x3030),
    (0x303D, 0x303D),
    (0x3297, 0x3299),
)


def _is_emoji_char(char: str) -> bool:
    code = ord(char)
    return any(start <= code <= end for start, end in _EMOJI_RANGES)


def _build_emoji_data() -> dict[str, dict]:
    data: dict[str, dict] = {}
    for start, end in _EMOJI_RANGES:
        for code in range(start, end + 1):
            try:
                char = chr(code)
            except ValueError:  # pragma: no cover - defensive
                continue
            data[char] = {}
    return data


def _make_emoji() -> types.ModuleType:
    module = types.ModuleType("emoji")
    module.EMOJI_DATA = _build_emoji_data()

    def emojize(value: str, *args, **kwargs) -> str:
        return value

    def demojize(value: str, *args, **kwargs) -> str:
        return value

    module.emojize = emojize
    module.demojize = demojize
    module.is_emoji = _is_emoji_char
    return module


# ---------------------------------------------------------------------------
# requests
# ---------------------------------------------------------------------------
class _TooManyRedirects(Exception):
    pass


class _Response:
    def __init__(self, status: int, headers, content: bytes, url: str):
        self.status_code = status
        self.headers = headers
        self.content = content
        self.url = url

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 400

    def json(self, *args, **kwargs):
        return json.loads(self.text)

    def raise_for_status(self):
        if not self.ok:
            raise urllib.error.HTTPError(
                self.url, self.status_code, "HTTP error", self.headers, io.BytesIO(self.content)
            )

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()


def _request(method: str, url: str, *, timeout: float = 30, **kwargs) -> _Response:
    data = kwargs.get("data")
    if isinstance(data, str):
        data = data.encode("utf-8")
    headers = kwargs.get("headers") or {}
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.HTTPRedirectHandler)
    try:
        with opener.open(request, timeout=timeout) as response:
            return _Response(response.status, response.headers, response.read(), response.url)
    except urllib.error.HTTPError as exc:
        return _Response(exc.code, exc.headers, exc.read(), url)
    except urllib.error.URLError as exc:
        if "redirect" in str(exc).lower():
            raise _TooManyRedirects(str(exc)) from exc
        raise


class _Session:
    def __init__(self, *args, **kwargs):
        self.headers: dict[str, str] = {}

    def request(self, method: str, url: str, **kwargs) -> _Response:
        headers = {**self.headers, **(kwargs.pop("headers", None) or {})}
        return _request(method.upper(), url, headers=headers, **kwargs)

    def get(self, url: str, **kwargs) -> _Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> _Response:
        return self.request("POST", url, **kwargs)

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()


def _make_requests() -> types.ModuleType:
    module = types.ModuleType("requests")
    module.Response = _Response
    module.Session = _Session
    module.TooManyRedirects = _TooManyRedirects
    module.get = lambda url, **kwargs: _request("GET", url, **kwargs)
    module.post = lambda url, **kwargs: _request("POST", url, **kwargs)
    module.exceptions = types.SimpleNamespace(
        TooManyRedirects=_TooManyRedirects,
        HTTPError=urllib.error.HTTPError,
        RequestException=Exception,
    )
    return module


# ---------------------------------------------------------------------------
# redis (only used when REDIS_URL is configured; never in normal test runs)
# ---------------------------------------------------------------------------
class _RedisError(ConnectionError):
    pass


class _RedisPipeline:
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def set(self, *args, **kwargs):
        return self

    def execute(self):
        raise _RedisError("redis is not installed in this environment")


class _Redis:
    @classmethod
    def from_url(cls, *args, **kwargs):
        return cls()

    def pipeline(self):
        return _RedisPipeline()

    def get(self, *args, **kwargs):
        raise _RedisError("redis is not installed in this environment")

    def set(self, *args, **kwargs):
        raise _RedisError("redis is not installed in this environment")


def _make_redis() -> types.ModuleType:
    module = types.ModuleType("redis")
    module.Redis = _Redis
    module.ConnectionError = _RedisError
    return module


# ---------------------------------------------------------------------------
# git (version reporting is best-effort, never required)
# ---------------------------------------------------------------------------
class _InvalidGitRepositoryError(Exception):
    pass


class _NoSuchPathError(Exception):
    pass


class _Repo:
    def __init__(self, *args, **kwargs):
        raise _InvalidGitRepositoryError(
            "GitPython is not installed; git metadata is unavailable"
        )


def _make_git() -> types.ModuleType:
    module = types.ModuleType("git")
    module.Repo = _Repo
    module.InvalidGitRepositoryError = _InvalidGitRepositoryError
    module.NoSuchPathError = _NoSuchPathError
    return module


# ---------------------------------------------------------------------------
# ruamel.yaml (tiny safe subset: enough for Heroku's translation packs)
# ---------------------------------------------------------------------------
class _YAML:
    def __init__(self, typ: str | None = None, *args, **kwargs):
        self.typ = typ

    def load(self, stream: Any):
        if hasattr(stream, "read"):
            stream = stream.read()
        if isinstance(stream, bytes):
            stream = stream.decode("utf-8")
        if not isinstance(stream, str):
            return stream
        text = stream.strip()
        if not text:
            return None
        if text[0] in "{[":
            return json.loads(text)
        return _parse_simple_yaml(stream)

    def dump(self, data: Any, stream: Any = None):
        text = json.dumps(data, ensure_ascii=False, indent=2)
        if stream is None:
            return text
        stream.write(text)
        return None


def _strip_comment(line: str) -> str:
    quote = None
    for index, char in enumerate(line):
        if char in "\"'":
            quote = None if quote == char else (quote or char)
        elif char == "#" and quote is None:
            return line[:index]
    return line


_YAML_ESCAPES = {
    "0": "\0",
    "a": "\a",
    "b": "\b",
    "t": "\t",
    "n": "\n",
    "v": "\v",
    "f": "\f",
    "r": "\r",
    "e": "\x1b",
    " ": " ",
    '"': '"',
    "/": "/",
    "\\": "\\",
}


def _unescape_yaml_double_quoted(value: str) -> str:
    """Decode the escape sequences allowed inside a YAML double-quoted scalar."""
    out: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char != "\\" or index + 1 >= len(value):
            out.append(char)
            index += 1
            continue

        escape = value[index + 1]
        if escape in _YAML_ESCAPES:
            out.append(_YAML_ESCAPES[escape])
            index += 2
            continue

        # YAML supports \xXX, \uXXXX and \UXXXXXXXX (and a few named escapes
        # that are irrelevant for translation packs).
        width = {"x": 2, "u": 4, "U": 8}.get(escape)
        if width is not None and index + 2 + width <= len(value):
            code = value[index + 2 : index + 2 + width]
            try:
                out.append(chr(int(code, 16)))
                index += 2 + width
                continue
            except ValueError:
                pass

        # Escaped physical newline: fold it away together with leading spaces.
        if escape in "\r\n":
            index += 2
            while index < len(value) and value[index] in " \t":
                index += 1
            continue

        # Unknown escape: keep it untouched instead of failing the whole pack.
        out.append("\\")
        out.append(escape)
        index += 2
    return "".join(out)


def _parse_scalar(value: str):
    value = value.strip()
    if not value:
        return None
    if value in {"null", "~"}:
        return None
    if value.lower() in {"true", "false"}:
        return value.lower() == "true"
    if value.startswith(("'", '"')) and value.endswith(value[0]) and len(value) >= 2:
        if value[0] == '"':
            return _unescape_yaml_double_quoted(value[1:-1])
        # YAML single-quoted scalars escape a quote by doubling it.
        return value[1:-1].replace("''", "'")
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    return value


def _parse_simple_yaml(text: str):
    """Parse the indentation-based mapping subset used by Heroku langpacks."""
    result: dict[str, Any] = {}
    stack: list[tuple[int, dict]] = [(-1, result)]

    for raw_line in text.splitlines():
        line = _strip_comment(raw_line).rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        content = line.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        if not stack:
            stack = [(-1, result)]
        parent = stack[-1][1]
        if content.startswith("- "):
            # Lists are not used by the translation packs we ship.
            continue
        if ":" not in content:
            continue
        key, _, value = content.partition(":")
        key = _parse_scalar(key)
        if value.strip():
            parent[str(key)] = _parse_scalar(value)
        else:
            child: dict[str, Any] = {}
            parent[str(key)] = child
            stack.append((indent, child))
    return result


def _make_yaml() -> types.ModuleType:
    module = types.ModuleType("ruamel.yaml")
    module.YAML = _YAML
    return module


# ---------------------------------------------------------------------------
# orjson (fast JSON; a thin json-based stand-in preserves the API)
# ---------------------------------------------------------------------------
def _make_orjson() -> types.ModuleType:
    module = types.ModuleType("orjson")
    module.OPT_APPEND_NEWLINE = 1 << 0
    module.OPT_INDENT_2 = 1 << 1
    module.OPT_NAIVE_UTC = 1 << 2
    module.OPT_NON_STR_KEYS = 1 << 3
    module.OPT_OMIT_MICROSECONDS = 1 << 4
    module.OPT_SORT_KEYS = 1 << 5
    module.OPT_STRICT_INTEGER = 1 << 6
    module.OPT_UTC_Z = 1 << 7
    module.JSONDecodeError = json.JSONDecodeError

    def dumps(obj, *, option: int = 0, default=None, **kwargs) -> bytes:
        text = json.dumps(
            obj,
            ensure_ascii=False,
            indent=2 if option & module.OPT_INDENT_2 else None,
            sort_keys=bool(option & module.OPT_SORT_KEYS),
            default=default,
            **kwargs,
        )
        if option & module.OPT_APPEND_NEWLINE:
            text += "\n"
        return text.encode("utf-8")

    def loads(data, **kwargs):
        if isinstance(data, (bytes, bytearray, memoryview)):
            data = bytes(data).decode("utf-8")
        return json.loads(data, **kwargs)

    module.dumps = dumps
    module.loads = loads
    return module


# ---------------------------------------------------------------------------
# meval (async expression evaluator used by Heroku's eval core module)
# ---------------------------------------------------------------------------
def _make_meval() -> types.ModuleType:
    import ast
    import inspect

    module = types.ModuleType("meval")

    async def meval(code: str, globs=None, **kwargs):
        """Evaluate ``code`` and return the value of its last expression.

        Top-level ``await`` is supported.  This is a compact stand-in for the
        third-party ``meval`` package and intentionally mirrors its calling
        convention.
        """
        env = dict(globs or {})
        env.update(kwargs)

        tree = ast.parse(str(code).strip() or "None", mode="exec")
        last_expr = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            last_expr = tree.body.pop()

        async def _run(code_obj):
            result = eval(code_obj, env)  # noqa: S307 - compatibility shim
            if inspect.isawaitable(result):
                return await result
            return result

        if tree.body:
            body_code = compile(
                tree,
                "<meval>",
                "exec",
                flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
            )
            result = eval(body_code, env)  # noqa: S307
            if inspect.isawaitable(result):
                result = await result
            if result is not None:
                return result

        if last_expr is not None:
            expr_code = compile(
                ast.Expression(last_expr.value),
                "<meval>",
                "eval",
                flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
            )
            return await _run(expr_code)

        return None

    module.meval = meval
    return module


# ---------------------------------------------------------------------------
# deep_translator (optional translation backend)
# ---------------------------------------------------------------------------
def _make_deep_translator() -> types.ModuleType:
    module = types.ModuleType("deep_translator")

    class _Translator:
        def __init__(self, source: str = "auto", target: str = "en", **kwargs):
            self.source = source
            self.target = target

        def translate(self, text: str, *args, **kwargs):
            raise RuntimeError(
                "deep-translator is not installed; install it to use translation"
            )

    class GoogleTranslator(_Translator):
        pass

    module.GoogleTranslator = GoogleTranslator
    module.BaseTranslator = _Translator
    return module


# ---------------------------------------------------------------------------
# Installation
# ---------------------------------------------------------------------------
_SHIM_FACTORIES = {
    "grapheme": _make_grapheme,
    "emoji": _make_emoji,
    "requests": _make_requests,
    "redis": _make_redis,
    "git": _make_git,
    "ruamel.yaml": _make_yaml,
    "orjson": _make_orjson,
    "meval": _make_meval,
    "deep_translator": _make_deep_translator,
}

_installed: set[str] = set()


def install_optional_shims() -> list[str]:
    """Install stand-ins for missing optional dependencies.

    Returns the names of the modules that were shimmed.
    """
    import importlib.util

    installed = []
    for name, factory in _SHIM_FACTORIES.items():
        if name in sys.modules:
            continue
        try:
            available = importlib.util.find_spec(name) is not None
        except (ImportError, ModuleNotFoundError, ValueError):
            available = False
        if available:
            continue
        module = factory()
        module.__shim__ = True  # type: ignore[attr-defined]
        sys.modules[name] = module
        if name == "ruamel.yaml":
            package = types.ModuleType("ruamel")
            package.yaml = module
            package.__path__ = []  # type: ignore[attr-defined]
            sys.modules.setdefault("ruamel", package)
        _installed.add(name)
        installed.append(name)
    return installed
