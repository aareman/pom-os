"""Model output as events, whatever the API speaks.

Four shapes cover the tools and sites a family meets: Anthropic Messages
(Claude Code, the Claude desktop and web apps), OpenAI Responses (Codex,
and the ChatGPT backend it talks to), OpenAI Chat Completions (most other
APIs copy it: xAI, Mistral, DeepSeek, Groq, OpenRouter, Together) and
Gemini. Each event is recognised by its shape, so one handler serves every
host and a host that serves two shapes.

Text deltas are joined per output stream and released with a held-back tail,
a tool call is held, name and all, until its arguments are complete, and the
full-text copies the APIs send at the end are checked whole. A refused call
is replaced (ContentFilter.refuse), not rewritten, and the answer goes on.
"""

from collections.abc import Callable
from typing import Final, final

from .ai_generic import GenericText
from .ai_json import (
    CLIENT_CALLS,
    ContentFilter,
    arguments_payload,
    dumps,
    mapping,
    parse,
    signed,
    thinking_block,
)
from .ai_lines import LineDecoder
from .ai_sse import Decoder, Event
from .ai_text import OutputBlocked, TextStream

ANTHROPIC: Final = frozenset({
    "message_start", "content_block_start", "content_block_delta", "content_block_stop",
    "message_delta", "message_stop", "ping", "error", "completion",
})
# Responses API text streams: the event prefix, and the field its ".done" carries.
RESPONSES_TEXT: Final = {
    "response.output_text": "text", "response.reasoning_summary_text": "text",
    "response.reasoning_text": "text", "response.refusal": "refusal",
}
RESPONSES_ARGUMENTS: Final = {
    "response.function_call_arguments": "arguments", "response.custom_tool_call_input": "input",
}
STREAM_KEYS: Final = ("item_id", "output_index", "content_index", "summary_index")
MAX_STREAMS: Final = 256
MAX_INPUT: Final = 1_000_000

Template = Callable[[str], dict]


@final
class ApiEvents:
    """One generation (or one socket): the events to send for each event received."""

    def __init__(self, filters: ContentFilter) -> None:
        self.filters = filters
        self.generic = GenericText(filters)
        self.streams: dict[tuple, tuple[TextStream, Template]] = {}
        self.inputs: dict[tuple, str] = {}
        self.calls: dict[tuple, dict] = {}  # calls announced but not yet released
        self.ended = False
        self.shape = ""  # which API this is, once an answer has begun
        self.block: tuple[int, str] | None = None  # Anthropic's open content block
        self.blocks = 0  # and the index the next one would have

    def event(self, data: dict) -> list[dict]:
        """What to send for this event: possibly nothing, while a call is held."""
        kind = data.get("type")
        if isinstance(kind, str):
            if kind in ANTHROPIC:
                out = self._anthropic(data)
                for item in out:
                    self._follow(item)
                return out
            if kind.startswith("response."):
                return self._responses(data)
        if isinstance(data.get("choices"), list):
            self.shape = "chat"
            return self._chat(data)
        if isinstance(data.get("candidates"), list):
            self.shape = "gemini"
            return self._gemini(data)
        # A shape nobody taught us: every string that reads as prose is checked.
        return [self.generic.clean(data)]

    def finish(self) -> list[dict]:
        """The stream ended: release what was held back, once it is checked."""
        if self.inputs or self.calls:
            raise OutputBlocked("AI tool arguments ended before they were complete")
        return self._flush(list(self.streams))

    def withhold(self, error: OutputBlocked) -> list[dict]:
        """End a refused answer as a finished one that says what was refused.

        An error event makes a tool throw the answer away and ask again
        blind, or stop. Finished normally, the notice is part of the
        conversation. Nothing for a shape this cannot end properly, or for
        an answer that could not be read: those stay errors."""
        if error.reason == "protocol" or self.ended:
            return []
        text = error.notice()
        if self.shape == "anthropic":
            out: list[dict] = []
            index = self.blocks
            if self.block is not None and self.block[1] == "text":
                index, text = self.block[0], "\n\n" + text
            else:
                if self.block is not None:
                    out.append({"type": "content_block_stop", "index": self.block[0]})
                out.append({"type": "content_block_start", "index": index,
                            "content_block": {"type": "text", "text": ""}})
            return out + [
                {"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": text}},
                {"type": "content_block_stop", "index": index},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                 "usage": {"output_tokens": 0}},
                {"type": "message_stop"}]
        if self.shape == "chat":
            return [{"object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": {"content": "\n\n" + text}, "finish_reason": "stop"}]}]
        if self.shape == "gemini":
            return [{"candidates": [{"index": 0, "finishReason": "STOP", "content": {
                "role": "model", "parts": [{"text": "\n\n" + text}]}}]}]
        return []

    # ---- shared ------------------------------------------------------------

    def _stream(self, key: tuple, template: Template, *, reasoning: bool = False) -> TextStream:
        found = self.streams.get(key)
        if found is not None:
            return found[0]
        if len(self.streams) >= MAX_STREAMS:
            raise OutputBlocked("Too many AI output streams")
        stream = (TextStream(self.filters.reasoning_filter()) if reasoning
                  else TextStream(self.filters.text, self.filters.string))
        self.streams[key] = (stream, template)
        return stream

    def _flush(self, keys: list[tuple]) -> list[dict]:
        out = []
        for key in keys:
            found = self.streams.pop(key, None)
            if found is None:
                continue
            stream, template = found
            text = stream.finish()
            if text:
                out.append(template(text))
        return out

    def _hold(self, key: tuple, part) -> None:
        if not isinstance(part, str) or len(self.inputs) >= 128:
            raise OutputBlocked("Unsupported AI tool arguments")
        pending = self.inputs.get(key, "") + part
        if len(pending) > MAX_INPUT:
            raise OutputBlocked("AI tool arguments exceed the inspection limit")
        self.inputs[key] = pending

    def _announce(self, key: tuple, call: dict) -> None:
        """Keep a call's opening back: its name depends on its arguments."""
        if len(self.calls) >= 128:
            raise OutputBlocked("Unsupported AI tool arguments")
        self.calls[key] = call

    # ---- Anthropic Messages --------------------------------------------------

    def _anthropic(self, data: dict) -> list[dict]:
        kind = data["type"]
        if kind == "completion":
            value = data.get("completion")
            if not isinstance(value, str):
                raise OutputBlocked("Invalid completion")
            stream = self._stream(("completion",), lambda t: {"type": "completion", "completion": t})
            data["completion"] = stream.push(value)
            if data.get("stop_reason"):
                data["completion"] += stream.finish()
                del self.streams[("completion",)]
                self.ended = True
            return [data]
        index = data.get("index", 0)
        if not isinstance(index, int) or isinstance(index, bool) or index < 0 or index > 1024:
            raise OutputBlocked("Invalid content block index")
        key = ("anthropic", index)
        if kind in {"content_block_start", "content_block_delta"}:
            field = "content_block" if kind == "content_block_start" else "delta"
            block = mapping(data.get(field))
            block_type = block.get("type")
            if block_type == "tool_use":
                self._announce(key, data)
                return [{"type": "ping"}]
            if block_type == "server_tool_use":
                return [self.filters.clean(data)]
            if block_type == "input_json_delta":
                self._hold(key, block.get("partial_json"))
                if key in self.calls:
                    return [{"type": "ping"}]  # so that the client sees the stream is alive
                data[field] = block | {"partial_json": ""}
                return [data]
            if thinking_block(block):
                return [data]
            value = block.get("text")
            if isinstance(value, str):
                stream = self._stream(key, lambda t, i=index: {
                    "type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": t}})
                data[field] = block | {"text": stream.push(value)}
                return [data]
            return [self.filters.clean(data)]
        out: list[dict] = []
        if kind == "content_block_stop":
            out += self._flush([key])
            pending = self.inputs.pop(key, None)
            call = self.calls.pop(key, None)
            if call is not None:
                out += self._anthropic_call(call, pending)
            elif pending is not None:
                self.filters.tool(parse(pending))
                out.append({"type": "content_block_delta", "index": index,
                            "delta": {"type": "input_json_delta", "partial_json": pending}})
        if kind == "message_stop":
            if self.inputs or self.calls:
                raise OutputBlocked("AI tool input ended inside a content block")
            out += self._flush(list(self.streams))
            self.ended = True
        out.append(self.filters.clean(data))
        return out

    def _follow(self, item: dict) -> None:
        """Keep account of which content block the client has open."""
        kind = item["type"]
        if kind == "message_start":
            self.shape = "anthropic"
        elif kind == "content_block_start":
            index = item.get("index", 0)
            self.block = (index, str(mapping(item.get("content_block")).get("type")))
            self.blocks = index + 1
        elif kind == "content_block_stop":
            self.block = None

    def _anthropic_call(self, start: dict, pending: str | None) -> list[dict]:
        """A finished call: its opening and its arguments, or its refusal."""
        block = mapping(start["content_block"])
        if pending:
            checked = self.filters.clean(block | {"input": parse(pending)})
            if checked["name"] != block.get("name"):
                pending = dumps(checked["input"])
            block = checked | {"input": {}}
        else:
            block = self.filters.clean(block)
        out = [start | {"content_block": block}]
        if pending:
            out.append({"type": "content_block_delta", "index": start.get("index", 0),
                        "delta": {"type": "input_json_delta", "partial_json": pending}})
        return out

    # ---- OpenAI Responses ----------------------------------------------------

    def _responses(self, data: dict) -> list[dict]:
        kind = data["type"]
        base = {name: data[name] for name in STREAM_KEYS if name in data}
        for prefix, field in RESPONSES_TEXT.items():
            reasoning = prefix.startswith("response.reasoning")
            if reasoning and signed(data) and kind.startswith(prefix + "."):
                return [data]
            key = ("responses", prefix, *(data.get(name) for name in STREAM_KEYS))
            if kind == prefix + ".delta":
                delta = data.get("delta")
                if not isinstance(delta, str):
                    raise OutputBlocked("Invalid AI text delta")
                stream = self._stream(key, lambda t, b=base, k=kind: b | {"type": k, "delta": t},
                                      reasoning=reasoning)
                data["delta"] = stream.push(delta)
                return [data]
            if kind == prefix + ".done":
                out = self._flush([key])
                value = data.get(field)
                if isinstance(value, str):
                    data[field] = self.filters.reasoning(value) if reasoning else self.filters.string(value)
                return out + [data]
        opened = ("item", data.get("output_index"))
        for prefix, field in RESPONSES_ARGUMENTS.items():
            key = ("arguments", prefix, data.get("item_id"), data.get("output_index"))
            if kind == prefix + ".delta":
                self._hold(key, data.get("delta"))
                data["delta"] = ""
                return [] if opened in self.calls else [data]
            if kind == prefix + ".done":
                self.inputs.pop(key, None)
                value = data.get(field)
                if not isinstance(value, str):
                    return [data]
                error = self.filters.judge(arguments_payload(value))
                name = None
                if error is not None:
                    name, notice = self.filters.refuse(error)
                    data[field] = value = dumps(notice) if field == "arguments" else notice["refused"]
                    if "name" in data:
                        data["name"] = name
                return self._open_item(opened, name) + [base | {"type": prefix + ".delta", "delta": value}, data]
        item = data.get("item")
        if isinstance(item, dict) and item.get("type") in CLIENT_CALLS:
            if kind == "response.output_item.added":
                self._announce(opened, data)
                return []
            if kind == "response.output_item.done":
                data["item"] = self.filters.clean(item)
                return self._open_item(opened, data["item"].get("name")) + [data]
        response = data.get("response")
        if isinstance(response, dict):
            # The response object echoes the request (instructions, input):
            # those are the person's own words. Only the model's output is ours.
            output = response.get("output")
            if output is not None:
                response["output"] = self.filters.clean(output, "output")
            if kind in {"response.completed", "response.failed", "response.incomplete"}:
                self.ended = True
                # A call cut off before its arguments came is not handed over.
                self.calls.clear()
                self.inputs.clear()
            return [data]
        return [self.filters.clean(data)]

    def _open_item(self, key: tuple, name: str | None) -> list[dict]:
        """The held opening of a call, under the name it is released with."""
        added = self.calls.pop(key, None)
        if added is None:
            return []
        if name is not None:
            added["item"]["name"] = name
        return [self.filters.clean(added)]

    # ---- OpenAI Chat Completions ---------------------------------------------

    def _chat(self, data: dict) -> list[dict]:
        out: list[dict] = []
        for choice in data["choices"]:
            choice = mapping(choice)
            index = choice.get("index", 0)
            delta = choice.get("delta")
            if isinstance(delta, dict):
                for field in ("content", "reasoning_content", "reasoning"):
                    if field != "content" and signed(delta):
                        continue
                    value = delta.get(field)
                    if isinstance(value, str):
                        stream = self._stream(("chat", index, field), lambda t, i=index, f=field, d=data: {
                            "id": d.get("id"), "object": "chat.completion.chunk",
                            "choices": [{"index": i, "delta": {f: t}, "finish_reason": None}]},
                            reasoning=field != "content")
                        delta[field] = stream.push(value)
                calls = delta.get("tool_calls")
                if isinstance(calls, list):
                    for call in calls:
                        self._chat_call(("chat", index, "call", mapping(call).get("index", 0)), call)
                    del delta["tool_calls"]
            if isinstance(choice.get("message"), dict):
                choice["message"] = self.filters.clean(choice["message"], "message")
            if choice.get("finish_reason"):
                out += self._flush([key for key in self.streams if key[:2] == ("chat", index)])
                for key in [key for key in self.calls if key[:3] == ("chat", index, "call")]:
                    call = self.calls.pop(key)
                    call["function"]["arguments"] = self.inputs.pop(key, "")
                    checked = self.filters.clean({"type": "function"} | call)
                    out.append({name: data[name] for name in ("id", "created", "model") if name in data} | {
                        "object": "chat.completion.chunk", "choices": [{
                            "index": index, "finish_reason": None, "delta": {"tool_calls": [checked]}}]})
        return out + [data]

    def _chat_call(self, key: tuple, part: dict) -> None:
        """Join one piece of a call: the first carries its name, the rest its arguments."""
        if key not in self.calls:
            self._announce(key, {"index": key[3], "function": {}})
        call = self.calls[key]
        function = part.get("function")
        if isinstance(function, dict):
            if isinstance(function.get("arguments"), str):
                self._hold(key, function["arguments"])
            call["function"] |= {k: v for k, v in function.items() if k != "arguments" and v is not None}
        call |= {k: v for k, v in part.items() if k not in ("function", "index") and v is not None}

    # ---- Gemini ----------------------------------------------------------------

    def _gemini(self, data: dict) -> list[dict]:
        for candidate in data["candidates"]:
            candidate = mapping(candidate)
            index = candidate.get("index", 0)
            content = candidate.get("content")
            if not isinstance(content, dict) or not isinstance(content.get("parts"), list):
                continue
            kept: list[dict] = []
            text = ""
            for part in content["parts"]:
                part = mapping(part)
                if part.get("thought") is True:
                    kept.append(self.filters.reasoning(part))
                elif signed(part) and isinstance(part.get("text"), str):
                    # A signed visible answer still needs the account's checks.
                    self.filters.tool(part["text"])
                    kept.append(part)
                elif isinstance(part.get("text"), str):
                    text += part["text"]
                else:
                    kept.append(self.filters.clean(part))
            key = ("gemini", index)
            stream = self._stream(key, lambda t, i=index: {
                "candidates": [{"index": i, "content": {"role": "model", "parts": [{"text": t}]}}]})
            released = stream.push(text)
            if candidate.get("finishReason"):
                released += stream.finish()
                self.streams.pop(key, None)
            content["parts"] = kept + ([{"text": released}] if released or text else [])
        return [data]


@final
class ApiStream:
    """The events of one HTTP event stream, checked.

    `lenient` is for a host nobody listed: an event whose data is not JSON
    is treated as the prose it probably is, rather than refused.
    """

    def __init__(self, filters: ContentFilter, lenient: bool = False) -> None:
        self.api = ApiEvents(filters)
        self.lenient = lenient
        self.decoder = Decoder()
        self.named = False
        self.events = 0

    def feed(self, chunk: bytes) -> bytes:
        output = bytearray()
        for event in self.decoder.feed(chunk):
            self.events += 1
            if self.events > 100_000:
                raise OutputBlocked("AI stream exceeds the event limit")
            try:
                output.extend(self.event(event))
            except OutputBlocked as error:
                error.released = bytes(output)
                raise
        return bytes(output)

    def withhold(self, error: OutputBlocked) -> bytes:
        """The rest of the wire for a refused answer, or nothing (see ApiEvents)."""
        items = self.api.withhold(error)
        done = b"data: [DONE]\n\n" if items and self.api.shape == "chat" else b""
        return b"".join(self.encode(item) for item in items) + done

    def finish(self) -> bytes:
        self.decoder.finish()
        return b"".join(self.encode(item) for item in self.api.finish())

    def event(self, event: Event) -> bytes:
        payload = event.data
        if payload is None:
            return event.encode()
        if payload.strip() == "[DONE]":
            return b"".join(self.encode(item) for item in self.api.finish()) + event.encode()
        self.named = event.name != "message"
        try:
            document = parse(payload)
        except OutputBlocked:
            if not self.lenient:
                raise
            return event.encode(self.api.generic.text(payload))
        if not isinstance(document, dict):
            if not self.lenient:
                raise OutputBlocked("Unsupported AI response structure")
            return event.encode(dumps(self.api.generic.clean(document)))
        kind = document.get("type")
        outputs = self.api.event(document)
        if not outputs:
            return b": held\n\n"  # a comment, so the client sees the stream is alive
        extra = b"".join(self.encode(item) for item in outputs[:-1])
        if outputs[-1].get("type") != kind:  # another event took its place
            return extra + self.encode(outputs[-1])
        return extra + event.encode(dumps(outputs[-1]))

    def encode(self, data: dict) -> bytes:
        kind = data.get("type")
        lines = (f"event: {kind}".encode(),) if self.named and isinstance(kind, str) else ()
        return Event(lines).encode(dumps(data))


@final
class ApiLines:
    """One JSON object per line, from a host with no page protocol of its own."""

    def __init__(self, filters: ContentFilter, lenient: bool = False) -> None:
        self.api = ApiEvents(filters)
        self.lenient = lenient
        self.decoder = LineDecoder()
        self.lines = 0

    def feed(self, chunk: bytes) -> bytes:
        return b"".join(self.line(raw) for raw in self.decoder.feed(chunk))

    def finish(self) -> bytes:
        output = b"".join(self.line(raw) for raw in self.decoder.finish())
        return output + b"".join(dumps(item).encode() + b"\n" for item in self.api.finish())

    def line(self, raw: bytes) -> bytes:
        if not raw.strip():
            return raw + b"\n"
        self.lines += 1
        if self.lines > 100_000:
            raise OutputBlocked("AI stream exceeds the line limit")
        try:
            document = parse(raw)
        except OutputBlocked:
            if not self.lenient:
                raise
            return self.api.generic.text(raw.decode("utf-8", "replace")).encode() + b"\n"
        if not isinstance(document, dict):
            if not self.lenient:
                raise OutputBlocked("Unsupported AI response structure")
            return dumps(self.api.generic.clean(document)).encode() + b"\n"
        return b"".join(dumps(item).encode() + b"\n" for item in self.api.event(document))
