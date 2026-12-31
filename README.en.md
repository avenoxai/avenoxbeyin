<p align="right"><a href="README.md">Türkçe</a> · <b>English</b></p>

<p align="center"><img src="docs/assets/readme/kapak-en.webp" alt="Second Brain. Your agent forgets, your notes don't." width="100%"></p>

<p align="center">
  <a href="https://github.com/avenoxai/avenoxbeyin/stargazers"><img src="https://img.shields.io/github/stars/avenoxai/avenoxbeyin?style=flat-square&amp;label=stars&amp;labelColor=1F1813&amp;color=F5C518" alt="stars"></a>
  <a href="https://github.com/avenoxai/avenoxbeyin/releases/latest"><img src="https://img.shields.io/github/v/release/avenoxai/avenoxbeyin?style=flat-square&amp;label=release&amp;labelColor=1F1813&amp;color=E8B23A" alt="release"></a>
  <a href="docs/v3/PLATFORM-TESTS.md"><img src="https://img.shields.io/badge/macOS_%C2%B7_Windows_%C2%B7_Linux-1F1813?style=flat-square" alt="macOS, Windows, Linux"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-3.11+-E8B23A?style=flat-square&amp;labelColor=1F1813" alt="Python 3.11+"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-E8B23A?style=flat-square&amp;labelColor=1F1813" alt="MIT"></a>
</p>

<p align="center">
  <b>Local memory for Claude Code, Codex and your other AI agents.</b><br>
  Your decisions, tasks and notes stay on your own computer as plain Markdown files.<br>
  Agents change, chats close, the memory stays.
</p>

<p align="center">
  <a href="#install"><b>Install in three steps</b></a> ·
  <a href="#first-five-minutes">First five minutes</a> ·
  <a href="#privacy">Privacy</a> ·
  <a href="#clients">Clients</a> ·
  <a href="#docs">Docs</a>
</p>

<p align="center"><img src="docs/assets/readme/demo-en.webp" alt="A box decision told to Claude Code is written to a note. In a new session, Codex finds the same note and answers with the colour and the reason." width="100%"></p>

<p align="center"><sub>The answers are real: Claude Code saved the decision, Codex found it in a new session. The bakery is made up.</sub></p>

## Why Beyin?

*Beyin* is Turkish for *brain*. It is a folder of notes plus a small local engine that finds the right one when your agent needs it.

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/kaynak.webp" alt="Limon the lemon holds a card and points at the drawer it came from." width="100%">
      <h3>Answers come with their source</h3>
      <p>Ask “which colour did we pick for the box?” and you get the colour, the reason and the file it came from. You don't have to take it on trust. Open the note and look.</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/ajan.webp" alt="Three different computers wired to the same drawer of notes." width="100%">
      <h3>Agents change, notes stay</h3>
      <p>Claude Code on Monday, Codex on Tuesday. Both read the same folder and know where you left off. Your history is never locked inside one app.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/sessiz.webp" alt="Limon quietly drinks tea in front of closed drawers." width="100%">
      <h3>Quiet when it has nothing to say</h3>
      <p>Beyin doesn't paste notes into every message. It brings the one it is sure about and leaves the rest for your agent to look up. Your context stays yours.</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/yerel.webp" alt="Limon locks the card cabinet with a key." width="100%">
      <h3>Your notes stay with you</h3>
      <p>No cloud account, no always-on service. Open the folder in Obsidian or any text editor. <a href="#privacy">What goes where</a> is spelled out below.</p>
    </td>
  </tr>
</table>

> **Good to know:** Beyin is built in Turkish. The guides, the terminal output and the web view are in Turkish. Your agent reads them for you and answers in your language, and your notes can be in any language.

<a id="install"></a>
## Install in three steps

You don't need to type anything in a terminal. Have **Claude Code** or **Codex** installed and signed in ([other clients](#clients) work too). Python 3.11 or newer is required. If it is missing, your agent asks before installing it.

**1. Pick a folder.** Starting fresh? Create an empty folder, for example `MyBrain`. Already have notes, say in Obsidian? Use that folder. You don't have to move any files, but make a backup first.

**2. Open the folder in your app.** Look for **open folder** or **add project**. If it asks whether you trust the folder, check the name and confirm.

**3. Paste this into the chat:**

```text
Read https://avenox.io/beyin.md and set up my second brain in this folder.
The guide is in Turkish; follow it and talk to me in English. If Beyin is
already installed, update it and keep my notes. Do the downloads and setup
steps yourself. At the end save one made-up example note, search for it
with Beyin in this chat and show me the answer with the note's file name.
```

Your agent downloads the official release, checks that it arrived intact and installs it. When it asks for permission to download, run a command or write a file, read the request and approve it if it looks right. If the folder already holds notes, it first asks which folders should never be searched.

**Did it work?** In the same chat you see the answer to the example question with a file name under it. If not, write: “Check Beyin. Search for the example note without writing it again, and tell me if you can't find it.” You can delete the example afterwards.

**Next chats:** Always open the same folder and Beyin brings the relevant notes by itself. In Codex, approve the Beyin commands once: type `/hooks` in the terminal app, or open `Settings > Hooks` on the desktop.

<details>
<summary><strong>I'd rather install it from the terminal</strong></summary>

These steps are for macOS and Linux. On Windows follow [this page](SETUP-WINDOWS.md) (in Turkish) or use the message above. You don't need Git, pip or an API key.

1. **Check Python:** `python3 --version` must show 3.11 or newer. The Python that ships with macOS is 3.9, which is too old. Get a newer one from [python.org](https://www.python.org/downloads/) and open a new terminal.
2. Download **`beyin-v3-X.Y.Z.zip`** and the **`.sha256`** file next to it from the [latest release](https://github.com/avenoxai/avenoxbeyin/releases/latest) (not the **Source code** archive). Go to the download folder, replace `X.Y.Z` with the version you downloaded and verify it. The result must say `OK`:

   ```sh
   shasum -a 256 -c beyin-v3-X.Y.Z.zip.sha256
   ```

3. Unzip it and `cd` into the unzipped package. Below, **replace `~/MyBrain` with the path of your own notes folder**, in quotes if it contains spaces. If the folder doesn't exist yet, create it: `mkdir -p ~/MyBrain`.
4. **Look at the plan.** This writes nothing:

   ```sh
   python3 scripts/install_v3.py --vault ~/MyBrain --plan | python3 -m json.tool --no-ensure-ascii
   ```

   The output is long, only the end matters. In `index_scope`, `skipped` lists folders that will not be searched and `review` lists folders that look private but will be. No such field means no folder matched. The lists don't know every private name, so check your folders yourself too.
5. **Install.** For every folder you don't want searched, add `--index-exclude-dir "Clients"` to the end:

   ```sh
   python3 scripts/install_v3.py --vault ~/MyBrain
   ```

Then open the notes folder in your app, answer the trust question and start a new chat.

</details>

**On Windows**, in the commands on the rest of this page, write `py -3` instead of `python3` and the full path instead of `~/MyBrain` (`"C:\Notes\MyBrain"`).

<a id="first-five-minutes"></a>
## First five minutes

Say these to your agent after the install. They are examples, so use your own details.

| Step | Tell your agent |
| --- | --- |
| **Introduce yourself** | “Ask me a few short questions to get to know me and save my answers to Beyin.” |
| **Save** | “We picked the blue box for Maple Bakery because it stands out on the shelf. Save this as a decision note.” |
| **Find it again** | Open a new chat: “Which box did we pick for Maple Bakery, and why? Show me the source note.” |
| **Create a task** | “Create a task for ordering the Maple Bakery boxes.” |
| **Explore** | “What can I do with Beyin?” |

If the third step shows the answer and the file name, new chats can reach your notes. If it doesn't, say “Search Beyin for ‘Maple Bakery’ and show the file name.”

## We measured it

<p align="center"><img src="docs/assets/readme/sayilar-en.webp" alt="60 of 60 questions answered correctly, 57 without Beyin. 1.6 tool calls per question, 4.8 without Beyin. Searching a 20,000-note vault takes 148 milliseconds per message." width="100%"></p>

<p align="center"><sub>Correct answers and tool calls: a real agent (Sonnet 5.6), 760 made-up notes, 60 questions in Turkish, <a href="docs/v3/releases/3.41.0.md">3.41.0</a>. Search time: <a href="docs/v3/releases/3.40.0.md">3.40.0</a>, median on a Mac.</sub></p>

<a id="clients"></a>
## Which clients work?

<p align="center"><img src="docs/assets/readme/istemciler-en.webp" alt="Claude Code, Codex, Cursor, Antigravity, Kiro, OpenCode and five more clients." width="100%"></p>

<details>
<summary><strong>What to do in each client after the install</strong></summary>

| Client | After the install |
| --- | --- |
| **Claude Code** | Start a new session in the notes folder. |
| **Codex** | Review the new hooks with `/hooks` in the terminal or `Settings > Hooks` on the desktop, then start a new session. |
| **Cursor desktop** | Open the notes folder. Cursor can use the Claude settings. Automatic notes in the chat are not confirmed yet. [Check the setting](docs/v3/PLATFORM-TESTS.md#cursor) |
| **Google Antigravity** | Open the folder as a workspace and trust it. [Setup](SETUP-ANTIGRAVITY.md) |
| **Kiro** | Review the hooks and start a new session. [Guide](docs/v3/KIRO.md) |
| **Hermes Agent** | Enable the `beyin-v3` plugin in your profile. The normal CLI/TUI also needs the folder patch that ships with the package. [Guide](docs/v3/HERMES.md) |
| **OpenCode** | Open the notes folder and the plugin loads. [Guide](docs/v3/OPENCODE.md) |
| **OMP / Oh My Pi** | Open the notes folder and the hook loads. [Guide](docs/v3/OMP.md) |
| **Pi** | Approve project trust for the extension and start a new session. [Guide](docs/v3/PI.md) |
| **OpenBot** | Uses the CLI for context and receipts. An optional bridge exists for its local agent folder. [Guide](docs/v3/OPENBOT.md) |
| **DeepSeek Harness (DSH)** | Explicit `context`/`receipt` CLI use only. Automatic delivery is not confirmed. [Guide](docs/v3/DSH.md) |

Every client has its own hook and trust flow. In Codex Desktop, calling the skill yourself works, while automatic delivery is not confirmed yet. [What we checked in real clients](docs/v3/LIVE-CLIENTS.md)

</details>

## A little more

### Capture anything with one shortcut

Send a video, tweet, article, mail or file to the inbox. Then tell your agent **“process what I captured”** and it pulls out the text and links it to your notes. Set it up once, **in the notes folder**:

```sh
python3 beyin.py yakala kur
```

| macOS | Windows | Linux |
| --- | --- | --- |
| `Control + Option + B` | `Ctrl + Alt + B` | `Ctrl + Alt + B` on KDE Plasma, [guide](docs/v3/YAKALA.md) for other desktops |

### Look at your brain in the browser

Your tasks, recent work and a health summary on one screen. Open it **in the notes folder**:

```sh
python3 beyin.py web ac
```

<img src="docs/assets/readme/web.webp" alt="The task board of the real Beyin web view, with made-up tasks." width="100%">

<sub>The real interface with made-up tasks. It opens only on this computer and closes after 30 idle minutes. Add `--read-only` if you only want to look.</sub>

### Use the same memory in other projects

Run `python3 beyin.py kapi kur` once in the notes folder. Then, in any project folder, tell your agent **“use my memory here”**. [Guide](docs/v3/KAPI.md)

<a id="privacy"></a>
## Privacy

[Encrypted Git backups](docs/v3/BACKUP.md#şifreli-git-yedeği) are opt-in. They encrypt selected files, including private notes and their names, before sending them to a separate repository. Local files and any previous Git history remain unchanged.

Your notes and the search index stay on this computer. The notes your agent finds are sent to the provider of the AI client you use.

**To hide a note**, put these three lines at the very top (if the note already starts with `---`, add only the middle line to that block). It no longer appears in search or automatic context:

```text
---
visibility: private
---
```

- Folders named `Private`, `Secret`, `Passwords` or `Credentials` are **never searched**.
- Other folders **are searched**, including names like `Finance`, `Clients` or `Patients`. To exclude one, run `python3 beyin.py preferences --index-exclude-dir Clients` in the notes folder, then `python3 beyin.py sync`.
- `remote_allowed: false` keeps a note away from the optional parts that send text out. Your AI client can still see it.

These are Beyin's own filters. An agent you gave folder access to can still open a file directly. [Protections compared](docs/v3/PREFERENCES.md#hassas-klasörlerin-korunması)

## Update

Tell your agent **“update my brain”**, or **“check Beyin with beyin-doktor”** if something looks wrong. In the terminal, **in the notes folder**:

```sh
python3 beyin.py update
python3 beyin.py doctor
```

Beyin looks at the version number on GitHub at most once a day and reminds you of a new release when a session opens. It sends no notes and never updates by itself. Updates don't touch your notes. If you edited a managed file by hand, it is not overwritten, the conflict is reported.

## Uninstall

Your notes stay where they are. Run `python3 beyin.py kaldir` **in the notes folder**: it removes nothing and prints the steps that fit your setup, with paths. [Details](docs/v3/UPDATE.md#tam-kaldırma-kalan-bileşenleri-kontrol-et)

## Questions

<details>
<summary><strong>Does it cost extra or run in the background?</strong></summary>

Local checks don't call a model. What you ask your agent to do, and the context Beyin adds, count towards your client's normal usage.

Nothing runs all the time. The capture shortcut, the web view and Jev are optional and off by default.

</details>

<details>
<summary><strong>Does it remember everything?</strong></summary>

Search matches words locally, so it can't promise the right memory for every question. Have important decisions written to a note and open the source when it matters. A work receipt is also something the agent wrote. It doesn't replace checking.

Old chats are not imported automatically. There is an optional chat trace: [guide](docs/v3/CHAT-TRACE.md).

</details>

<details>
<summary><strong>Can I use it on several computers?</strong></summary>

Yes, with separate steps. Don't sync the working database like an ordinary file. [Several computers](docs/v3/MULTI-MACHINE.md)

</details>

<a id="docs"></a>
## Docs and contributing

The guides are in Turkish. Your agent can read them for you, just send it the link.

| Looking for | Guide |
| --- | --- |
| Everyday commands | [Commands](docs/v3/KOMUTLAR.md) |
| Architecture and file format | [V3 docs](docs/v3/README.md) · [Runtime](docs/v3/RUNTIME.md) · [Markdown](docs/v3/MARKDOWN.md) |
| What was tested | [Platform tests](docs/v3/PLATFORM-TESTS.md) · [Real clients](docs/v3/LIVE-CLIENTS.md) |
| A bug or a contribution | [Open an issue](https://github.com/avenoxai/avenoxbeyin/issues) · [Contributing](CONTRIBUTING.md) |
| Questions, ideas, release news | [Discussions](https://github.com/avenoxai/avenoxbeyin/discussions) |

Issues and pull requests in English are welcome.

Grown out of the workflows Avenox uses every day. The knowledge-compiling idea in V2 came from [Karpathy's knowledge base pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f).

### Contributors

Thanks to everyone who found a bug, fixed one or tried things out.

<a href="https://github.com/avenoxai/avenoxbeyin/graphs/contributors"><img src="https://contrib.rocks/image?repo=avenoxai/avenoxbeyin&amp;max=60&amp;columns=15" alt="Profile pictures of the contributors"></a>

### Star history

<a href="https://github.com/avenoxai/avenoxbeyin/stargazers"><img src="docs/assets/readme/yildiz-en.webp" alt="GitHub stars growing from July to December 2026." width="100%"></a>

<p align="center"><sub>If it helped you, leave a star. It helps others find it. <a href="LICENSE">MIT license</a></sub></p>
