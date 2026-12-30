# AI answers

AI sites and tools write their answers as they are generated: ChatGPT and
Claude into the page, Claude Code and Codex from the companies' APIs, and a
thousand smaller sites in formats of their own. On a filtered account, the
inspection proxy reads those answers the way it reads a page, and the
account's language filter and content level apply to them. **Filter AI answers** is on by default.

To pause inspection for one person, open **Admin → Family → account → Pictures**
and turn off **Filter AI answers**. Guardian approval applies as usual.
This skips inspection of AI replies, including pictures inside those replies.
Website access, searches and ordinary page and media filters keep their settings.
Reconnect the tool to start a fresh stream. Turn the switch back on when done.
From a terminal, use `kosherctl ai-filter UID off` and `kosherctl ai-filter UID on`,
replacing `UID` with the account's numeric ID.

The site has to be reachable first. An account whose categories or rules
block a site never gets this far.

## How it finds an answer

There are more AI sites than anyone can list, so the proxy does not go by a
list alone. It reads, on any host:

- **Any streamed text.** An answer that arrives as it is generated comes as
  an event stream or as JSON one line at a time. Every such reply on a
  filtered account is read, whatever the host.
- **The reply to anything that looks like an AI call.** A request whose body
  names a model and carries messages, input, contents or a prompt is a call
  to a chat model, whatever the host. Its reply is read even when it is not
  streamed.

What it finds inside is handled by shape, not by site:

- **Four API shapes get the full treatment:** Anthropic Messages (Claude
  Code, the Claude apps), OpenAI Responses (Codex, and the ChatGPT backend
  it talks to), OpenAI Chat Completions (copied by xAI, Mistral, DeepSeek,
  Groq, OpenRouter, Together, Perplexity, Fireworks, Cerebras and most
  self-hosted gateways) and Gemini. Text is checked piece by piece against
  everything that came before it, with the last part held back until more
  arrives, so a word split between two pieces is still caught.
- **ChatGPT's own page stream** gets the same, with its rendered copy and
  final HTML copy checked too.
- **Any other shape** gets the general treatment: every string that reads as
  prose (it has words with spaces between them, or is a word on the list)
  gets the language filter, and the prose of the whole stream is scored
  together. Identifiers, tokens and URLs are left alone. A word split
  between two events of an unknown shape is not caught; that is the price of
  not knowing the shape.

On the sites and APIs the proxy knows, a reply it cannot read is refused.
On a host it does not know, a reply it cannot read is left alone, so a
notification stream on some unrelated site keeps working.

## What happens to an answer

- Visible replies follow the account's **Bad language** setting. Choose
  replacement to keep reading with milder words. Block mode can refuse a reply.
- Recognized reasoning is separate from the answer. Anthropic thinking,
  redacted blocks, encrypted reasoning and thought signatures pass through
  unchanged. A tool that displays those fields may show unfiltered words.
  In supported unsigned summaries, either active language setting replaces
  listed words without refusing the answer. This distinction also applies
  when a coding tool such as OpenCode reads the filter's own tests.
- An answer that reads as the account's content level is not shown. On
  ChatGPT the page gets a short notice in its place: *This answer was not
  shown. It did not pass the filter set for this account.* A program that
  streams from an API (Claude Code, OpenCode) gets what had already passed,
  then a note in the answer itself saying what was found and roughly where,
  without repeating it. The note stays in the conversation, so the
  assistant can change course when the person carries on. Elsewhere,
  including Codex, the stream ends with an error that gives the reason.
  The activity log records it either way.
- A picture carried inside an answer follows the account's picture level:
  hidden when the level is "all", otherwise judged by the same detector as a
  picture on a page.
- When an assistant calls a tool (writes a file, runs a command), the
  call is held until it is complete and checked whole. It is never
  rewritten, because a changed word in a program is a changed program. A
  call that would need a change is refused instead, and only that call: the
  rest of the answer goes on. In its place the tool receives a call to a
  tool that does not exist, so nothing can run, with a note saying which
  argument was refused and roughly where, but not the word. The assistant
  sees an ordinary error and can try again in other words.
- A call the AI company has already run itself, such as its own web search,
  cannot be taken back. One of those that fails still refuses the answer.
- Everything else goes through untouched: scripts, sign-in, anti-bot
  handshakes, uploads, settings. A refusal never forwards what it refused.

## When it gets in the way of writing code

Source code can hold a listed word for good reasons: a word list, a test, a
library's own spelling. **Admin → Family → account → Check what AI coding
tools write** turns off the check on the words in tool calls for one
account. Guardian approval applies as usual. From a terminal, use
`kosherctl ai-tools UID off`.

It is on by default, and turning it off changes only this:

- It applies to programs that call an AI company's API, such as Claude Code
  and Codex. On a chat page, what a tool call holds is shown to the person,
  so it is always checked there.
- Replies are still filtered, and so are pictures inside a tool call.
- An assistant can then write a listed word into a file, and the person can
  open that file. Leave it on for anyone who should not have that.

The activity log says what each refusal was: whether it was an answer or a
tool call, which argument, the position, and whether the word was written
out, disguised or split by a space. It never holds the word. Read it in
Admin or with `kosherctl activity`.

## Limits

- Watched working through the proxy in October 2026: ChatGPT in the browser
  (signed out), Claude Code, Codex. The other shapes and hosts follow their
  published formats and public captures and have not been watched live.
- Text already shown cannot be taken back. A long answer that only earns its
  verdict near the end is cut off from that point.
- The word list and the content terms are the ones used for pages, with the
  same reach and the same misses. This is not a model judging meaning.
- A site that streams its answers over a WebSocket, or over a format that is
  not text (Grok uses gRPC), is read only where the proxy knows the site.
  A program that pins its own certificate, or does not trust the machine's
  certificate authority, cannot be read; that traffic fails rather than
  passing. Claude Code and Codex trust it through the environment the image
  sets (see [what works](supported.md)).
