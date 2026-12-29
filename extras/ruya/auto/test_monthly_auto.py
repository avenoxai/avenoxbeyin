"""Fictional model responses and notes only. No disk reads, model calls or chat data."""
from unittest import TestCase
from unittest.mock import Mock, patch
import datetime
import json
import sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parents[2]/'ruya'))
import monthly_auto as auto
import strategy

END = "2026-12-31"
EMPTY = dict(goals=[],events=[],patterns=[])


def note(i, project, day, text):
    return dict(id=f"row{i}",project=project,date=day,text=text)


def data():
    return [note(1, "sera", "2026-11-12","Sera panellerini yerleştir."),
            note(2, "sera", "2026-12-04","İlk panel yerleştirildi. Ayar bozuldu. Ölçüleri ayrı yaz."),
            note(3, "sera", "2026-12-22","Yerleştirme ertelendi."),
            note(4, "batı", "2026-12-12","Batı girişini düzelt. Ayar eksikti.")]


def answer(prompt, schema):
    assert schema["additionalProperties"] is False
    rows = json.loads(prompt.splitlines()[-1])
    def key(text):
        return next(item["id"] for item in rows if text in item["text"])
    def goal(i,t):
        return dict(id=i,note=key(t),target=t)
    def event(i,t,kind,pattern=""):
        return dict(goal=i,fact=t,note=key(t),kind=kind,pattern=pattern)
    return dict(goals=[goal("a","Sera panellerini yerleştir."),goal("b","Batı girişini düzelt.")],
                events=[event("a","İlk panel yerleştirildi.","progress"),
                        event("a","Ayar bozuldu.","error","r"),
                        event("a","Ölçüleri ayrı yaz.","lesson"),
                        event("a","Yerleştirme ertelendi.","defer"),
                        event("b","Ayar eksikti.","problem","r")],
                patterns=[dict(id="r",relation="İki işte de ayar sorunları var.")])


class Monthly(TestCase):
    def setUp(self):
        self.enterContext(patch.object(auto.weekly.ozet, "motor", return_value=None))

    def test_strategy(self):
        diagnostics = {}
        source = auto.build(data(),END,answer,diagnostics=diagnostics)
        report = strategy.build_report(source,as_of=END,enabled=True)
        self.assertEqual(len(report["trajectory"]),2)
        self.assertEqual(report["stalled"][0]["days"],27)
        self.assertEqual(report["stalled"][0]["deferrals"],1)
        self.assertEqual(len(report["patterns"]),1)
        self.assertEqual(len(report["lessons"]),0)
        self.assertEqual(diagnostics["unverified_lessons"],1)
        self.assertIn("notes/row2.md",strategy.render(report))
        self.assertIn("Öğrenimin arama kanıtı",strategy.render(report))

    def test_unassigned_is_not_a_second_project(self):
        info = {}
        notes = data()
        notes[-1]["project"] = "r_abc"
        source = auto.build(notes, END, answer, diagnostics=info)
        self.assertEqual(info["verified_projects"],1)
        self.assertEqual(info["unassigned_sources"],1)
        self.assertEqual(len(source["goals"]),2)
        self.assertFalse(source["patterns"])
        self.assertFalse(any("pattern" in e for e in source["events"]))

    def test_verified(self):
        for known in (True,False):
            source = auto.build(data(),datetime.date.fromisoformat(END),answer,knowledge_check=lambda fact:known)
            report = strategy.build_report(source,as_of=END,enabled=True)
            self.assertEqual(len(report["lessons"]),int(not known))
            self.assertFalse(report["uncertain"])

    def test_ineligible_skips_model(self):
        ask = Mock()
        missing = [note(1,"sera","2027-01-01","Başka ay"),
                   note(2,"sera",END,"[private] kurgusal"),
                   note(3,"sera",END,"parola: deneme"),
                   note(4,"sera",END,"remote_allowed: false"),
                   note(5,"sera",END,"A"*4001)]
        info = {}
        self.assertEqual(auto.build(missing,END,ask,diagnostics=info), EMPTY)
        self.assertEqual(info["filtered"],4)
        self.assertEqual(info["future"],1)
        self.assertEqual(auto.build([],END,ask), EMPTY)
        ask.assert_not_called()

    def test_unknown_sources_and_fabrication(self):
        def bad(prompt,schema):
            body = answer(prompt,schema)
            body["goals"][0]["target"]="Yazılmamış cümle."
            body["events"][4].update(note="fake")
            return body
        info = {}
        source = auto.build(data(),END,bad,diagnostics=info)
        self.assertEqual(len(source["goals"]),1)
        self.assertEqual(len(source["events"]),0)
        self.assertEqual(info["invalid_goals"],1)
        self.assertEqual(info["invalid_events"],5)
        self.assertFalse(source["patterns"])

    def test_cross_project_and_chronology(self):
        def bad(prompt,schema):
            body = answer(prompt,schema)
            body["events"][0]["goal"]="b"
            body["goals"][0].update(note=body["events"][3]["note"],target=body["events"][3]["fact"])
            return body
        info = {}
        source = auto.build(data(),END,bad,diagnostics=info)
        self.assertEqual(info["invalid_events"],3)
        self.assertFalse(source["patterns"])

    def test_budget_and_private_aliases(self):
        snippets = [note(i,"projectAlias",END,"Sebze "*550) for i in range(100)]
        snippets.append(note(170,"otherAlias",END,"Başka proje."))
        mock = Mock(return_value=EMPTY)
        info = {}
        auto.build(snippets,END,mock,diagnostics=info)
        prompt = mock.call_args.args[0]
        self.assertLessEqual(len(prompt),auto.MAX_INPUT)
        self.assertIn("Başka proje.",prompt)
        self.assertNotIn("projectAlias",prompt)
        self.assertNotIn("row170",prompt)
        self.assertEqual(mock.call_count,1)
        self.assertEqual(info["sent"]+info["over_budget"],len(snippets))
        self.assertGreater(info["over_budget"],0)

    def test_shorter_note_keeps_project_first_turn(self):
        notes = [note(i,f"sera{i}",f"2026-12-{32-i:02d}","Sebze "*650)
                 for i in range(1,19)]
        notes.append(note(19,"sera1","2026-12-12","Sulama "*300))
        for fallback in (True,False):
            with self.subTest(fallback=fallback):
                snippets = notes.copy()
                if fallback:
                    snippets.append(note(20,"sera18","2026-12-13","Dikim "*350))
                ask = Mock(return_value=EMPTY)
                info = {}
                auto.build(snippets,END,ask,diagnostics=info)
                prompt = ask.call_args.args[0]
                rows = json.loads(prompt.splitlines()[-1])
                self.assertLessEqual(len(prompt),auto.MAX_INPUT)
                self.assertEqual(len(rows),18)
                self.assertEqual(info["verified_projects"],18 if fallback else 17)
                self.assertEqual(info["sent"]+info["over_budget"],len(snippets))
                self.assertEqual(rows[-1]["text"],("Dikim "*350 if fallback else "Sulama "*300).strip())

    def test_model_failure_visible(self):
        with self.assertRaises(ValueError):
            auto.build(data(),END,Mock(return_value={"goals":[]}))
        with self.assertRaises(RuntimeError):
            auto.build(data(),END,Mock(side_effect=RuntimeError("unavailable")))
        with self.assertRaises(ValueError):
            auto.build(data()+data(),END,Mock())

    def test_no_command_in_rendered_output(self):
        def bad(prompt, schema):
            body = answer(prompt, schema)
            body["patterns"][0]["relation"] = "powershell -File kurgu.ps1"
            body["events"][0]["fact"] = "curl /deneme"
            return body
        notes = data()
        notes[1]["text"] += " curl /deneme"
        info = {}
        result = auto.build(notes,END,bad,diagnostics=info)
        self.assertEqual(info["invalid_patterns"],1)
        self.assertEqual(info["invalid_events"],1)
        rendered = strategy.render(strategy.build_report(result,as_of=END,enabled=True))
        self.assertNotIn("curl",rendered)
        self.assertNotIn("powershell",rendered)
