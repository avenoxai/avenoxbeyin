"""The global Esc hook of beyin_v3_yakala's popup: which key presses it takes and which it passes on (#384).

Synthetic input and Win32 call models only.
"""
import unittest

from v3_yakala_window_helpers import escape_guard

class EscapeHookTest(unittest.TestCase):
    def test_modified_escape_passes_without_dismissing(self):
        combos = [(0x11, 0x10), (0x11,), (0x12,), (0xA2,), (0xA3,), (0xA0,), (0xA1,), (0x5B,), (0x5C,)]
        for keys in combos:
            with self.subTest(keys=keys), escape_guard() as (key, root, dismiss, user):
                for vk in keys:
                    self.assertEqual(key(vk, 0x104 if vk == 0x12 else 0x100), 73)
                self.assertEqual(key(0x1B), 73)
                root.after.call_args.args[1]()
                dismiss.assert_not_called()
                self.assertEqual(user.GetAsyncKeyState.call_count, 8, 'no asynchronous polling in the callback')

    def test_releasing_one_of_two_control_keys_keeps_escape_modified(self):
        with escape_guard() as (key, root, dismiss, _user):
            key(0xA2)
            key(0xA3)
            key(0xA2, 0x101)
            self.assertEqual(key(0x1B), 73)
            key(0xA3, 0x101)
            self.assertEqual(key(0x1B), 1)
            root.after.call_args.args[1]()
            dismiss.assert_called_once()

    def test_modifier_held_before_hook_is_respected_until_release(self):
        for vk in (0xA0, 0xA2, 0xA3, 0xA4, 0x5B):
            with self.subTest(vk=vk), escape_guard(held=(vk,)) as (key, root, dismiss, _user):
                self.assertEqual(key(0x1B), 73)
                key(vk, 0x105 if vk == 0xA4 else 0x101)
                self.assertEqual(key(0x1B), 1)
                root.after.call_args.args[1]()
                dismiss.assert_called_once()

    def test_alt_context_key_up_other_keys_and_negative_codes_are_passed(self):
        with escape_guard() as (key, root, dismiss, _user):
            self.assertEqual(key(0x1B, 0x104, flags=0x20), 73)
            self.assertEqual(key(0x1B, 0x101, flags=0x80), 73)
            self.assertEqual(key(0x1B, code=-1), 73)
            self.assertEqual(key(0x41), 73)
            root.after.call_args.args[1]()
            dismiss.assert_not_called()

    def test_plain_escape_dismisses_once_and_only_the_source_window_loses_the_key(self):
        for name, foreground, answer, dismissed in (('source page', 42, 1, 1), ('another window', 777, 73, 1),
                                                    ('the popup: Tk handles it', 99, 73, 0)):
            with self.subTest(name), escape_guard(foreground=foreground) as (key, root, dismiss, user):
                self.assertEqual(key(0x1B), answer)
                check = root.after.call_args.args[1]
                check()
                check()
                self.assertEqual(dismiss.call_args_list, [()] * dismissed)
            user.UnhookWindowsHookEx.assert_called_once_with(100)


if __name__ == '__main__':
    unittest.main()
