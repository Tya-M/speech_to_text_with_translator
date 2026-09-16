"""Регрессионные тесты ввода текста под курсором."""

import unittest
from unittest.mock import Mock, call, patch

from input_injection.cursor_typer import CursorTyper


class TestCursorTyper(unittest.TestCase):
    @patch("input_injection.cursor_typer.Quartz")
    def test_paste_shortcut_uses_physical_keycodes(self, quartz):
        """⌘V не должен зависеть от активной русской раскладки."""
        quartz.kCGEventFlagMaskCommand = 0x100000
        events = [Mock(), Mock(), Mock(), Mock()]
        quartz.CGEventCreateKeyboardEvent.side_effect = events

        CursorTyper._post_paste_shortcut()

        self.assertEqual(
            quartz.CGEventCreateKeyboardEvent.call_args_list,
            [
                call(None, CursorTyper.COMMAND_KEYCODE, True),
                call(None, CursorTyper.PASTE_KEYCODE, True),
                call(None, CursorTyper.PASTE_KEYCODE, False),
                call(None, CursorTyper.COMMAND_KEYCODE, False),
            ],
        )
        self.assertEqual(
            [call.args for call in quartz.CGEventSetFlags.call_args_list],
            [
                (events[0], quartz.kCGEventFlagMaskCommand),
                (events[1], quartz.kCGEventFlagMaskCommand),
                (events[2], quartz.kCGEventFlagMaskCommand),
                (events[3], 0),
            ],
        )


if __name__ == "__main__":
    unittest.main()
