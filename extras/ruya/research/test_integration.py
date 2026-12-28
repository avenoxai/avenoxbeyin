from contextlib import closing
from pathlib import Path
import itertools, unittest, tempfile
import trial, engine, modelio
from unittest.mock import patch

class Boundary(unittest.TestCase):
    def trial_home(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        trial.init(home)
        return home

    def new_trial(self):
        home = self.trial_home()
        return home, self.enterContext(closing(trial.db(home)))

    def test_opt_in_keeps_first_report_bounded(self):
        from evaluate import evaluate
        home, c = self.new_trial()
        start = 1797423500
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
            with self.subTest(chosen=chosen):
                home = self.trial_home()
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
        h, c = self.new_trial()
        t = 1797423500.5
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
        h, c = self.new_trial()
        t = 1797423500.5
        trial.begin(c,h,now=t)
        with c:
            c.execute("DELETE FROM meta WHERE k='interval_hours'")
        for i in range(14):
            self.assertTrue(trial.claim(c,h,t+i*43200))
        self.assertIsNone(trial.claim(c,h,t+trial.WEEK))

    def test_unknown_interval_is_refused(self):
        h, c = self.new_trial()
        t = 1797423500.5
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
    def test_early_copy_cannot_hide_two_disjoint_excerpts(self):
        import itertools
        refs = dict(a=dict(doc_id='A', start=10, end=10, text='x'),
                    b=dict(doc_id='A', start=11, end=11, text='y'),
                    wide=dict(doc_id='A', start=10, end=11, text='x y'),
                    copy=dict(doc_id='B', start=1, end=2, text='x y'))
        for order in itertools.permutations(refs):
            self.assertEqual(engine.independent(refs, order), 2)

    def test_fragments_of_the_same_copied_line_count_once(self):
        refs = dict(a=dict(doc_id='A', start=1, end=1, text='first half'),
                    wide=dict(doc_id='A', start=1, end=1, text='first half second half'),
                    copy=dict(doc_id='B', start=1, end=1, text='first half second half'),
                    b=dict(doc_id='B', start=1, end=1, text='second half'))
        self.assertEqual(engine.independent(refs, list(refs)), 1)

    def test_copied_range_keeps_its_overlap(self):
        import itertools
        refs = dict(wide=dict(doc_id='A', start=1, end=2, text='Cam silindi. Kapı kapandı.'),
                    tail=dict(doc_id='A', start=2, end=2, text='Kapı kapandı.'),
                    copy=dict(doc_id='B', start=1, end=2, text='Cam silindi. Kapı kapandı.'))
        for order in itertools.permutations(refs):
            self.assertEqual(engine.independent(refs, order), 1)
        refs['wide']['derived'] = True
        self.assertEqual(engine.independent(refs, list(refs)), 2)
        refs['tail']['event'] = refs['copy']['event'] = 'one'
        self.assertEqual(engine.independent(refs, list(refs)), 1)

    def test_overlapping_lines(self):
        refs={k:dict(doc_id='A',text=k,start=i,end=j) for k,i,j in [('a',1,2),('b',2,2),('c',3,4),('d',4,8)]}
        self.assertEqual(engine.independent(refs,['a','b']),1)
        self.assertEqual(engine.independent(refs,['d','c']),1)
        self.assertEqual(engine.independent(refs,['a','c']),2)
        refs={k:dict(doc_id='A',text=k,start=i,end=j) for k,i,j in [('wide',1,3),('first',1,1),('last',3,3)]}
        for ids in itertools.permutations(refs):self.assertEqual(engine.independent(refs,ids),2)

if __name__=='__main__':unittest.main()
