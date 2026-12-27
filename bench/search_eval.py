#!/usr/bin/env python3
"""The judge of every change to the search: 400 dictated questions over 700 lazy notes, through the installed hook.

  python3 bench/search_eval.py build --repo . --work DIR                 install that checkout's vaults
  python3 bench/search_eval.py run --work DIR [--set open|closed|sealed|last|repo|outdated] [--way hook|command|reworded]
  python3 bench/search_eval.py speed --repo . --work DIR --notes 3000    a new process per question

Notes and questions (bench/search_eval/) were written by hand by two authors who knew no search; everything in them is
invented. Tune on `open` and on `sealed`: 320 questions, half of them need no note, by two authors who saw neither the
search nor the older questions, over the same notes and 60 more. `sealed` had its look on 26 December 2026 and is an
ordinary set since. `closed`, 40 % of the first questions, and `last` only ever print totals: look at them once, at the
end, because every look makes them worth less. `repo` are the older sets under tests/fixtures/v3. DIR must be a new folder.
NAME=VALUE arguments go into the environment of the measured program.

`outdated`: 60 decisions that a later note changed and 60 look-alikes where the older note is still right, over 240 notes
of their own. Watch "only the outdated note": there the person hears the old decision and nothing says that it changed.
It cannot reach 0 with the hook, which never reads daily/: the later note of 12 of the 60 stands there.

`reworded` is the search an agent runs next when the hook brought nothing that fits: rewordings.jsonl holds, for the open
questions, two wordings by a language model that saw only the question. It gave none where it would not look into the notes,
and those questions are left out. So judge `paraphrase` there and not by the hook alone.

gold: any one of these notes answers; also: useful too; outdated: holds the old value; answer: strings of the answer.
Questions without gold need no note, so every note that comes is a useless one.
"""
import argparse
import collections
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import random
import re
import statistics
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parent / "tests/fixtures/v3"
REPO_SETS = ("context_turkish", "context_turkish_holdout", "context_titles", "search_benchmark", "context_relevance",
             "context_relevance_control", "turkish_query_pairs")
HEADER = ("id", "title", "project", "updated", "visibility", "status", "supersedes", "kind", "aliases", "due_at")
SPEED = ("sulama takvimi için hangi gübreyi seçmiştik ya hatırlatsana", "müşteri sözleşmesi imza tarihi neydi",
         "commitle ve pushla", "What did we decide about the backup server schedule?", "stüdyo kamera ışık kurgu",
         "sigorta poliçesi yenileme fiyatı kaç paraydı ona göre bir mail yaz bana ama kısa olsun lütfen")


def lines(name):
    return [json.loads(line) for line in (HERE / "search_eval" / name).read_text(encoding="utf-8").splitlines() if line]


def closed(question):
    """The split was fixed before the first question was written: 40 % by a hash of the id."""
    return int(hashlib.sha256(("kapali-2026:" + question["id"]).encode()).hexdigest(), 16) % 100 < 40


def fixture(name):
    """An older set in the shape of this one."""
    data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8-sig"))
    rows = []
    for r in data["records"]:
        folder, _, file = r["source"].rpartition("/")
        row = {key: r[key] for key in HEADER if r.get(key)}
        row.update(folder=folder, file=file, body=r["text"], updated=str(r.get("updated_at", ""))[:10])
        if r.get("facts"):
            row["body"] += "\n\n" + "\n".join(f"{key}: {value}" for key, value in r["facts"].items())
        rows.append(row)
    body = {row["id"]: row["body"] for row in rows}
    return rows, [dict(id=f"{name}:{c['id']}", prompt=c["query"], kind=name, gold=[c["target_id"]],
                       answer=[body[c["target_id"]][:60]], project=c.get("project")) for c in data["cases"]]


class Vault:
    def __init__(self, root, extra=()):
        self.path, self.state, self.home = root / "kasa", root / "state", root / "home"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("BEYIN", "CLAUDE"))}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), PYTHONIOENCODING="utf-8", BEYIN_V3_NO_SPAWN="1",
                        BEYIN_UPDATES_OFF="1", BEYIN_JEV_DISABLE="1", **dict(extra))

    def program(self, *args, stdin=None, check=True):
        start = time.perf_counter()
        done = subprocess.run([sys.executable, *map(str, args)], env=self.env, cwd=self.home, input=stdin, capture_output=True)
        if check and done.returncode:
            raise SystemExit((done.stdout + done.stderr).decode("utf-8", "replace")[-3000:])
        return done.stdout.decode("utf-8"), (time.perf_counter() - start) * 1000

    def install(self, repo, rows):
        self.path.mkdir(parents=True)
        self.home.mkdir()
        self.program(Path(repo).resolve() / "scripts/install_v3.py", "--vault", self.path, "--state", self.state)
        (self.path / ".beyin-preferences.json").write_text(json.dumps(dict(
            auto_sync=True, interval_minutes=1440, context_mode="turn", context_chars=5000)), encoding="utf-8")
        for row in rows:
            head = [f"{key}: {json.dumps(row[key], ensure_ascii=False)}" for key in HEADER if row.get(key)]
            path = self.path / row["folder"] / row["file"]
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():  # two people wrote the notes: ten names occur twice
                path = path.with_name(f"{path.stem} {row['id']}.md")
            path.write_text("---\n" + "\n".join(head) + "\n---\n" + row["body"] + "\n", encoding="utf-8")
        start = time.perf_counter()
        result = json.loads(self.command("sync")[0])
        self.command("sync", "--passages", check=False)
        return f"{result['status']}, {result['indexed']} notes in {time.perf_counter() - start:.1f} s"

    def command(self, *args, check=True):
        return self.program(self.path / "beyin.py", *args, check=check)

    def hook(self, prompt, session, project=None):
        """(records, characters sent, ms) of the installed prompt hook."""
        payload = dict(session_id=session, cwd=str(self.home), prompt=prompt, hook_event_name="UserPromptSubmit",
                       **({"project": project} if project else {}))
        out, ms = self.program(self.path / ".claude/scripts/beyin_v3_hook.py", "--event", "UserPromptSubmit", "--vault",
                               self.path, "--state", self.state, "--harness", "claude", stdin=json.dumps(payload).encode())
        text = (json.loads(out).get("hookSpecificOutput") or {}).get("additionalContext", "") if out.strip() else ""
        at = text.find("{", text.find("V3 source-backed context")) if "V3 source-backed context" in text else -1
        records = json.JSONDecoder().raw_decode(text, at)[0].get("records", []) if at >= 0 else []
        # "Where were we" questions get their notes in a second shape, as plain text under the file name.
        for source, body in re.findall(r"(?s)\[Related source: ([^\n]+)\]\n(.*?)(?=\n\[Related |\Z)", text):
            head = (self.path / source).read_text(encoding="utf-8")[:2000] if (self.path / source).is_file() else ""
            found = re.search(r'(?m)^id: "?([^"\n]+)', head)
            records.append(dict(id=found[1] if found else source, title="", text=body))
        return records, len(text) if records else 0, ms

    def ask(self, question, way, run):
        if way != "hook":
            project = ["--project", question["project"]] if question.get("project") else []
            words = [question["search"][0], "--also", question["search"][1]] if way == "reworded" else [question["prompt"]]
            out, ms = self.command("context", *words, "--no-sync", *project)
            records = json.loads(out)["records"]  # a failed command stops the measurement, it is no silence
            return records, sum(len(r.get("text", "")) for r in records), ms
        session = f"{run}-{question['id']}"
        earlier = self.hook(question["previous"], session)[0] if question.get("previous") else []
        records, chars, ms = self.hook(question["prompt"], session, question.get("project"))
        # What the first question of a pair brought is still in the conversation.
        return records + [r for r in earlier if r["id"] not in {n["id"] for n in records}], chars, ms


def score(question, records, private):
    def flat(text):
        return re.sub(r"\s+", " ", str(text))
    got = [r["id"] for r in records]
    gold, old = set(question.get("gold", [])), set(question.get("outdated", []))
    right = gold | set(question.get("also", []))
    first, best = (next((i for i, key in enumerate(got) if key in good), None) for good in (right, gold))
    text = [flat(r.get("title", "")) + " " + flat(r.get("text", "")) for r in records if r["id"] not in old]
    return dict(id=question["id"], kind=question["kind"], needs=bool(gold), got=got, first=first == 0, changed=bool(old),
                gold_first=best == 0, gold_three=best is not None and best < 3,
                three=first is not None and first < 3, useless=bool(got) and first is None, silent=not got,
                answer=any(flat(a) in t for a in question.get("answer", []) for t in text),
                outdated=any(key in old for key in (got if first is None else got[:first])),
                stale=not old.isdisjoint(got) and gold.isdisjoint(got),
                wrong=len(set(got) - right), leaks=len(private.intersection(got)))


def share(rows, key):
    return f"{100 * sum(bool(r[key]) for r in rows) / len(rows):5.1f} %" if rows else "    -  "


def report(rows, title, detail):
    need, none = [r for r in rows if r["needs"]], [r for r in rows if not r["needs"]]
    chars = statistics.mean(r["chars"] for r in rows)
    print(f"{title}: {len(need)} questions need a note, {len(none)} need none")
    print(f"  right note first {share(need, 'first')}, in the first three {share(need, 'three')}, answer in the text sent {share(need, 'answer')}")
    print(f"  the answering note itself first {share(need, 'gold_first')}, in the first three {share(need, 'gold_three')}")
    print(f"  only useless notes {share(need, 'useless')}, silent {share(need, 'silent')}, outdated note above the right one {share(need, 'outdated')}")
    if changed := [r for r in need if r["changed"]]:
        print(f"  of {len(changed)} changed decisions only the outdated note {share(changed, 'stale')}")
    if none:
        print(f"  none needed: a useless note {share(none, 'useless')}, right silence {share(none, 'silent')}")
    wrong = sum(r["wrong"] for r in rows)
    print(f"  useless notes in all {wrong}, on the prompts that need none {sum(r['wrong'] for r in none)}")
    print(f"  characters sent {chars:.0f} (about {chars / 3:.0f} tokens), private notes {sum(r['leaks'] for r in rows)}, "
          f"median {statistics.median(r['ms'] for r in rows):.0f} ms")
    groups = collections.defaultdict(list)
    for r in rows if detail else ():
        groups[r["kind"]].append(r)
    for kind, group in sorted(groups.items(), key=lambda item: (not item[1][0]["needs"], item[0])):
        print(f"    {kind:26}{len(group):4}  " + (f"first {share(group, 'first')}  three {share(group, 'three')}  answer {share(group, 'answer')}"
                                                if group[0]["needs"] else f"right silence {share(group, 'silent')}"))


def filler(folder, count):
    """Notes of random everyday words, for time only."""
    words = sorted({w for row in lines("notes.jsonl") for w in re.findall(r"[^\W\d_]{4,}", row["body"])})
    rng = random.Random(3390)
    for i in range(count):
        path = folder / "notes" / f"dolgu{i % 40}" / f"{rng.choice(words)} {i}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n\n".join(" ".join(rng.choices(words, k=rng.randint(15, 60))) + "." for _ in range(rng.randint(1, 8))),
                        encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("job", choices=("build", "run", "speed"))
    parser.add_argument("env", nargs="*", metavar="NAME=VALUE")
    parser.add_argument("--repo", default=HERE.parent)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--set", choices=("open", "closed", "sealed", "last", "repo", "outdated"), default="open")
    parser.add_argument("--way", choices=("hook", "command", "reworded"), default="hook")
    parser.add_argument("--notes", type=int, default=300)
    parser.add_argument("--out", type=Path, help="write one JSON line per question (not for closed and last)")
    args = parser.parse_args()
    work, extra = args.work.resolve(), [pair.split("=", 1) for pair in args.env]
    if args.job == "build":
        for name in ("700", "760", "outdated", *REPO_SETS):
            rows = (lines("notes.jsonl") + (lines("sealed_notes.jsonl") if name == "760" else [])
                    if name in ("700", "760") else lines("outdated_notes.jsonl") if name == "outdated" else fixture(name)[0])
            print(name, Vault(work / name, extra).install(args.repo, rows))
    elif args.job == "speed":
        vault = Vault(work / f"speed-{args.notes}", extra)
        if not vault.path.exists():
            print(vault.install(args.repo, []))
            filler(vault.path, args.notes)
            for step in ("first sync", "sync with no change"):
                print(step, f"{vault.command('sync')[1] / 1000:.1f} s")
            vault.command("sync", "--passages", check=False)
        for way in ("hook", "command"):
            took = [vault.ask(dict(id=f"{turn}", prompt=prompt), way, f"{time.time()}")[2]
                    for turn in range(2 if args.notes > 5000 else 3) for prompt in SPEED]
            print(f"{args.notes} notes, {way}: median {statistics.median(took):.0f} ms, slowest {max(took):.0f} ms")
    else:
        run, notes = str(time.time_ns()), lines("notes.jsonl")
        if args.set == "repo":
            sets = [(name, *fixture(name)) for name in REPO_SETS]
        elif args.set == "outdated":
            sets = [("outdated", lines("outdated_notes.jsonl"), lines("outdated_questions.jsonl"))]
        elif args.set in ("sealed", "last"):
            sets = [("760", notes + lines("sealed_notes.jsonl"), lines(f"{args.set}_questions.jsonl"))]
        else:
            sets = [("700", notes, [q for q in lines("questions.jsonl") if closed(q) == (args.set == "closed")])]
        # Private notes are counted among the notes of the question's own vault: two sets can use one id.
        jobs = [(Vault(work / name, extra), q, {r["id"] for r in rows if r.get("visibility") == "private"})
                for name, rows, questions in sets for q in questions]
        if args.way == "reworded":
            if args.set != "open":
                parser.error("only the open questions have rewordings")
            found = {r["id"]: r["search"] for r in lines("rewordings.jsonl")}
            jobs = [(vault, dict(q, search=found[q["id"]]), private) for vault, q, private in jobs if q["id"] in found]

        def one(job):
            records, chars, ms = job[0].ask(job[1], args.way, run)
            return dict(score(job[1], records, job[2]), chars=chars, ms=ms)
        with ThreadPoolExecutor(os.cpu_count()) as pool:
            rows = list(pool.map(one, jobs))
        report(rows, f"{args.set}, {args.way}", args.set not in ("closed", "last"))
        if args.out and args.set not in ("closed", "last"):
            args.out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


if __name__ == "__main__":
    main()
