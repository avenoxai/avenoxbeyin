# Beyin in English, for the first steps

Beyin speaks Turkish. Your agent does not mind: it answers in your language and explains any Turkish message you show it.
This small tool translates what you see yourself during install, health check and update. You need Python 3.11 or newer.

1. Get the full repository: `git clone https://github.com/avenoxai/avenoxbeyin`
2. Install into your notes folder. An empty folder is fine. On Windows write `py -3` instead of `python3`.

   ```bash
   python3 avenoxbeyin/extras/english/beyin_en.py install --vault ~/notes
   ```

3. Open `~/notes` in Claude Code or Codex and send your first message.

Later, use `doctor`, `sync` or `update` in place of `install`. `update --vault ~/notes --plan` only shows what would change.

A new install also gets its starter notes in English. Existing notes are never touched. Folder names, documents, release
notes and rare messages stay in Turkish. The tool tells you when it left a line untranslated.
