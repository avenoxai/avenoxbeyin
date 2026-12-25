# Three proposals for 3.39.0, one page to decide

Each part is its own folder under `extras/`, with its own tests. Nothing in Beyin itself changed, so any part can be left
out by dropping its folder, its test file and its link in `README.md`.

| | MCP server | Import of old notes | English first steps |
| --- | --- | --- | --- |
| Folder | `extras/mcp` | `extras/ice-aktarma` | `extras/english` |
| **Recommendation** | **Yes** | **Yes** | **Not now** |
| Program / README / test lines | 274 / 54 / 133 | 311 / 47 / 162 | 198 / 18 / 61 |
| Tests | 6 | 4 | 1 |
| Shared lines changed | 0 | 0 | 0 |
| Needs | Beyin 3.37.0 | Beyin 3.37.0 | the full repository |

## MCP server: yes

**What a user gets.** They ask Claude Desktop, Cursor or Gemini CLI about their notes, and say "note this down" there.
Today only coding agents reach the vault.

**Why yes.** It is one file without an account, key, port or package. It can only add notes, never change or remove one.
Private notes, local folders, daily logs and notes with a known secret pattern are not given out.

**Later care.** It calls about ten internal functions of Beyin. If one is renamed, its test fails. The apps may move their
settings files, which changes one table in the README.

**Risk to accept.** The app sends what it finds to its own company, and a note saved from an app is trusted like any other
note. The README says both.

**Install.** 1. Download `beyin_mcp.py`. 2. Run it with `--vault ~/Beynim --ayar`. 3. Paste the printed text into the
settings file of the app and restart the app.

## Import of old notes: yes

**What a user gets.** A new user starts with their Notion, Google Keep, ChatGPT, Claude or plain text notes instead of an
empty vault, and finds them by search at once.

**Why yes.** It answers the empty vault of the first day. It shows a list first and writes only with `--yaz`, into one new
folder that is easy to remove. Notes come whole. Chats bring only the user's own words, marked untrusted, so they are not
found by search until the agent has gone through them with the user.

**Later care.** This is the part most likely to need repair, because four companies can change their export format at any
time. All test exports are synthetic. **Try one real Notion and one real ChatGPT export before the release.**

**Install.** 1. Download the export and `aktar.py`. 2. Run `aktar.py export.zip --vault ~/Beynim` and read the list. 3. Run
it again with `--yaz`.

## English first steps: not now

**What a user gets.** Install, health check, sync and update in English, and English starter notes.

**Why not now.** It is correct today, but it translates sentences that change often: 28 of the 99 sentences in the original
proposal changed between 3.36.0 and 3.37.0. A changed sentence falls back to Turkish with a notice, so nothing breaks, but someone has to follow every release.
Documents, folder names and release notes stay Turkish. The agent already answers in the user's language.

**Say yes if** people who do not read Turkish are asking for Beyin. Then take it as it is.

**Install.** 1. Clone the repository. 2. Run `extras/english/beyin_en.py install --vault ~/notes`. 3. Open the folder in
Claude Code or Codex and send a message.
