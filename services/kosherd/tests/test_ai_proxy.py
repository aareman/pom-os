"""The addon on real mitmproxy flows: what it touches, what it leaves alone."""

import gzip
import json

import pytest

pytest.importorskip("mitmproxy")
from kosherd import ai_proxy
from kosherd.ai_images import BLANK_IMAGE
from kosherd.ai_lines import BLOCKED_TEXT
from kosherd.ai_proxy import AIFilter, provider
from kosherd.content import Scorer
from kosherd.language import Wordlist
from mitmproxy import http
from mitmproxy.test.tflow import tflow


class Policy:
    def __init__(self, level: str = "all", language: str = "substitute") -> None:
        self.level, self.language = level, language

    def media_level_for(self, uid):
        return self.level

    def filter_ai_for(self, uid):
        return True

    def filter_ai_tools_for(self, uid):
        return True

    def language_filter_for(self, uid):
        return self.language

    def blocked_categories_for(self, uid):
        return []


class Vision:
    def verdict(self, data):
        return None


class Owner:
    def __init__(self, **policy) -> None:
        self.policy = Policy(**policy)
        self.wordlist = Wordlist({"damn": "darn"})
        self.scorer = Scorer({"restricted": ("nsfw", 30), "content": ("nsfw", 30)})
        self.vision = Vision()


def flow_for(url: str, status: int = 200, body: bytes = b"", uid: int | None = 1000,
             **headers: str) -> http.HTTPFlow:
    flow = tflow(resp=True)
    flow.request = http.Request.make("GET", url)
    flow.response = http.Response.make(status, body)
    for name, value in headers.items():
        # Set afterwards: Response.make drops a content-encoding it cannot apply.
        flow.response.headers[name] = value
    if uid is not None:
        flow.metadata["kosher_uid"] = uid
    return flow


def out(flow: http.HTTPFlow, chunk: bytes) -> bytes:
    """One call of the body callback: the bytes it hands mitmproxy to send."""
    stream = flow.response.stream
    assert callable(stream)
    sent = stream(chunk)
    assert isinstance(sent, list), "an empty chunk would end an HTTP/1.1 body"
    return b"".join(sent)


def drive(flow: http.HTTPFlow, *chunks: bytes) -> bytes:
    """Feed the body callback the way mitmproxy does, ending with b''."""
    return b"".join(out(flow, chunk) for chunk in (*chunks, b""))


@pytest.mark.parametrize("host, expected", [
    ("chatgpt.com", "chatgpt"),
    ("ab.chatgpt.com", "chatgpt"),
    ("chat.openai.com", "chatgpt"),
    ("claude.ai", "claude"),
    ("api.claude.ai", "claude"),
    ("api.anthropic.com", "api"),
    ("api.openai.com", "api"),
    ("generativelanguage.googleapis.com", "api"),
    ("openrouter.ai", "api"),
    ("mcp-proxy.anthropic.com", None),
    ("chatgpt.com.evil.test", None),
    ("notchatgpt.com", None),
    ("example.org", None),
])
def test_provider_is_the_site_or_one_of_its_subdomains(host: str, expected) -> None:
    assert provider(host) == expected


@pytest.mark.parametrize("url, status, content_type", [
    ("https://chatgpt.com/backend-api/sentinel/sdk.js", 200, "text/javascript; charset=utf-8"),
    ("https://chatgpt.com/backend-api/files/x/download", 302, ""),
    ("https://chatgpt.com/unauth-mweb/events/business", 204, ""),
    ("https://chatgpt.com/backend-api/conversation/x", 304, ""),
    ("https://claude.ai/api/organizations/o/chat_conversations/c", 204, ""),
    ("https://chatgpt.com/backend-api/me", 200, "application/json"),
    ("https://chatgpt.com/backend-api/estuary/content", 200, "image/png"),
    ("https://chatgpt.com/backend-api/conversation/x", 500, "application/json"),
])
def test_everything_that_is_not_an_answer_is_left_exactly_as_it_was(url, status, content_type) -> None:
    # Given a response on an AI site that carries no answer.
    addon = AIFilter(Owner())
    headers = {"content-type": content_type} if content_type else {}
    flow = flow_for(url, status, b"abcdefg", **headers)
    before = list(flow.response.headers.items(multi=True))
    # When the headers hook runs, then nothing about the response changed.
    addon.responseheaders(flow)
    assert flow.response.status_code == status
    assert flow.response.stream is False
    assert list(flow.response.headers.items(multi=True)) == before


def test_a_stream_on_a_host_nobody_listed_is_read_leniently() -> None:
    # Given some AI site's own event stream, on a host not in any list.
    addon = AIFilter(Owner())
    flow = flow_for("https://chat.example.org/api/answer", **{"content-type": "text/event-stream"})
    addon.responseheaders(flow)
    assert flow.response.headers["x-kosheros"] == "ai-inspected"
    # When its events are JSON of its own shape, or not JSON at all, then prose is checked
    # and nothing is refused for its shape.
    output = drive(flow, b'data: {"piece":"a damn fine answer","id":"x_damn"}\n\n', b"data: plain damn text\n\n")
    assert b'"piece":"a darn fine answer"' in output and b'"id":"x_damn"' in output
    assert b"data: plain darn text" in output


def test_an_unreadable_encoding_on_a_host_nobody_listed_is_left_alone() -> None:
    addon = AIFilter(Owner())
    flow = flow_for("https://chat.example.org/api/answer",
                    **{"content-type": "text/event-stream", "content-encoding": "x-secret"})
    addon.responseheaders(flow)
    assert flow.response.stream is False


def test_a_request_that_looks_like_an_ai_call_marks_its_json_answer_for_reading() -> None:
    # Given a chat completion request to a self-hosted gateway.
    addon = AIFilter(Owner())
    flow = flow_for("https://llm.example.org/v1/chat/completions")
    flow.request = http.Request.make("POST", "https://llm.example.org/v1/chat/completions",
                                     json.dumps({"model": "x", "messages": []}).encode(),
                                     {"content-type": "application/json"})
    flow.response = None
    addon.request(flow)
    assert flow.metadata.get("kosher_ai") is True
    assert flow.request.headers["accept-encoding"] == "identity"
    # When the JSON answer comes back, then it is checked whole.
    flow.response = http.Response.make(200, b"", {"content-type": "application/json"})
    addon.responseheaders(flow)
    body = json.dumps({"id": "c_1", "choices": [{"message": {"content": "a damn fine answer"}}]}).encode()
    assert json.loads(drive(flow, body))["choices"][0]["message"]["content"] == "a darn fine answer"


def test_ordinary_json_on_an_unlisted_host_is_not_touched() -> None:
    addon = AIFilter(Owner())
    flow = flow_for("https://shop.example.org/api/cart")
    flow.request = http.Request.make("POST", "https://shop.example.org/api/cart",
                                     json.dumps({"items": [], "model": "T-800"}).encode(),
                                     {"content-type": "application/json"})
    flow.response = None
    addon.request(flow)
    assert "kosher_ai" not in flow.metadata
    flow.response = http.Response.make(200, b"{}", {"content-type": "application/json"})
    addon.responseheaders(flow)
    assert flow.response.stream is False


def test_an_unfiltered_connection_is_not_inspected() -> None:
    addon = AIFilter(Owner())
    flow = flow_for("https://chatgpt.com/backend-api/f/conversation", uid=None,
                    **{"content-type": "text/event-stream"})
    addon.responseheaders(flow)
    assert flow.response.stream is False


def test_requests_ask_for_uncompressed_answers_but_not_assets() -> None:
    addon = AIFilter(Owner())
    chat = flow_for("https://chatgpt.com/unauth-mweb/conversation/updates?x=1")
    chat.response = None
    addon.request(chat)
    assert chat.request.headers["accept-encoding"] == "identity"
    asset = flow_for("https://chatgpt.com/unauth-mweb/assets/app-abc.js?v=2")
    asset.response = None
    asset.request.headers["accept-encoding"] = "br, gzip"
    addon.request(asset)
    assert asset.request.headers["accept-encoding"] == "br, gzip"


def test_conversation_lines_are_checked_as_they_stream() -> None:
    # Given ChatGPT's conversation stream, with the answer still being generated.
    addon = AIFilter(Owner())
    flow = flow_for("https://chatgpt.com/unauth-mweb/conversation/updates",
                    **{"content-type": "application/vnd.openai.conversation-source+ndjson; charset=utf-8",
                       "content-encoding": "Identity", "content-length": "999"})
    addon.responseheaders(flow)
    assert flow.response.headers["x-kosheros"] == "ai-inspected"
    assert "content-length" not in flow.response.headers
    assert "content-encoding" not in flow.response.headers
    assert flow.response.headers["cache-control"] == "no-store"
    first = json.dumps({"version": 1, "type": "content", "messageId": "m", "revision": 1,
                        "mode": "replace", "status": "streaming",
                        "markdown": "a damn long answer. " * 40}).encode() + b"\n"
    done = json.dumps({"version": 1, "type": "content", "messageId": "m", "revision": 2,
                       "mode": "append", "baseRevision": 1, "status": "complete",
                       "markdown": ""}).encode() + b"\n"
    # When the first line arrives, then checked text is already on its way.
    early = out(flow, first)
    assert b"darn long" in early and b"damn" not in early
    rest = out(flow, done) + out(flow, b"")
    assert b"damn" not in rest
    assert json.loads(rest.split(b"\n")[0])["status"] == "complete"


def test_a_compressed_answer_is_decoded_and_checked_not_refused() -> None:
    # Given a server that compressed the stream although identity was asked for.
    addon = AIFilter(Owner())
    flow = flow_for("https://chatgpt.com/backend-api/f/conversation",
                    **{"content-type": "text/event-stream", "content-encoding": "gzip"})
    addon.responseheaders(flow)
    wire = (b'data: {"message":{"status":"finished_successfully","content":'
            b'{"parts":["a damn fine answer"]}}}\n\ndata: [DONE]\n\n')
    packed = gzip.compress(wire)
    # When it arrives in pieces, then the checked plain text comes out.
    output = drive(flow, packed[:10], packed[10:])
    assert b"darn fine answer" in output
    assert b"damn" not in output
    assert b"[DONE]" in output
    assert "content-encoding" not in flow.response.headers


def test_an_unreadable_encoding_is_refused_without_forwarding_a_byte() -> None:
    # Given an encoding the addon cannot decode.
    addon = AIFilter(Owner())
    flow = flow_for("https://chatgpt.com/backend-api/f/conversation",
                    **{"content-type": "text/event-stream", "content-encoding": "x-secret"})
    addon.responseheaders(flow)
    # When the upstream body flows, then the client sees the notice and nothing else.
    output = drive(flow, b"data: unchecked damn words\n\n", b"data: [DONE]\n\n")
    assert output == b"event: error\ndata: " + ai_proxy.ERROR + b"\n\n"
    assert b"unchecked" not in output and b"damn" not in output


def test_a_malformed_stream_emits_an_error_and_drops_what_follows() -> None:
    addon = AIFilter(Owner())
    flow = flow_for("https://claude.ai/api/organizations/o/chat_conversations/c/completion",
                    **{"content-type": "text/event-stream"})
    addon.responseheaders(flow)
    output = out(flow, b"event: content_block_delta\ndata: {broken}\n\n")
    assert b"kosher_content_blocked" in output
    assert flow.response.stream(b"data: unchecked following payload\n\n") == []


def test_history_json_is_checked_before_any_byte_is_released() -> None:
    # Given a conversation being opened, with text and an inline picture.
    addon = AIFilter(Owner())
    flow = flow_for("https://claude.ai/api/organizations/o/chat_conversations/c?tree=True",
                    **{"content-type": "application/json"})
    addon.responseheaders(flow)
    source = json.dumps({"chat_messages": [{"text": "damn", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "YQ=="}},
    ]}]}).encode()
    # When it arrives in incomplete chunks, then nothing is sent (not even an empty chunk).
    assert flow.response.stream(source[:20]) == []
    assert flow.response.stream(source[20:]) == []
    output = json.loads(out(flow, b""))
    # Then the only released document carries checked text and image data.
    message = output["chat_messages"][0]
    assert message["text"] == "darn"
    assert message["content"][0]["source"]["data"] == BLANK_IMAGE
    assert message["content"][0]["source"]["media_type"] == "image/png"


def test_a_refusal_is_written_to_the_activity_log(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given an account whose language filter blocks.
    noted: list[dict] = []
    monkeypatch.setattr(ai_proxy.activity, "record",
                        lambda writer, kind, uid, **fields: noted.append({"kind": kind, "uid": uid} | fields))
    addon = AIFilter(Owner(language="block"))
    flow = flow_for("https://chatgpt.com/unauth-mweb/conversation/updates",
                    **{"content-type": "application/vnd.openai.conversation-source+ndjson"})
    addon.responseheaders(flow)
    wire = json.dumps({"version": 1, "type": "content", "messageId": "m", "revision": 1,
                       "mode": "replace", "status": "complete", "markdown": "damn"}).encode() + b"\n"
    # When a listed word arrives, then the notice goes out and the log says why.
    output = drive(flow, wire)
    assert BLOCKED_TEXT.encode() in output and b"damn" not in output
    assert noted == [{"kind": "block", "uid": 1000,
                      "url": "https://chatgpt.com/unauth-mweb/conversation/updates",
                      "why": "ai:language",
                      "detail": "a word on the language list (as written), near character 1"}]


def anthropic_json(addon: AIFilter, content: list) -> http.HTTPFlow:
    flow = flow_for("https://api.anthropic.com/v1/messages", body=json.dumps(
        {"type": "message", "id": "m", "content": content}).encode(), **{"content-type": "application/json"})
    addon.responseheaders(flow)
    assert flow.response.stream is False
    addon.response(flow)
    return flow


def test_a_whole_refused_answer_is_an_error_a_tool_does_not_ask_for_again() -> None:
    # Given an answer sent as one document, on an account that blocks bad language.
    addon = AIFilter(Owner(language="block"))
    flow = anthropic_json(addon, [{"type": "text", "text": "oh damn"}])
    assert flow.response.status_code == 400 and flow.response.headers["x-should-retry"] == "false"
    error = json.loads(flow.response.content)["error"]
    assert error["message"].startswith(BLOCKED_TEXT) and "near character 4" in error["message"]
    assert "damn" not in flow.response.text
    assert flow.response.headers["content-length"] == str(len(flow.response.content))
    # And one that passes is an ordinary answer.
    good = anthropic_json(addon, [{"type": "text", "text": "oh well"}])
    assert good.response.status_code == 200 and json.loads(good.response.content)["content"][0]["text"] == "oh well"


def test_a_refused_reply_ends_as_an_answer_that_tells_the_assistant_why() -> None:
    # Given a reply that runs over the content level in its second block.
    def event(data: dict) -> bytes:
        return f"event: {data['type']}\ndata: {json.dumps(data)}\n\n".encode()

    def block(index: int, text: str) -> bytes:
        return (event({"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": ""}})
                + event({"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": text}})
                + event({"type": "content_block_stop", "index": index}))
    wire = (event({"type": "message_start", "message": {"id": "m", "role": "assistant", "content": []}})
            + block(0, "A fine start.") + block(1, "restricted content") + block(2, "after"))
    # However the bytes are cut, what was checked arrives and the message ends properly.
    for size in (len(wire), 40):
        flow = flow_for("https://api.anthropic.com/v1/messages", **{"content-type": "text/event-stream"})
        AIFilter(Owner()).responseheaders(flow)
        sent = drive(flow, *(wire[i:i + size] for i in range(0, len(wire), size))).decode()
        events = [json.loads(line[6:]) for line in sent.splitlines() if line.startswith("data: ")]
        text = "".join(e["delta"].get("text", "") for e in events if e["type"] == "content_block_delta")
        assert text.startswith("A fine start.") and "restricted content" not in sent and "after" not in text
        assert "withheld by this account's content filter" in text and "content level" in text
        opened = [e["index"] for e in events if e["type"] == "content_block_start"]
        assert opened == [e["index"] for e in events if e["type"] == "content_block_stop"] == [0, 1]
        assert [e["type"] for e in events[-2:]] == ["message_delta", "message_stop"]
        assert events[-2]["delta"]["stop_reason"] == "end_turn"


def test_a_refused_chat_completion_ends_with_the_reason_too() -> None:
    flow = flow_for("https://api.openai.com/v1/chat/completions", **{"content-type": "text/event-stream"})
    AIFilter(Owner()).responseheaders(flow)
    chunk = {"id": "c", "choices": [{"index": 0, "delta": {"content": "restricted content"}, "finish_reason": "stop"}]}
    sent = drive(flow, b"data: " + json.dumps(chunk).encode() + b"\n\n", b"data: [DONE]\n\n").decode()
    last = json.loads(sent.splitlines()[0][6:])["choices"][0]
    assert last["finish_reason"] == "stop" and "content level" in last["delta"]["content"]
    assert sent.rstrip().endswith("data: [DONE]") and "restricted content" not in sent


def test_a_refused_call_is_logged_once_and_the_answer_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    noted: list[dict] = []
    monkeypatch.setattr(ai_proxy.activity, "record", lambda writer, kind, uid, **fields: noted.append(fields))
    call = {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "echo damn"}}
    flow = anthropic_json(AIFilter(Owner()), [call, call | {"id": "u"}])
    assert flow.response.status_code == 200 and "damn" not in flow.response.text
    assert [n["why"] for n in noted] == ["ai-call:language"]
    assert noted[0]["detail"] == "a word on the language list (as written) in command, near character 6"


def test_the_coding_setting_reaches_apis_but_not_chat_pages() -> None:
    owner = Owner()
    owner.policy.filter_ai_tools_for = lambda uid: False
    addon = AIFilter(owner)
    for url, checked in (("https://api.anthropic.com/v1/messages", False),
                         ("https://chatgpt.com/backend-api/codex/responses", False),
                         ("https://chatgpt.com/backend-api/f/conversation", True),
                         ("https://claude.ai/api/organizations/o/chat_conversations/c", True),
                         ("https://chat.example.org/api/answer", True)):
        assert addon._filters(1000, flow_for(url)).check_calls is checked, url


def test_ai_opt_out_is_per_account_and_leaves_headers_alone():
    owner = Owner()
    owner.policy.filter_ai_for = lambda uid: uid != 1000
    addon = AIFilter(owner)
    for uid in (1000, 1001):
        flow = flow_for("https://api.anthropic.com/v1/messages", uid=uid,
                        **{"content-type": "text/event-stream"})
        response = flow.response
        flow.response = None
        flow.request.headers["accept-encoding"] = "gzip"
        addon.request(flow)
        flow.response = response
        addon.responseheaders(flow)
        assert callable(response.stream) == (uid == 1001)
        assert ("x-kosheros" in response.headers) == (uid == 1001)
        if uid == 1000:
            assert flow.request.headers["accept-encoding"] == "gzip"
