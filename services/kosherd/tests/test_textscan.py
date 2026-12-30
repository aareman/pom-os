"""Pages' words are read in worker processes, off the filter's event loop.

The lists here are made-up words, so the tests show the plumbing (the
same answers in a worker as inline, a deadline, a stuck worker replaced)
without any real list entry.
"""

import asyncio
import time

import pytest

from kosherd import content as content_mod
from kosherd import language as language_mod
from kosherd import textscan

TOP = list(content_mod.SEVERITY)[-1]


def _lists():
    scorer = content_mod.Scorer({"zorblat": (TOP, 30)})
    wordlist = language_mod.Wordlist({"fizzwop": "kind"})
    return scorer, wordlist


PAGE = "<html><head><title>Notes</title></head><body><p>a zorblat here</p></body></html>"
WORDY = "<html><body><p>what a fizzwop day</p></body></html>"


def _scanner(**kw):
    scorer, wordlist = _lists()
    return textscan.TextScanner(scorer, wordlist, inline=False, **kw)


def test_a_worker_reads_a_page_as_the_filter_would():
    scanner = _scanner()
    try:
        scan = asyncio.run(scanner.scan_page(PAGE, "substitute", True, 200_000))
        inline = textscan.scan_page(*_lists(), PAGE, "substitute", True, 200_000)
        assert scan == inline
        assert scan.verdict is not None
    finally:
        scanner.close()


def test_a_worker_cleans_listed_words_and_block_mode_stops_early():
    scanner = _scanner()
    try:
        cleaned = asyncio.run(scanner.scan_page(WORDY, "substitute", False, 200_000))
        assert cleaned.language and cleaned.count == 1
        assert "kind day" in cleaned.cleaned and cleaned.verdict is None
        blocked = asyncio.run(scanner.scan_page(WORDY, "block", True, 200_000))
        assert blocked.language and blocked.cleaned is None and blocked.verdict is None
    finally:
        scanner.close()


def test_the_loop_keeps_running_while_a_page_is_read():
    # The scan itself is made slow; the loop must still get its turns.
    scanner = _scanner()
    gaps = []

    async def main():
        async def ticker():
            last = time.perf_counter()
            while True:
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now

        tick = asyncio.create_task(ticker())
        await scanner.scan_page("<title>x " * 22_000 + PAGE * 200, "off", True, 2_000_000)
        tick.cancel()

    try:
        asyncio.run(main())
    finally:
        scanner.close()
    assert gaps and max(gaps) < 0.5


def test_starting_the_workers_does_not_hold_the_loop(monkeypatch):
    # Starting one waits for the new process to read the lists, which on
    # the loop stopped every page: made slow here, whatever the machine.
    class SlowExecutor(textscan.ProcessPoolExecutor):
        def submit(self, fn, *args):
            if fn is textscan._ping:
                time.sleep(0.6)
            return super().submit(fn, *args)

    monkeypatch.setattr(textscan, "ProcessPoolExecutor", SlowExecutor)
    scanner = _scanner()
    gaps = []

    async def main():
        async def ticker():
            last = time.perf_counter()
            while True:
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now

        tick = asyncio.create_task(ticker())
        await asyncio.sleep(0.05)
        scanner.start()
        scan = await scanner.scan_page(PAGE, "off", True, 200_000)
        tick.cancel()
        return scan

    try:
        assert asyncio.run(main()).verdict is not None
    finally:
        scanner.close()
    assert max(gaps) < 0.5


def test_closing_while_the_workers_start_leaves_none_behind():
    scanner = _scanner()
    scanner.start()
    pool = scanner._pool
    scanner.close()
    with pytest.raises(textscan.ScanFailed):
        pool.ready.result(timeout=30)
    assert not any(p.is_alive() for p in (pool._executor._processes or {}).values())


def _sleep_forever(*_args):
    time.sleep(60)


def test_a_stuck_scan_times_out_and_the_next_one_gets_a_fresh_worker():
    scanner = _scanner(timeout=1.0, workers=1)
    try:
        with pytest.raises(textscan.ScanTimeout):
            asyncio.run(scanner._run(_sleep_forever, None, "x"))
        started = time.perf_counter()
        scan = asyncio.run(scanner.scan_page(PAGE, "off", True, 200_000))
        assert scan == textscan.scan_page(*_lists(), PAGE, "off", True, 200_000)
        assert time.perf_counter() - started < 30
    finally:
        scanner.close()


def test_pages_waiting_behind_stuck_ones_are_still_read():
    # They were cancelled along with the stuck workers, and CancelledError
    # is no Exception: such a page was neither retried nor refused.
    scanner = _scanner(timeout=3.0)

    async def main():
        await scanner.scan_page(PAGE, "off", True, 200_000)   # the workers are up
        stuck = [asyncio.create_task(scanner._run(_sleep_forever, None)) for _ in range(2)]
        await asyncio.sleep(1.5)
        waiting = [asyncio.create_task(scanner.scan_page(PAGE, "off", True, 200_000))
                   for _ in range(8)]
        return (await asyncio.gather(*stuck, return_exceptions=True),
                await asyncio.gather(*waiting, return_exceptions=True))

    try:
        stuck, waiting = asyncio.run(main())
    finally:
        scanner.close()
    assert all(isinstance(error, textscan.ScanTimeout) for error in stuck)
    assert waiting == [textscan.scan_page(*_lists(), PAGE, "off", True, 200_000)] * 8


def _die(*_args):
    import os
    os._exit(1)


def test_a_worker_that_keeps_dying_is_reported_as_a_failed_scan():
    scanner = _scanner(workers=1)
    try:
        with pytest.raises(textscan.ScanFailed):
            asyncio.run(scanner._run(_die, None))
        assert asyncio.run(scanner.scan_page(PAGE, "off", True, 200_000)).verdict
    finally:
        scanner.close()
