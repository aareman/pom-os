"""The setup wizard's password prompt on a real terminal."""

import io
import os
import pty
import sys
import termios

from kosherd.cli import _Console


def test_echo_is_off_before_the_password_is_asked_for(monkeypatch):
    # What is typed the moment the prompt appears must not show on screen.
    master, slave = pty.openpty()

    class Screen(io.StringIO):
        echo_at_prompt = None

        def write(self, text):
            if "Password" in text:
                self.echo_at_prompt = bool(termios.tcgetattr(slave)[3] & termios.ECHO)
                os.write(master, b"swordfish\n")
            return super().write(text)

    screen = Screen()
    try:
        with os.fdopen(os.dup(slave)) as stdin:
            monkeypatch.setattr(sys, "stdin", stdin)
            monkeypatch.setattr(sys, "stdout", screen)
            answer = _Console.ask_secret(_Console.__new__(_Console), "Password: ")
        assert answer == "swordfish"
        assert screen.echo_at_prompt is False
        assert termios.tcgetattr(slave)[3] & termios.ECHO, "echo comes back afterwards"
    finally:
        os.close(master)
        os.close(slave)
