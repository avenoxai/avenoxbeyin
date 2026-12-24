# Brief for the filler writers

The vaults hold 300, 2,000 and 8,000 notes; most are filler that a generator composes from your sentences. Write what one person's
real notes look like. Fiction only. Do not read the repository's source code.

File `filler/<name>.json`: `{"domains": [{"domain": "tarif", "lang": "tr", "folder": "notes/tarifler", "titles": [...], "headings": [...], "sentences": [...], "openers": [...]}]}`

- per domain: 40+ `titles` (note titles, file-name safe, no `/ \ : * ? " < > |`), 15+ `headings` (section titles), 110+ `sentences`, 15+ `openers` (first sentence that uses the title's subject in general words).
- Slots in titles and sentences, in braces: {person} {project} {city} {n} (2-99) {money} (e.g. 4.250 TL) {date} (e.g. 2026-03-14) {weekday} {month} {tool} {item}. Every title needs at least one slot, half of the sentences too.
- Sentences are independent of each other, concrete, 6-30 words, varied in vocabulary and grammar, in the register of quick personal notes. Turkish sentences use natural suffixes after slots with an apostrophe ({person}'ye is wrong for some names; prefer phrasing where the slot needs no suffix).
- Everyday words must occur as in real notes: test, hata, dosya, toplantı, liste, ödeme, plan...
- `folder` is one of: `🏰 300-Projects/{project}`, `🧠 500-Knowledge/<area>`, `🛠️ 600-Arsenal`, `notes/kisiler`, `notes/tarifler`, `notes/butce`, `notes/kararlar`, `📥 000-Inbox`, `notes/gunluk-isler`.
