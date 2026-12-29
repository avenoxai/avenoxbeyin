"""Only synthetic quota responses. Never start the CLI."""
import unittest
from unittest.mock import patch

import modelio


def window(used=20, minutes=10080, reset=2000):
    return dict(windowDurationMins=minutes, usedPercent=used, resetsAt=reset)


def limits(primary, secondary=None):
    return dict(rateLimits=dict(primary=primary, secondary=secondary, rateLimitReachedType=None))


class Quota(unittest.TestCase):
    def setUp(self):
        self.read = self.enterContext(patch.object(modelio, "_limits"))
        self.enterContext(patch.object(modelio.time, "time", return_value=1000))

    def test_malformed_window_cannot_appear_unused(self):
        for item in (window(False), window(True), window(reset=float("nan")),
                     window(reset=float("inf")), {}, False):
            with self.subTest(item=item):
                self.read.return_value = limits(window(), item)
                with self.assertRaisesRegex(RuntimeError, "kotası bilinmiyor"):
                    modelio.remaining()

    def test_weekly_window_and_most_used_window(self):
        for primary, secondary, expected in (
            (window(0), None, 100),
            (None, window(100), 0),
            (window(75.5, 300), window(54), 24.5),
            (window(54), window(10, 300), 46),
        ):
            with self.subTest(primary=primary, secondary=secondary):
                self.read.return_value = limits(primary, secondary)
                self.assertEqual(modelio.remaining(), expected)

    def test_unavailable_and_blocked_are_distinct(self):
        for item in (window(reset=1000), window(minutes=300), window(101), window(-1), None):
            with self.subTest(item=item):
                self.read.return_value = limits(item)
                with self.assertRaisesRegex(RuntimeError, "kotası bilinmiyor"):
                    modelio.remaining()

        self.read.return_value = dict(limits(None), ordinaryUsageAllowed=False)
        self.assertIsNone(modelio.remaining())
        blocked = limits(None)
        blocked["rateLimits"]["rateLimitReachedType"] = "limit"
        self.read.return_value = blocked
        self.assertIsNone(modelio.remaining())
