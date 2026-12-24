"""Module-level patterns that compile on first use.

Python compiles every `re.compile` of a module while it imports it. A hook process is new for every
prompt; it imports some 90 such patterns and uses fewer than ten.
"""
import re


class _Later:
    def __init__(self, pattern, flags):
        self._source = pattern, flags

    def __getattr__(self, name):  # only for what this object does not have yet
        if name.startswith('__'):
            raise AttributeError(name)
        value = getattr(re.compile(*self._source), name)
        setattr(self, name, value)  # later calls go straight to the compiled pattern's method
        return value


def later(pattern, flags=0):
    """re.compile(pattern, flags) for a module-level constant: same methods and attributes."""
    return _Later(pattern, flags)
