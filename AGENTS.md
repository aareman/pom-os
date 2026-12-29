# Working on POM OS

Read [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow and
[docs/contributing.md](docs/contributing.md) for the full guide.

## Discussing sensitive material

This project filters material that its users do not want to encounter.
Keep explanations clear and appropriate without repeating that material.
Apply this guidance to conversation replies, progress updates, commit and
pull-request descriptions, issue comments, documentation, and UI text.

- Describe the category, behavior, and result in neutral terms. For example,
  say "a restricted term was missed" or "the page exceeded the account's
  content threshold" rather than quoting the term or passage.
- Be precise about what failed, what changed, and how it was verified.
  Avoid vague substitutes that leave the reader guessing about the work.
- Use neutral examples when they demonstrate the same behavior. Do not
  reproduce sensitive passages, search queries, site names, or images in
  explanations, screenshots, or test-output excerpts.
- When exact data is needed to diagnose or test a filter, keep it in the
  relevant data or test fixture. Refer to the file, test name, or line in
  the explanation instead of copying the sensitive content into it.
- Preserve accurate filter data and meaningful test coverage. This writing
  guidance does not call for weakening detection, changing identifiers, or
  replacing necessary regression inputs with examples that miss the bug.

Use plain, complete sentences. Explain the outcome in language a parent
can understand, with technical details where they help verify the result.

## Debugging on a POM OS machine

There is no sudo or root on a POM OS machine, so `journalctl -u ...`,
`coredumpctl` and `run0` will not show the filter's logs. Use the
read-only commands kosherd provides to an account in `kosher-admin`:

```sh
kosherctl log -n 2000            # recent journal of kosher-mitm, kosherd and kosher-dns
kosherctl log -n 2000 -g Watchdog  # matching lines among the last 2000 (default 200)
kosherctl system health          # each failed system service and its last lines
```

`kosherctl log` includes systemd's own messages about these units: restarts,
watchdog timeouts, and the stack trace systemd-coredump prints when one
of them dumps core. When browsing stalls for everyone and then recovers,
look for `Watchdog timeout` on `kosher-mitm`. The stack of the main thread
in the core dump shows where the filter's event loop was stuck.

Pages pass through the filter's single event loop, so any slow work on a
page (for example, a regular expression that backtracks over the whole
page) stops every page for every account. Keep per-page work linear in
the page size, and add a timing regression test for the input that was
slow.
