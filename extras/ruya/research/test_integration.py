from contextlib import closing
from pathlib import Path
import itertools,unittest,tempfile,sqlite3,json
import trial,engine,research,modelio
from unittest.mock import patch
class Boundary(unittest.TestCase):
    def test_opt_in_keeps_first_report_bounded(self):
        from evaluate import evaluate
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder).resolve()
            trial.init(home)
            start=1797423500
            with closing(trial.db(home)) as c:
                trial.begin(c,home,now=start,continuous=True)
                for i in (0,1,2,3,4,9):
                    stamp=start+i*172800
                    self.assertTrue(trial.claim(c,home,stamp))
                    self.assertIsNone(trial.claim(c,home,stamp+1))
                self.assertEqual(c.execute("SELECT count(*) FROM runs").fetchone()[0],6)
                self.assertEqual(len(evaluate(home,now=stamp)["runs"]),4)
                (home/"DUR").touch()
                self.assertFalse(trial.gate(c,home,stamp+172800))

    def test_start_records_the_continuous_choice_and_never_changes_a_running_window(self):
        for chosen in (False,True):
            with self.subTest(chosen=chosen),tempfile.TemporaryDirectory() as folder:
                home=Path(folder).resolve()
                trial.init(home)
                grants=("research","astra")+(("continuous",) if chosen else ())
                with patch.object(trial,"db",lambda *a,real=trial.db:real(home)),patch.object(trial,"HOME",home), \
                     patch.object(trial.begin,"__defaults__",(home,0,None)),patch("builtins.print"), \
                     patch.object(trial.settings,"allowed",side_effect=grants.__contains__):
                    trial.start()
                with closing(trial.db(home)) as c:
                    end=trial.get(c,"end")
                    self.assertIs(trial.get(c,"continuous"),chosen)
                    # Granting it later does not extend a window that began without it.
                    with patch.object(trial.settings,"allowed",return_value=True):
                        self.assertEqual(bool(trial.claim(c,home,end+60)),chosen)
                    with c:trial.put(c,"interval_hours",12)
                    self.assertFalse(trial.gate(c,home,end+60))

    def test_week(self):
        with tempfile.TemporaryDirectory() as d:
            h=Path(d).resolve()
            trial.init(h)
            t=1797423500.5
            with closing(trial.db(h)) as c:
                self.assertFalse(trial.gate(c,h,t))
                trial.begin(c,h,now=t)
                self.assertFalse(trial.gate(c,h,t-.1))
                self.assertTrue(trial.claim(c,h,t))
                self.assertFalse(trial.claim(c,h,t+1))
                self.assertFalse(trial.gate(c,h,t+trial.WEEK))
                self.assertTrue(trial.gate(c,h,t+trial.WEEK-.001))
                self.assertIsNone(trial.claim(c,h,t+172799.99))
                for i in range(1,4):
                    self.assertTrue(trial.claim(c,h,t+i*172800))
                    self.assertIsNone(trial.claim(c,h,t+i*172800+2))
                self.assertIsNone(trial.claim(c,h,t+trial.WEEK))
                self.assertIsNone(trial.claim(c,h,t+trial.WEEK-1))
                self.assertEqual(c.execute('SELECT count(*) FROM runs').fetchone()[0],4)
                (h/'DUR').touch()
                self.assertFalse(trial.gate(c,h,t+5))
                with self.assertRaises(ValueError):trial.begin(c,h,now=t+10)
    def test_legacy_window(self):
        with tempfile.TemporaryDirectory() as d:
            h=Path(d).resolve()
            trial.init(h)
            with closing(trial.db(h)) as c:
                t=1797423500.5
                trial.begin(c,h,now=t)
                with c:
                    c.execute("DELETE FROM meta WHERE k='interval_hours'")
                for i in range(14):
                    self.assertTrue(trial.claim(c,h,t+i*43200))
                self.assertIsNone(trial.claim(c,h,t+trial.WEEK))

    def test_unknown_interval_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            h=Path(d).resolve()
            trial.init(h)
            with closing(trial.db(h)) as c:
                t=1797423500.5
                trial.begin(c,h,now=t)
                with c:trial.put(c,'interval_hours',0)
                with self.assertRaisesRegex(ValueError,'interval'):trial.claim(c,h,t)

    def test_budget(self):
        for val in (70,69,10,1,0):
            with patch('modelio.remaining',return_value=val):
                self.assertEqual(modelio.Session('test',None)._allowed(),val)
        with patch('modelio.remaining',return_value=None):
            with self.assertRaisesRegex(RuntimeError,'quota_guard'):
                with modelio.Session('blocked',None): self.fail()
    def test_overlapping_lines(self):
        refs={k:dict(doc_id='A',text=k,start=i,end=j) for k,i,j in [('a',1,2),('b',2,2),('c',3,4),('d',4,8)]}
        self.assertEqual(engine.independent(refs,['a','b']),1)
        self.assertEqual(engine.independent(refs,['d','c']),1)
        self.assertEqual(engine.independent(refs,['a','c']),2)
        refs={k:dict(doc_id='A',text=k,start=i,end=j) for k,i,j in [('wide',1,3),('first',1,1),('last',3,3)]}
        for ids in itertools.permutations(refs):self.assertEqual(engine.independent(refs,ids),2)

if __name__=='__main__':unittest.main()
