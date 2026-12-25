# Verdict

Saat Değişti lets a workshop organizer try a time change, see which promise would break and preview messages for the driver, team and parents.
With five links predefined, it needed one time instead of six to reproduce the reference schedule and all three drafts for each of 170 synthetic requests.
Merge the [offline demo](bench/saat_degisti/README.md) now and keep it out of automatic prompts until a trial includes the work of setting up those links.

## Try it

From the repository root, run `python3 bench/saat_degisti/dene.py` (Windows users can substitute `py -3`).
Press Enter twice. A 16.00 start puts key return 50 minutes past closing. The closest fit, 15.10, leaves no margin.
Now type `servis 16.30`. Working back from pickup gives a 14.45 start and 25 minutes to spare.
The clay delivery stays at 14.00. A prior agent's claim to have contacted the driver still needs checking. Type `q` to quit.

## What I measured

```sh
python3.11 -B -S bench/saat_degisti/olc.py
python3.11 -B -S tests/test_saat_degisti.py
```

The baseline gets a perfectly filled six-time form for free. The prototype gets just the start or pickup time.
Both receive the same choice of field and use the same renderer and templates. Inputs on both sides are generated.
I compared 85 possible changed starts, each requested in both directions. The unchanged plan is tested separately.

| For 170 previews | Filled form | Linked times |
| --- | ---: | ---: |
| Clock values supplied | 1,020 | 170 |
| Calls that produce three drafts | 170 | 170 |
| UTF-8 output bytes | 124,760 | 124,760 |
| Median batch time | 1.197 ms | 1.288 ms |

All outputs matched exactly. Timings are 11 paired batches in alternating order on macOS, Python 3.11.14, excluding startup, fixture creation and printing.
The linked calculation added 0.091 ms per batch in this run. The gain is five fewer input fields per change. Human effort and V3 latency remain unmeasured.
An independent test enumerates the 86 legal starts and checks the closest answer for all 2,880 minute and field combinations.
All 2,708 blocked requests offered the correct alternative without drafts. Ten tests passed on Python 3.11, 3.12, 3.13 and 3.14.

## Three reasons to come back next week

The [three Turkish day-in-the-life stories](bench/saat_degisti/README.md) are fictional. These are proposed one-day experiments.

### 1. Rehearse a change — Deniz

Save a relationship once, such as pickup 15 minutes after the end. When plans change, show the consequences before anyone acts.
In Beyin, offer a link when an agent saves a decision. Record only a confirmed relation and its source in project Markdown.
On an explicit request, resolve links against currently visible, same-project records from `prompt_context`. If evidence is missing, leave the result unknown.
Use a receipt to suggest what to verify. Use approved outward-facing wording for drafts. Never automatically send or alter a booking.

The **biggest risk** is that confirming relationships costs more than people save. I chose this idea because a wrong answer is easy to check before a message goes out.
**One day** — Six organizers each replan two matched fictional events in random order. For one event they get a flat agenda. For the other they also get five proposed links to confirm or correct.
Change each event twice, once from pickup. Count setup plus replanning time, missed commitments and fixed items moved.
Proceed if median total time falls by at least 25%, misses do not increase and no fixed item moves.

### 2. Teach a correction once — Pınar

Turn a corrected shipping promise into an example scoped to shipped items. Give the user a choice between this draft alone and future drafts.
With approval, put the corrected wording, scope and a counterexample in the project's rule note. Use the hook's existing project rule selection in the next client.
The **biggest risk** is teaching the wrong boundary. A pickup order from the same shop should stay untouched.
**One day** — Six sellers each correct one fictional listing. In a second client generate drafts with and without the example for two shipments and one pickup per seller. Hide the condition when sellers edit them.
Continue if the example reduces edits for at least 9 of 12 shipped items and changes none of six pickup promises.

### 3. Rehearse a decision from memory — Ozan

Before a meeting, ask the person to recall one reason. Reveal the original sentence and source only after they answer or skip.
Reuse an opted-in selftest question and expected sentence, check current source visibility on reveal and let the person self-grade. Keep guesses ephemeral.
The **biggest risk** is that a quiz feels like homework. **One day** — Eight people review six synthetic decisions each, half by reading and half by recall, with equal time and randomized order.
That afternoon, score unaided explanations. Continue if recall wins by 20 percentage points and at least four people voluntarily request another question.

## Implementation and review

- `bench/saat_degisti/dene.py` is a Turkish terminal rehearsal with one in-memory agenda. Five fixed minute offsets, two room bounds and three draft templates cover this one Saturday.
- `bench/saat_degisti/olc.py` generates the independent filled forms. `tests/test_saat_degisti.py` checks the calculation, recipient boundaries, CLI, exact limits, day crossings and a room too short to fit.
- Review the assumption that every linked time can move by the same amount. The room is the only availability check. Even a feasible suggestion requires human confirmation. No vault files, SQLite, hook changes, outbound calls or writes are involved.

## Next steps in order

1. **S — Measure setup cost.** Find out if the 25% time-saving target survives first use. Print two comparable agendas and five editable relationship cards for the six-person trial.
2. **M — Connect one approved relation.** Avoid retyping the five links on repeat occasions. Start with pickup relative to finish in an explicitly selected project. Test a hidden, withdrawn or changed source before allowing any draft.
3. **M — Test transfer beyond schedules.** Learn whether this can prevent incorrect prices in quotes. Start with a synthetic change to pack size, a fixed delivery charge and two buyer drafts. Count stale amounts.

## Tried and rejected

- Replacing 14.00 with 15.10 in the agenda also moved the fixed clay delivery and left all five dependent rows unchanged.
- The first preview put parents first and hid the zero-minute margin. The current one shows the margin and asks about the driver first, even if the time stays unchanged.

## Unchecked

I read only the two requested READMEs and the main hook for product context. I did not run the full suite, live clients, a vault, Windows or Linux.
No participants, model calls or free-text extraction were tested. The benchmark cannot establish adoption, answer quality in a live client or actual time saved.
