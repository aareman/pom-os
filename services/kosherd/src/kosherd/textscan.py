"""Reading a page's words, in a process of its own.

The web filter (kosher-mitm) runs every connection of every filtered
account on ONE event loop. Reading a page's words — its visible text, the
word list, the content scorer — is regular-expression work, and Python's
`re` holds the interpreter lock for the whole of a search: a thread does
not help, the loop gets no turn until the search ends. One page whose
text made a pattern slow stopped every page on the machine until the
watchdog killed the filter (2026-12-29).

So the words are read here, in worker processes, and the loop only waits
for the answer. A scan that takes too long is abandoned: its worker is
killed and replaced, and the filter refuses the page rather than let it
through unread.

The workers are handed the filter's own Scorer and Wordlist when they
start (both pickle, compiled patterns and all), so they judge by exactly
the lists the filter loaded.
"""

from __future__ import annotations

import asyncio
import logging
import multiprocessing
import os
import threading
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass

from . import content as content_mod
from . import language as language_mod

log = logging.getLogger("kosher-textscan")

# Far above what a page costs (well under a second for the largest page
# the filter reads) and far below the watchdog's 90 seconds.
TIMEOUT_S = 10.0
# For a worker to start and take in the lists: 2.6 s measured, more while
# the machine is still booting.
START_TIMEOUT_S = 45.0
WORKERS = 2
# Set by the tests: the same work, in this process, with no pool to start.
INLINE_ENV = "KOSHER_PAGE_SCAN_INLINE"


class ScanFailed(Exception):
    """The words could not be read; the page was not judged."""


class ScanTimeout(ScanFailed):
    """The words could not be read in time."""


@dataclass(frozen=True)
class PageScan:
    """What reading one page found.

    `language` — a listed word is on the page. `cleaned` — the page with
    those words replaced, when any were (None otherwise), and `count` how
    many. `verdict` — the content scorer's reading of the page as it will
    be shown, when a score was asked for.
    """
    language: bool = False
    cleaned: str | None = None
    count: int = 0
    verdict: content_mod.Verdict | None = None


# ---- the work itself: plain functions, run in a worker or inline -----------

_scorer: content_mod.Scorer | None = None
_wordlist: language_mod.Wordlist | None = None


def _init(scorer, wordlist) -> None:
    global _scorer, _wordlist
    _scorer, _wordlist = scorer, wordlist


def scan_page(scorer, wordlist, body: str, language_filter: str, score: bool,
              limit: int) -> PageScan:
    """Read one page: the language check (and clean), then the score."""
    text = content_mod.visible_text(body[:limit])
    language, cleaned, count = False, None, 0
    if language_filter != "off" and wordlist.contains_any(text):
        language = True
        if language_filter == "block":
            return PageScan(language=True)
        result, count = language_mod.clean_html(body, wordlist)
        if count:
            cleaned = result
        # The page has been rewritten; score the cleaned copy.
        text = content_mod.visible_text(result[:limit])
    verdict = scorer.score(text) if score else None
    return PageScan(language, cleaned, count, verdict)


def score_text(scorer, text: str) -> content_mod.Verdict:
    return scorer.score(text)


def has_listed_word(wordlist, text: str) -> bool:
    return wordlist.contains_any(text)


def _ping() -> None:
    """Nothing: answered once a worker has started."""


def _scan_page_in_worker(body, language_filter, score, limit):
    return scan_page(_scorer, _wordlist, body, language_filter, score, limit)


def _score_text_in_worker(text):
    return score_text(_scorer, text)


def _has_listed_word_in_worker(text):
    return has_listed_word(_wordlist, text)


# ---- the pool ----------------------------------------------------------------

class _Pool:
    """One set of worker processes, started from a thread of its own.

    Starting a worker writes it the lists, a few hundred kilobytes through
    a pipe, and that waits until the new process has loaded this program
    and begins to read: 0.7 s on a fast desktop and about 2 s on a slow
    one. On the filter's event loop that stopped every page, at the start
    and again each time a stuck worker was replaced.
    """

    def __init__(self, scorer, wordlist, workers: int):
        # The executor, once every worker has been started and one answers.
        # Not before: a submit waits for any other submit still starting one.
        self.ready: Future = Future()
        self._executor: ProcessPoolExecutor | None = None
        self._killed = False
        self._lock = threading.Lock()
        threading.Thread(target=self._start, args=(scorer, wordlist, workers),
                         name="page-readers", daemon=True).start()

    def _start(self, scorer, wordlist, workers: int) -> None:
        try:
            # spawn, not fork: the filter has threads of its own (the
            # picture detector's), and a forked child of a threaded
            # process can inherit a lock some other thread was holding.
            executor = ProcessPoolExecutor(
                max_workers=workers,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_init, initargs=(scorer, wordlist))
            # Each waiting call starts one worker, up to the limit.
            first = [executor.submit(_ping) for _ in range(workers)][0]
            with self._lock:
                self._executor = executor
                killed = self._killed
            if killed:
                self._stop(executor)
            first.result()
            self.ready.set_result(executor)
        except BaseException as error:  # noqa: BLE001 - whoever waits is told
            self.ready.set_exception(ScanFailed(f"the page readers did not start: {error!r}"))

    def kill(self) -> None:
        """Stop the workers, now or as soon as they have been started."""
        with self._lock:
            self._killed = True
            executor = self._executor
        if executor is not None:
            self._stop(executor)

    @staticmethod
    def _stop(executor: ProcessPoolExecutor) -> None:
        for process in list((getattr(executor, "_processes", None) or {}).values()):
            try:
                process.kill()
            except Exception:  # noqa: BLE001 - already gone
                pass
        # Not cancel_futures: a cancelled scan raises CancelledError, which is
        # no Exception, so _run would neither retry nor refuse the page. Left
        # alone, the scans still waiting fail as a broken pool and are retried.
        executor.shutdown(wait=False)


class TextScanner:
    """Runs the reading above in worker processes, with a deadline.

    Started on first use, from the lists the filter holds at that moment.
    """

    def __init__(self, scorer, wordlist, *, workers: int = WORKERS,
                 timeout: float = TIMEOUT_S, inline: bool | None = None):
        self.scorer = scorer
        self.wordlist = wordlist
        self.workers = workers
        self.timeout = timeout
        self.inline = os.environ.get(INLINE_ENV) == "1" if inline is None else inline
        self._pool: _Pool | None = None

    def _ensure_pool(self) -> _Pool:
        if self._pool is None:
            self._pool = _Pool(self.scorer, self.wordlist, self.workers)
        return self._pool

    def _discard_pool(self) -> None:
        """Kill the workers (one of them is stuck) and forget the pool;
        the next scan starts a fresh one."""
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.kill()

    def start(self) -> None:
        """Start the workers now, so the first page does not wait for them."""
        if not self.inline:
            self._ensure_pool()

    async def _run(self, fn, inline_fn, *args):
        """The answer from a worker, or ScanFailed: never an exception the
        filter does not expect, because mitmproxy delivers a page whose
        hook raised, and that page would be shown unread."""
        if self.inline:
            return inline_fn(*args)
        for attempt in (1, 2):
            pool = None
            try:
                pool = self._ensure_pool()
                # Starting takes seconds and is not the page's fault, so
                # it has a deadline of its own. shield: one page giving up
                # must not cancel the start the others wait for.
                executor = await asyncio.wait_for(
                    asyncio.shield(asyncio.wrap_future(pool.ready)), START_TIMEOUT_S)
                return await asyncio.wait_for(
                    asyncio.wrap_future(executor.submit(fn, *args)), self.timeout)
            except asyncio.TimeoutError:
                log.warning("a page could not be read in time; the page readers "
                            "were replaced and the page refused")
                if self._pool is pool:
                    self._discard_pool()
                raise ScanTimeout() from None
            except Exception as error:  # noqa: BLE001 - see above
                # Often another scan's timeout killed the workers under
                # this one: once more, on a fresh pool.
                if self._pool is pool:
                    self._discard_pool()
                if attempt == 2:
                    log.exception("a page could not be read and was refused")
                    raise ScanFailed() from error
        raise AssertionError("unreachable")

    async def scan_page(self, body: str, language_filter: str, score: bool,
                        limit: int) -> PageScan:
        return await self._run(
            _scan_page_in_worker,
            lambda *a: scan_page(self.scorer, self.wordlist, *a),
            body, language_filter, score, limit)

    async def score_text(self, text: str) -> content_mod.Verdict:
        return await self._run(_score_text_in_worker,
                               lambda t: score_text(self.scorer, t), text)

    async def has_listed_word(self, text: str) -> bool:
        return await self._run(_has_listed_word_in_worker,
                               lambda t: has_listed_word(self.wordlist, t), text)

    def close(self) -> None:
        self._discard_pool()
