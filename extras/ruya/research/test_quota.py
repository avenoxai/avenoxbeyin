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
