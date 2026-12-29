"""mitmproxy addon: AI answers in the browser pass the account's filter.

Runs after the main POM OS addon and reuses its policy, word list, scorer
and picture detector. It touches only the responses that carry an answer:
ChatGPT's line-by-line conversation stream, ChatGPT's and Claude's event
streams, and the JSON of a conversation being opened. Everything else on
those sites (scripts, the anti-bot handshake, redirects, empty replies) goes
through untouched, because an AI site whose plumbing is broken is not
filtered, it is down.

A refusal never forwards what it refused: the body callback drops the
upstream bytes and sends a notice instead. To a program that speaks one of
the API shapes, the notice is the end of the answer rather than an error,
so that an assistant reads it on its next turn and can change course.
"""

from __future__ import annotations

import json
import logging
import zlib
from collections.abc import Callable
from typing import Final, Literal, Protocol, final

from mitmproxy import http

from . import activity, content, language, siterules, vision
from .ai_api import ApiEvents, ApiLines, ApiStream
from .ai_browser import BrowserStream
from .ai_images import ImageFilter
from .ai_json import ContentFilter, dumps, parse
from .ai_lines import BLOCKED_TEXT, LineStream
from .ai_socket import SocketFilter
from .ai_sse import MAX_EVENT_BYTES, InvalidEventStream
from .ai_text import OutputBlocked, TextFilter, TextPolicy

log = logging.getLogger("kosher-filter")

Provider = Literal["chatgpt", "claude", "api"]
Kind = Literal["events", "lines", "json"]
REFUSED: Final = "refused"


def error_body(why: str = "") -> bytes:
    """The refusal a tool shows: that it was the filter, and what for."""
    message = f"{BLOCKED_TEXT} The filter found {why}." if why else BLOCKED_TEXT
    return json.dumps({"type": "error", "error": {
        "type": "kosher_content_blocked", "message": message}}).encode()


ERROR: Final = error_body()

# The same table the main addon uses for pages: which content level refuses
# an answer, by the account's picture level.
CONTENT_TOLERANCE: Final = {
    "none": content.NSFW, "nsfw": content.NSFW, "suggestive": content.SUGGESTIVE,
    "immodest": content.IMMODEST, "people": content.IMMODEST, "all": content.IMMODEST,
}
# Requests for these need no inspection, so they may stay compressed.
ASSET_SUFFIXES: Final = (".js", ".mjs", ".css", ".map", ".png", ".jpg", ".jpeg", ".gif",
                         ".webp", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".otf",
                         ".mp3", ".mp4", ".webm", ".wasm", ".json")
DROPPED_HEADERS: Final = ("content-length", "content-encoding", "etag", "content-md5", "digest")


class AccountPolicy(Protocol):
    def media_level_for(self, uid: int | None) -> str: ...
    def filter_ai_for(self, uid: int | None) -> bool: ...
    def filter_ai_tools_for(self, uid: int | None) -> bool: ...
    def language_filter_for(self, uid: int | None) -> str: ...
    def blocked_categories_for(self, uid: int | None) -> list: ...


class FilterOwner(Protocol):
    policy: AccountPolicy
    wordlist: language.Wordlist
    scorer: content.Scorer
    vision: vision.ImageFilter


# The hosts whose answers are read, by the shape of what they send. "api"
# is every API host a tool such as Claude Code or Codex talks to; which API
# shape a host speaks is recognised event by event (ai_api).
SITES: Final = {
    "chatgpt": ("chatgpt.com", "chat.openai.com"),
    "claude": ("claude.ai",),
    "api": ("api.anthropic.com", "api.openai.com", "generativelanguage.googleapis.com",
            "api.x.ai", "api.mistral.ai", "api.deepseek.com", "api.groq.com", "openrouter.ai",
            "api.together.xyz", "api.perplexity.ai", "api.fireworks.ai", "api.cerebras.ai"),
}


def provider(host: str) -> Provider | None:
    host = host.lower().rstrip(".")
    for name, sites in SITES.items():
        if any(host == site or host.endswith("." + site) for site in sites):
            return name
    return None


def header(headers: http.Headers, name: str) -> str:
    return next(iter(headers.get_all(name)), "")


def mime_of(headers: http.Headers) -> str:
    return header(headers, "content-type").split(";", 1)[0].strip().lower()


def is_asset(path: str) -> bool:
    return path.split("?", 1)[0].lower().endswith(ASSET_SUFFIXES)


def body_kind(selected: Provider | None, flow: http.HTTPFlow) -> Kind | None:
    """Which of the answer-carrying shapes this response is, if any.

    On a listed site, the answer-carrying JSON is known by its path. On any
    other host, streamed text is read whatever the host (there are more AI
    sites than anyone can list, and streaming is how they answer), and JSON
    is read when the request looked like an AI call (see `looks_like_ai`).
    """
    response = flow.response
    if response is None or response.status_code == 101 or response.status_code >= 300:
        return None
    mime = mime_of(response.headers)
    if mime == "text/event-stream":
        return "events"
    if mime.endswith("+ndjson") or mime in {"application/x-ndjson", "application/jsonl"}:
        return "lines"
    if mime == "application/json":
        path = flow.request.path.split("?", 1)[0]
        if selected == "api":
            return "json"
        if selected == "chatgpt" and ("/conversation" in path or "/codex/" in path):
            return "json"
        if selected == "claude" and "/chat_conversations" in path:
            return "json"
        if selected is None and flow.metadata.get("kosher_ai"):
            return "json"
    return None


# What an AI request carries: a model, and something to answer.
AI_REQUEST_KEYS: Final = frozenset({"messages", "input", "contents", "prompt"})
MAX_SNIFFED_REQUEST: Final = 4 * 1024 * 1024


def looks_like_ai(flow: http.HTTPFlow) -> bool:
    """Is this request a call to a chat model, whatever the host?"""
    request = flow.request
    if request.method != "POST" or "json" not in mime_of(request.headers):
        return False
    body = request.raw_content
    if not body or len(body) > MAX_SNIFFED_REQUEST or b'"model"' not in body:
        return False
    try:
        document = json.loads(body)
    except ValueError:
        return False
    return isinstance(document, dict) and "model" in document \
        and any(key in document for key in AI_REQUEST_KEYS)


def api_shaped(selected: Provider, flow: http.HTTPFlow) -> bool:
    """Does this event stream speak an API (ai_api) rather than ChatGPT's page protocol?"""
    return selected != "chatgpt" or coding_tool(selected, flow)


def coding_tool(selected: Provider | None, flow: http.HTTPFlow) -> bool:
    """Is this a program calling a company's API, rather than a chat page?"""
    return selected == "api" or (
        selected == "chatgpt" and "/codex/" in flow.request.path.split("?", 1)[0])


class Decoder:
    """Streaming decompression, for a server that ignored Accept-Encoding."""

    def __init__(self, encoding: str) -> None:
        self.encoding = encoding.strip().lower()
        self._feed: Callable[[bytes], bytes]
        self._flush: Callable[[], bytes]
        if self.encoding in {"", "identity"}:
            self._feed, self._flush = (lambda data: data), (lambda: b"")
        elif self.encoding in {"gzip", "x-gzip", "deflate"}:
            inflater = zlib.decompressobj(zlib.MAX_WBITS | 32)
            self._feed, self._flush = inflater.decompress, inflater.flush
        elif self.encoding == "br":
            try:
                import brotli
            except ImportError as error:
                raise OutputBlocked("brotli is not available") from error
            decompressor = brotli.Decompressor()
            self._feed, self._flush = decompressor.process, (lambda: b"")
        elif self.encoding == "zstd":
            try:
                import zstandard
            except ImportError as error:
                raise OutputBlocked("zstandard is not available") from error
            decompressor = zstandard.ZstdDecompressor().decompressobj()
            self._feed, self._flush = decompressor.decompress, decompressor.flush
        else:
            raise OutputBlocked(f"Unsupported content encoding {self.encoding!r}")

    def feed(self, chunk: bytes) -> bytes:
        try:
            return self._feed(chunk) if chunk else self._flush()
        except Exception as error:  # noqa: BLE001 - every codec has its own error type
            raise OutputBlocked("AI response could not be decompressed") from error


@final
class ResponseBody:
    """The body callback: checked bytes out, and nothing after a refusal."""

    def __init__(self, filters: ContentFilter, kind: Kind, decoder: Decoder,
                 stream: BrowserStream | LineStream | ApiStream | ApiLines | None,
                 note: Callable[[OutputBlocked], None], lenient: bool = False) -> None:
        self.filters = filters
        self.kind = kind
        self.decoder = decoder
        self.stream = stream
        self.note = note
        self.lenient = lenient
        self.buffer = bytearray()
        self.refused = False
        self.why = ""

    def __call__(self, chunk: bytes) -> list[bytes]:
        # A list, never b"": mitmproxy writes whatever bytes come back, and
        # on HTTP/1.1 an empty chunk is the end of the body. Chrome speaks
        # HTTP/2 and never noticed; Claude Code's HTTP/1.1 client did.
        output = self.output(chunk)
        return [output] if output else []

    def output(self, chunk: bytes) -> bytes:
        if self.refused:
            return b""
        try:
            data = self.decoder.feed(chunk)
            if self.stream is not None:
                output = self.stream.feed(data)
                if not chunk:
                    output += self.stream.finish()
                return output
            self.buffer.extend(data)
            if len(self.buffer) > MAX_EVENT_BYTES:
                raise OutputBlocked("AI JSON exceeds the inspection limit")
            if chunk:
                return b""
            parsed = parse(bytes(self.buffer))
            self.buffer.clear()
            if self.lenient:
                # A JSON answer from a host nobody listed: its prose, wherever it is.
                return dumps(ApiEvents(self.filters).generic.clean(parsed)).encode()
            return dumps(self.filters.clean(parsed)).encode()
        except (OutputBlocked, InvalidEventStream, UnicodeError, RecursionError) as error:
            self.refused = True
            self.buffer.clear()
            blocked = error if isinstance(error, OutputBlocked) else OutputBlocked(str(error))
            log.info("AI answer refused: %s: %s", error, blocked.describe())
            self.why = blocked.describe()
            self.note(blocked)
            ending = self.stream.withhold(blocked) if isinstance(self.stream, ApiStream) else b""
            return blocked.released + (ending or self.refusal())

    def refusal(self) -> bytes:
        if self.kind == "events":
            return b"event: error\ndata: " + error_body(self.why) + b"\n\n"
        if self.kind == "lines":
            return dumps({"version": 1, "type": "end"}).encode() + b"\n"
        return error_body(self.why)


@final
class AIFilter:
    """Reuse account policy and detector instances owned by the main filter."""

    def __init__(self, owner: FilterOwner) -> None:
        self.owner = owner
        self.sockets: dict[str, SocketFilter | str] = {}

    # ---- policy -----------------------------------------------------------

    def _filters(self, uid: int, flow: http.HTTPFlow) -> ContentFilter:
        policy = self.owner.policy
        level = policy.media_level_for(uid)
        tolerance = CONTENT_TOLERANCE.get(level, content.NSFW)
        if siterules.GATING_CATEGORY in policy.blocked_categories_for(uid) \
                and content.SEVERITY[tolerance] > content.SEVERITY[content.IMMODEST]:
            tolerance = content.IMMODEST
        text = TextFilter(TextPolicy(policy.language_filter_for(uid), tolerance),
                          (self.owner.wordlist, self.owner.scorer))
        noted: set[str] = set()

        def note(error: OutputBlocked) -> None:
            # Some APIs send a finished call three times over: one line.
            if error.describe() not in noted:
                noted.add(error.describe())
                log.info("AI tool call refused: %s", error.describe())
                self._note(flow, uid, error, call=True)

        # Words in a call may be let through for a program on this account
        # that writes code. A chat page shows what is in a call, so there
        # it is part of the answer whatever the setting.
        check = not coding_tool(provider(flow.request.pretty_host), flow) or policy.filter_ai_tools_for(uid)
        return ContentFilter(text, ImageFilter(level, self._judge), check, note)

    def _judge(self, data: bytes) -> vision.ImageVerdict | None:
        # Generated content must not inherit the ordinary web icon exemption.
        if len(data) < vision.MIN_IMAGE_BYTES:
            return None
        return self.owner.vision.verdict(data)

    def _note(self, flow: http.HTTPFlow, uid: int, error: OutputBlocked, *, call: bool = False) -> None:
        """One line in the activity log; never a filtering failure."""
        try:
            activity.record("proxy", activity.BLOCK, uid, url=flow.request.pretty_url,
                            why=("ai-call:" if call else "ai:") + error.reason,
                            detail=error.describe())
        except Exception:  # noqa: BLE001 - the log is a convenience
            log.debug("could not record activity", exc_info=True)

    # ---- hooks ------------------------------------------------------------

    def request(self, flow: http.HTTPFlow) -> None:
        if flow.response is not None or flow.metadata.get("kosher_uid") is None:
            return
        if not self.owner.policy.filter_ai_for(flow.metadata["kosher_uid"]):
            return
        selected = provider(flow.request.pretty_host)
        if selected is None and looks_like_ai(flow):
            flow.metadata["kosher_ai"] = True
        if selected == "api" or flow.metadata.get("kosher_ai") \
                or (selected is not None and not is_asset(flow.request.path)):
            # The body callback sees wire bytes; ask for them uncompressed.
            flow.request.headers["accept-encoding"] = "identity"

    def responseheaders(self, flow: http.HTTPFlow) -> None:
        uid = flow.metadata.get("kosher_uid")
        response = flow.response
        if uid is None or response is None:
            return  # not a filtered account's connection (the main addon streams it)
        if not self.owner.policy.filter_ai_for(flow.metadata["kosher_uid"]):
            return
        selected = provider(flow.request.pretty_host)
        kind = body_kind(selected, flow)
        if kind is None:
            return
        lenient = selected is None  # a host nobody listed: unreadable is not refused
        filters = self._filters(uid, flow)
        note = lambda error, flow=flow, uid=uid: self._note(flow, uid, error)  # noqa: E731
        try:
            decoder = Decoder(header(response.headers, "content-encoding"))
        except OutputBlocked as error:
            if lenient:
                return  # an encoding we cannot read, on a host we do not know: leave it
            log.info("AI answer refused before its body: %s", error)
            note(error)
            if kind == "json":
                response.status_code = 502
            response.stream = _refused(kind)
        else:
            stream: BrowserStream | LineStream | ApiStream | ApiLines | None = None
            if kind == "events":
                if selected == "chatgpt" and not api_shaped(selected, flow):
                    stream = BrowserStream(filters)
                else:
                    stream = ApiStream(filters, lenient)
            elif kind == "lines":
                stream = LineStream(filters, note) if selected == "chatgpt" else ApiLines(filters, lenient)
            body = ResponseBody(filters, kind, decoder, stream, note, lenient)
            if kind == "json" and selected == "api":
                # One document, sent whole. Held here rather than in the
                # body callback, so that a refusal can still change the
                # status: an error under "200" reads as a broken answer.
                response.stream = False
                flow.metadata["kosher_ai_body"] = body
            else:
                response.stream = body
        for name in DROPPED_HEADERS:
            if name in response.headers:
                del response.headers[name]
        response.headers["cache-control"] = "no-store"
        response.headers["x-kosheros"] = "ai-inspected"

    def response(self, flow: http.HTTPFlow) -> None:
        body = flow.metadata.pop("kosher_ai_body", None)
        response = flow.response
        if body is None or response is None:
            return
        checked = body.output(response.raw_content or b"") + body.output(b"")
        if body.refused:
            response.status_code, response.reason = 400, "Bad Request"
            # The makers' own libraries read this: asking again would only
            # spend another answer on the same refusal.
            response.headers["x-should-retry"] = "false"
        response.content = checked

    def websocket_message(self, flow: http.HTTPFlow) -> None:
        uid = flow.metadata.get("kosher_uid")
        if flow.websocket is None or uid is None:
            return
        if not self.owner.policy.filter_ai_for(uid):
            self.sockets.pop(flow.id, None)
            return
        if provider(flow.request.pretty_host) not in {"chatgpt", "api"}:
            return
        message = flow.websocket.messages[-1]
        if getattr(message, "injected", False):
            return  # a frame this addon added, already checked
        state = self.sockets.get(flow.id)
        if state == REFUSED:
            # The notice went out on the last frame; nothing more passes either way.
            message.drop()
            flow.kill()
            return
        if message.from_client:
            return
        try:
            if not message.is_text:
                raise OutputBlocked("Unsupported AI websocket protocol")
            socket = state or self.sockets.setdefault(flow.id, SocketFilter(self._filters(uid, flow)))
            frames = socket.feed(message.content)
            if not frames:
                message.drop()  # part of a call still being held
                return
            message.content = frames[0]
            for extra in frames[1:]:
                _inject(flow, extra)
        except (OutputBlocked, InvalidEventStream, UnicodeError, RecursionError) as error:
            blocked = error if isinstance(error, OutputBlocked) else OutputBlocked(str(error))
            message.content = error_body(blocked.describe())
            self.sockets[flow.id] = REFUSED
            log.info("AI websocket refused: %s: %s", error, blocked.describe())
            self._note(flow, uid, blocked)

    def websocket_end(self, flow: http.HTTPFlow) -> None:
        self.sockets.pop(flow.id, None)

    def error(self, flow: http.HTTPFlow) -> None:
        self.sockets.pop(flow.id, None)


def _inject(flow: http.HTTPFlow, frame: bytes) -> None:
    """Send one more frame to the client, after the one being handled."""
    from mitmproxy import ctx  # at call time: the proxy's, not an import-time stand-in
    master = getattr(ctx, "master", None)
    if master is None:  # outside a running proxy (tests)
        log.debug("no proxy master to inject a websocket frame into")
        return
    master.commands.call("inject.websocket", flow, True, frame, True)


def _refused(kind: Kind) -> Callable[[bytes], list[bytes]]:
    """A body callback that drops every upstream byte and sends the notice once."""
    sent = False

    def body(chunk: bytes) -> list[bytes]:
        nonlocal sent
        if sent:
            return []
        sent = True
        if kind == "events":
            return [b"event: error\ndata: " + ERROR + b"\n\n"]
        if kind == "lines":
            return [dumps({"version": 1, "type": "end"}).encode() + b"\n"]
        return [ERROR]

    return body
