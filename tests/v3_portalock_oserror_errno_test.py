"""Ensure _portalock._try_acquire re-raises non-contention OSError immediately."""
import errno
import io
from pathlib import Path
import sys
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import _portalock  # noqa: E402


class PortalockErrorHandlingTest(unittest.TestCase):
    def _mock_lock_error(self, err):
        if sys.platform == 'win32':
            return mock.patch.object(_portalock.msvcrt, 'locking', side_effect=OSError(err, 'boom'))
        return mock.patch.object(_portalock.fcntl, 'flock', side_effect=OSError(err, 'boom'))

    def test_non_contention_oserror_is_reraised_immediately(self):
        handle = io.BytesIO(b'x')
        handle.fileno = lambda: 3  # type: ignore[method-assign]
        with self._mock_lock_error(errno.EBADF):
            with self.assertRaises(OSError) as ctx:
                _portalock.acquire(handle, blocking=False)
        self.assertEqual(ctx.exception.errno, errno.EBADF)

    def test_blocking_acquire_does_not_hang_on_einval(self):
        handle = io.BytesIO(b'x')
        handle.fileno = lambda: 3  # type: ignore[method-assign]
        with mock.patch.object(_portalock, 'BLOCKING_TIMEOUT_SECONDS', 0.05):
            with self._mock_lock_error(errno.EINVAL):
                with mock.patch.object(_portalock.time, 'sleep') as sleep:
                    with self.assertRaises(OSError) as ctx:
                        _portalock.acquire(handle, blocking=True)
        self.assertEqual(ctx.exception.errno, errno.EINVAL)
        sleep.assert_not_called()

    def test_contention_errnos_still_return_false_when_nonblocking(self):
        for err in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            with self.subTest(errno=err):
                handle = io.BytesIO(b'x')
                handle.fileno = lambda: 3  # type: ignore[method-assign]
                with self._mock_lock_error(err):
                    self.assertFalse(_portalock.acquire(handle, blocking=False))


if __name__ == '__main__':
    unittest.main()
