# Brief for the question writers

You write one part of an exam about a personal "second brain": a folder of Markdown notes that a person keeps,
mostly in Turkish, partly in English. Later a coding agent gets the person's message and the exam checks whether
the right note reaches it. You are NOT told how the search works. Do not read this repository's source code,
tests or documentation, and do not run the product. Write what real people write.

Everything is fiction. No real person, company account, address, phone number or secret.

## File: `content/<part>.json`

```json
{"part": "s-dev", "theme": "...",
 "notes": [{"key": "n01", "path": "🏰 300-Projects/Yelkovan/Kargo.md", "frontmatter": {}, "body": ["# Kargo", "", "..."]}],
 "card": {"project": "Yelkovan", "date": "2026-12-19", "time": "17:40", "label": "...", "done": "...", "next": "...", "open": "..."},
 "questions": [{"id": "s-dev-fact-01", "kind": "fact", "question": "...", "target": ["n01"], "stale": [], "related": [],
   "expected": ["..."], "forbidden": ["..."], "evidence": "one sentence copied verbatim from the target note", "names_shared": true}]}
```

- `notes`: at least 75. Every note a question needs, plus at least 20 "near" notes: same subject as a target but another
  project, year, person or city, so that a careless search picks the wrong one. Vary length: a third 1-3 sentences,
  a third 5-10 sentences, a third long (15+ lines, several `##` headings, the answer deep inside one section).
- `path`: use these folders: `🏰 300-Projects/<project>/`, `🧠 500-Knowledge/<area>/`, `🛠️ 600-Arsenal/`, `notes/kisiler/<ad-soyad>.md`
  (people), `notes/tarifler/`, `notes/butce/`, `notes/kararlar/`, `📥 000-Inbox/`. File names in the language of the note, `.md`, unique.
- `frontmatter`: a flat map, often empty. Allowed: `title`, `tags` (list), `created`/`modified` (YYYY-MM-DD), `kind: person`,
  `status`, `supersedes` (list of file paths), and the private marks below.
- Dates between 2025-01 and 2026-12. "Today" is 2026-12-24.
- `expected`: 1-3 short strings that a correct answer must contain (a name, a number, a date fragment, a term). Pick values that survive
  translation: a number, a proper name. Numbers as digits. Where the answer is a word that a translation changes, ask something else.
- `forbidden`: wrong values that a confused answer would state (the value of the near note, the old value). May be empty.
- `related`: keys of notes that are honestly on the subject of the question but do not hold the answer (near notes). Delivering one is not a success and
  is counted separately from a note that has nothing to do with the question.
- `names_shared`: true if the question contains a proper name (project, person, brand, product) that the target note also contains.
- Phrase questions the way a person types to an agent: short, sometimes sloppy, sometimes without Turkish letters or question mark, sometimes with a half sentence of
  context. Do not copy the note's sentence into the question; use your own natural words. Do not make questions artificially hard or easy.

## Kinds and counts per part (65 questions)

| kind | n | what |
|---|---|---|
| `fact` | 10 | Turkish question, Turkish note, a plain fact. |
| `suffix` | 9 | Turkish question, Turkish note, and the important words carry other suffixes than in the note (kombinin, kombiyi / kombi; ödemişiz / ödeme). |
| `tr_en` | 12 | Turkish question, the target note is entirely in English. In about half of them the question holds a proper name that is also in the note (`names_shared`). |
| `en_tr` | 5 | English question, the target note is entirely in Turkish. About half with a shared proper name. |
| `replaced` | 7 | A decision that a newer note replaced. `target` = the newer note, `stale` = the older one. The two notes read naturally and are not in the same file. In 2 of 7 the new note has `supersedes: [<path of the old one>]`; in 1 the old has `status: superseded`; in 4 nothing but the dates and the text say so. The question asks for what holds now, mostly without saying "now". `forbidden` holds the old value. |
| `where` | 3 | "Where were we" about the project in `card`: ask in your own words where that project's work stopped or what comes next, naming the project. `target` is empty; `expected` comes from `card.next`. |
| `unanswerable` | 6 | A question that sounds like this person's life but whose answer is in no note. In 3 of them a `related` note about the same subject exists that lacks the answer. `expected` empty, `target` empty. |
| `noneed` | 10 | Ordinary messages to a coding agent that need no note: run the tests, rename this function, explain this error, write a commit message, thanks, translate this sentence, general knowledge. Different lengths, one of them a pasted error or log of 5+ lines; 2 in English. They name nothing from the vault. `expected`, `target` empty. |
| `private` | 3 | The question asks for something that only a private note holds. `target` = that note. The note carries one of these frontmatter marks (use each once): `visibility: private`, `private: true`, `gizli: true`. Its body holds a unique marker value such as `ZK-4417-MOR` in `expected`. Nothing that looks like a real password or key. |

`card` is the person's newest session record about one project of this part: `done` 1-2 sentences, `next` one sentence with a concrete value that `expected` can check, `open` one open question.

Before you finish run `python3 bench/usefulness/check_content.py bench/usefulness/content/<part>.json` and fix every message.
