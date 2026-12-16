from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch
from tempfile import TemporaryDirectory
import trial,engine,unittest
class TransportGate(unittest.TestCase):
    def test_separate_thread_stop_expiry_missing(self):
        with TemporaryDirectory() as d,ThreadPoolExecutor(1) as pool:
            h=Path(d).resolve()
            def ok():return pool.submit(engine.remote_active).result(timeout=8)
            with patch.object(engine.settings,'allowed',return_value=True),patch.object(engine,'HOME',h),patch.object(engine,'gate',lambda c:trial.gate(c,h)):
                self.assertFalse(ok())
                trial.init(h)
                with closing(trial.db(h)) as c:
                    w=trial.begin(c,h)
                    self.assertTrue(ok())
                    with patch('trial.time.time',return_value=w['end']):
                        self.assertFalse(ok())
                    (h/'DUR').touch()
                    self.assertFalse(ok())
if __name__=='__main__':unittest.main()
