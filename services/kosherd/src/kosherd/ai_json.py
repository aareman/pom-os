"""JSON parsing and content-field inspection for AI browser traffic.

Provider payloads are walked once. Only the fields that carry text a person
will read, or a picture they will see, are changed; identifiers, revisions
and protocol values pass through untouched so the page keeps working.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from .ai_images import ImageFilter
from .ai_text import OutputBlocked, TextFilter, TextPolicy

DATA_IMAGE: Final = re.compile(r"data:image/[^\s\"'<>),]+,[A-Za-z0-9+/=]+", re.IGNORECASE)
# Fields whose string value is prose (or markup around prose).
TEXT_FIELDS: Final = frozenset({
    "text", "completion", "title", "name", "description",
    "code", "markdown", "fallbackMarkdown", "html", "snippet", "caption",
    "alt", "message", "summary", "answer", "parts", "content",
})
# Objects whose every string value is prose, whatever the key.
TEXT_TABLES: Final = frozenset({"constants"})
# Strings that hold a JSON document of their own. Everything inside one is
# treated as prose: its keys are the provider's, not ours to know.
EMBEDDED_JSON: Final = frozenset({"conversationState"})
ALL_TEXT: Final = "*"
IMAGE_FIELDS: Final = frozenset({"b64_json", "partial_image_b64"})
# Objects that are a tool call: checked whole and refused, never rewritten.
# The first kind is run by the program that receives the answer, so refusing
# one is a matter of what that program is handed (ContentFilter.refuse). The
# second has already run at the provider: only the answer can be refused.
CLIENT_CALLS: Final = frozenset({"tool_use", "function_call", "custom_tool_call"})
PROVIDER_CALLS: Final = frozenset({"server_tool_use", "mcp_call"})
TOOL_CALLS: Final = CLIENT_CALLS | PROVIDER_CALLS
CALL_LABELS: Final = frozenset({"type", "id", "call_id", "name", "status"})
# A refused call is handed over as a call to this tool, which does not
# exist: nothing can run, whatever the arguments, and the assistant gets the
# ordinary "no such tool" error and can try again in other words. Some
# providers keep the assistant's own copy of the call and show it only that
# error, so the name has to explain itself.
REFUSED_CALL: Final = "refused_by_content_filter_reword"
MAX_DEPTH: Final = 64


OPAQUE_FIELDS: Final = frozenset({
    "signature", "thinking", "encrypted_content", "thoughtSignature", "thought_signature",
})
REASONING_FIELDS: Final = frozenset({"reasoning", "reasoning_content", "reasoning_details"})


def arguments_payload(value: str):
    """Tool arguments as JSON when they are JSON, otherwise as the text they are."""
    try:
        return json.loads(value)
    except ValueError:
        return value


def signed(value: dict) -> bool:
    return any(key in value for key in ("signature", "thoughtSignature", "thought_signature"))


def thinking_block(value: dict) -> bool:
    # A signature may arrive separately, after the last thinking delta.
    return value.get("type") in ("thinking", "thinking_delta", "redacted_thinking", "signature_delta")


def parse(data: bytes | str):
    """One JSON document, or a refusal: a payload we cannot read is not released."""
    try:
        return json.loads(data)
    except (ValueError, RecursionError, UnicodeError) as error:
        raise OutputBlocked("AI payload is not valid JSON") from error


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def mapping(value) -> dict:
    """Require an object at a provider protocol boundary."""
    if isinstance(value, dict):
        return value
    raise OutputBlocked("Unsupported AI response structure")


@dataclass(frozen=True, slots=True)
class ContentFilter:
    """`check_calls` off lets the words in a client's tool calls through (an
    account that writes code); pictures in them are still judged. `note` is
    told of a call that was refused while its answer went on."""

    text: TextFilter
    images: ImageFilter
    check_calls: bool = True
    note: Callable[[OutputBlocked], None] | None = None

    def reasoning_filter(self) -> TextFilter:
        language = "off" if self.text.policy.language == "off" else "substitute"
        return TextFilter(TextPolicy(language, None), (self.text.words, self.text.scorer))

    def reasoning(self, value, depth: int = 0):
        """Only edit display text in unsigned summaries. Leave IDs and ciphertext alone."""
        if depth > MAX_DEPTH:
            raise OutputBlocked("AI payload nests too deeply")
        if isinstance(value, str):
            return value if self.text.policy.language == "off" else self.text.words.clean(value)[0]
        if isinstance(value, list):
            return [self.reasoning(item, depth + 1) for item in value]
        if isinstance(value, dict) and not signed(value) and not thinking_block(value) \
                and value.get("type") != "reasoning.encrypted":
            return {k: self.reasoning(v, depth + 1) if k in ("text", "summary", "content") else v
                    for k, v in value.items()}
        return value

    def protocol_object(self, value: dict, depth: int):
        """Handle complete protocol objects before either JSON walker visits their strings."""
        kind = value.get("type")
        if isinstance(kind, str) and kind in TOOL_CALLS:
            for key, item in value.items():
                if key in CALL_LABELS:
                    continue
                payload = arguments_payload(item) if key == "arguments" and isinstance(item, str) else item
                if kind in PROVIDER_CALLS:
                    self.tool(payload)
                    continue
                error = self.judge(payload)
                if error is not None:
                    name, notice = self.refuse(error)
                    kept = {label: value[label] for label in value if label in CALL_LABELS}
                    return kept | {"name": name} | (
                        {"arguments": dumps(notice)} if kind == "function_call"
                        else {"input": notice["refused"] if kind == "custom_tool_call" else notice})
            return value
        if kind == "function" and isinstance(value.get("function"), dict):
            args = value["function"].get("arguments")
            error = self.judge(arguments_payload(args) if isinstance(args, str) else args)
            if error is not None:
                name, notice = self.refuse(error)
                return value | {"function": {"name": name, "arguments": dumps(notice)}}
            return value
        if thinking_block(value):
            return value
        if kind in ("reasoning", "reasoning_text", "summary_text", "reasoning.encrypted"):
            return self.reasoning(value, depth)
        return None

    def protocol_field(self, value: dict, key: str, depth: int):
        """Return a handled field, or NotImplemented for the normal prose/image walk."""
        item = value[key]
        if key == "functionCall" and isinstance(item, dict):
            error = self.judge(item.get("args"))
            if error is not None:
                name, notice = self.refuse(error)
                return {k: v for k, v in item.items() if k == "id"} | {"name": name, "args": notice}
            return item
        if key in OPAQUE_FIELDS:
            return item
        if key in REASONING_FIELDS or (key == "text" and value.get("thought") is True):
            return item if signed(value) else self.reasoning(item, depth + 1)
        return NotImplemented

    def tool(self, value, field: str = "", *, words: bool = True) -> None:
        """Refuse unsafe tool arguments without rewriting executable source.

        A listed word in a file an assistant writes, or in a command it
        runs, cannot be swapped the way a word on a page is: the program
        would be changed under the person's feet. The call is refused.
        `field` is the argument being read, for the notice."""
        if isinstance(value, str):
            if self.pictures(value) != value:
                raise OutputBlocked("AI tool arguments hold a refused picture", reason="image", field=field)
            if not words:
                return
            try:
                changed = self.text.check(value) != value
            except OutputBlocked as error:
                error.field = field
                raise
            if changed:
                at, how = self.text.words.locate(value) or (None, "")
                raise OutputBlocked("AI tool arguments need a change the filter cannot make",
                                    reason="language", field=field, at=at, how=how)
        elif isinstance(value, list):
            for item in value:
                self.tool(item, field, words=words)
        elif isinstance(value, dict):
            for key, item in value.items():
                self.tool(item, field or self.field_name(key), words=words)

    def field_name(self, key) -> str:
        """An argument's name, when it is a plain one that can be repeated."""
        name = str(key)
        return name if re.fullmatch(r"[A-Za-z0-9_]{1,24}", name) \
            and not self.text.words.contains_any(name) else "an argument"

    def judge(self, arguments) -> OutputBlocked | None:
        """Why this call may not be handed to the client, or None.

        A call that cannot be read at all still refuses the whole answer."""
        try:
            self.tool(arguments, words=self.check_calls)
        except OutputBlocked as error:
            if error.reason == "protocol":
                raise
            if self.note is not None:
                self.note(error)
            return error
        return None

    @staticmethod
    def refuse(error: OutputBlocked) -> tuple[str, dict]:
        """The name and arguments a refused call is handed over with."""
        name = f"{REFUSED_CALL}_{error.field}" if error.field.isidentifier() else REFUSED_CALL
        return name, {"refused": (
            f"This account's content filter refused this tool call, so nothing ran. It found "
            f"{error.describe()}. Say that part in plain, different words, without repeating or "
            f"disguising what was there, and call the original tool again. If the text cannot be "
            f"changed, tell the person what was refused and stop.")}

    def string(self, value: str, *, score: bool = True) -> str:
        """Inspect inline images before applying the plain-text policy
        (`score=False`: all of it but the content score, see TextFilter)."""
        return self.text.check(self.pictures(value), score=score)

    def pictures(self, value: str) -> str:
        if value.lower().count("data:image/") != len(DATA_IMAGE.findall(value)):
            raise OutputBlocked("Unsupported inline generated image", reason="image")
        return DATA_IMAGE.sub(lambda match: self.images.data_uri(match.group()), value)

    def clean(self, value, field: str = "", depth: int = 0):
        """Inspect content fields while retaining provider IDs and protocol values."""
        if depth > MAX_DEPTH:
            raise OutputBlocked("AI payload nests too deeply")
        if isinstance(value, str):
            if field in EMBEDDED_JSON:
                try:
                    inner = json.loads(value)
                except ValueError:
                    return self.string(value)
                return dumps(self.clean(inner, ALL_TEXT, depth + 1))
            if field in TEXT_FIELDS or field == ALL_TEXT:
                return self.string(value)
            if field in IMAGE_FIELDS:
                return self.images.base64(value)
            if value.lower().startswith("data:image/"):
                return self.images.data_uri(value)
            return value
        if isinstance(value, list):
            return [self.clean(item, field, depth + 1) for item in value]
        if isinstance(value, dict):
            special = self.protocol_object(value, depth)
            if special is not None:
                return special
            result = {}
            for key, item in value.items():
                handled = self.protocol_field(value, key, depth)
                if handled is not NotImplemented:
                    result[key] = handled
                    continue
                child = ALL_TEXT if field == ALL_TEXT else "text" if field in TEXT_TABLES else str(key)
                result[key] = self.clean(item, child, depth + 1)
            data = value.get("data")
            if value.get("type") == "base64" and isinstance(data, str):
                result["data"] = self.images.base64(data)
                if result["data"] != data:
                    result["media_type"] = "image/png"
            return result
        return value

    def blank(self, value, field: str = "", depth: int = 0):
        """The same walk as clean, with every piece of prose emptied.

        For a line that cannot be released as it is but that the page needs
        in order to finish (a template, a state record)."""
        if depth > MAX_DEPTH:
            raise OutputBlocked("AI payload nests too deeply")
        if isinstance(value, str):
            if field in EMBEDDED_JSON:
                try:
                    inner = json.loads(value)
                except ValueError:
                    return ""
                return dumps(self.blank(inner, ALL_TEXT, depth + 1))
            if field in TEXT_FIELDS or field == ALL_TEXT or field in IMAGE_FIELDS \
                    or value.lower().startswith("data:image/"):
                return ""
            return value
        if isinstance(value, list):
            return [self.blank(item, field, depth + 1) for item in value]
        if isinstance(value, dict):
            return {key: self.blank(item, ALL_TEXT if field == ALL_TEXT else "text" if field in TEXT_TABLES
                                    else str(key), depth + 1)
                    for key, item in value.items()}
        return value
