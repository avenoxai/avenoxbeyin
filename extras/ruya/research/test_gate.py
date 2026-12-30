from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch
from tempfile import TemporaryDirectory
import trial,engine,unittest
class TransportGate(unittest.TestCase):
    def test_c_cpp_and_csharp_share_evidence_but_not_the_publication_key(self):
        refs = {i: dict(doc_id=i, path=i, start=1, end=1, text=i) for i in "ab"}
        card = dict(kind="link", target_id="a", action="Örnekleri gözden geçir", source_ids=["a", "b"], counter_ids=[])
        candidates = [dict(card=dict(card, target=topic), status="accepted", candidate_id=str(i), success_ids=[],
                           reviews=[dict(verdict="approve")], sufficiency=dict(sufficient_for_card=True))
                      for i, topic in enumerate(("C eğitimi", "C# eğitimi", "C++20 eğitimi", "C++ 20 eğitimi"))]
        ready, _ = engine.eligible(dict(candidates=candidates), refs)
        self.assertEqual([row["target"] for _, row in ready], ["C eğitimi", "C# eğitimi", "C++20 eğitimi"])

    def test_existing_decision_and_independent_plan_conflict(self):
        refs={i:dict(doc_id=i,path=i,start=1,end=1,text=i) for i in 'abc'}
        card=dict(source_ids=['a','b'],target_id='a',counter_ids=['c'],target='Panel',
                  action='Planı karşılaştır',kind='link')
        review=dict(verdict='recorded',supporting_ids=['a'],counter_ids=['c'])
        cand=dict(card=card,status='accepted',candidate_id='d',success_ids=[],reviews=[review],
                  sufficiency=dict(sufficient_for_card=True))
        def ready():
            return engine.eligible(dict(candidates=[cand]),refs)[0]
        self.assertFalse(ready())
        review.update(verdict='plan_conflict')
        self.assertEqual(ready()[0][1]['kind'],'conflict')
        card['action']='https://example.invalid/'
        self.assertFalse(ready())
        card['action']='Planı karşılaştır'
        refs['c']['derived']=True
        self.assertFalse(ready())
        refs['c']['derived']=False
        review['counter_ids']=['a']
        self.assertFalse(ready())
        # Two real successes would pass as a skill. A plan conflict is a reminder, never a method.
        review['counter_ids']=['c']
        cand['success_ids']=['a','b']
        self.assertTrue(ready())
        card['kind']='skill'
        self.assertFalse(ready())

    def test_only_successes_outside_counterexamples_qualify_a_skill(self):
        refs = {i: dict(doc_id=i, path=i, start=1, end=1, text=i) for i in "abc"}
        # The same note can record a real success on another line.
        refs["c"].update(doc_id="b", path="b", start=2, end=2)
        card = dict(kind="skill", target_id="a", target="Panel", action="Ayarı ölç",
                    source_ids=["a", "b", "c"], counter_ids=["c"])
        cand = dict(card=card, status="accepted", candidate_id="c1", success_ids=["b", "c"],
                    reviews=[dict(verdict="approve")], sufficiency=dict(sufficient_for_card=True))
        result = dict(candidates=[cand])
        ready, checks = engine.eligible(result, refs)
        self.assertFalse(ready)
        self.assertEqual(checks[0]["status"], "no_two_independent_successes")
        cand["success_ids"].append("a")
        self.assertEqual(len(engine.eligible(result, refs)[0]), 1)

    def test_report_keeps_plan_evidence_failure(self):
        from evaluate import evaluate

        refs = {i: dict(doc_id=i, path=i, start=1, end=1, text=i) for i in "abc"}
        refs["c"]["derived"] = True
        card = dict(source_ids=["a", "b"], target_id="a", counter_ids=["c"], target="Panel",
                    action="Compare plans", kind="link")
        review = dict(verdict="plan_conflict", supporting_ids=["a"], counter_ids=["c"])
        cand = dict(card=card, status="accepted", candidate_id="c1", success_ids=[], reviews=[review],
                    sufficiency=dict(sufficient_for_card=True))
        ready, checks = engine.eligible(dict(candidates=[cand]), refs)
        self.assertFalse(ready)
        with TemporaryDirectory() as d:
            home = Path(d).resolve()
            trial.init(home)
            with closing(trial.db(home)) as conn:
                trial.begin(conn, home)
                run, _ = trial.claim(conn, home)
            (home / run).mkdir()
            trial.save(home / run / "checks.json", checks)
            report = evaluate(home)["runs"][0]
            self.assertEqual(report["publication_checks"], {"missing_plan_evidence": 1})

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
