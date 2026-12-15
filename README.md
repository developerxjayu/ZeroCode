# ZeroCode

A lightweight, autonomous coding agent for the terminal, built for **Android Termux**.
It reads your project, edits files, runs commands, checks the results and keeps going
until the task is done, asking you before anything risky.

No plugins, no MCP, no desktop app. Pure Python.

## Install (Termux)

```sh
pkg install git
git clone https://github.com/developerxjayu/ZeroCode.git
cd ZeroCode
bash install.sh
zerocode                    # or: zerocode ~/Projects/my-app
```

Use the Termux build from F-Droid or GitHub; the Play Store build is outdated.
Until this branch is merged, clone with `-b feature/zerocode-agent`.

## First run

1. Press **Ctrl+P** (CTRL then P on the extra-keys row) to open the menu.
2. **Settings → API Providers**, pick Google Gemini, OpenRouter, NVIDIA or Groq
   (or **+ Add Provider** for any OpenAI-compatible endpoint) and paste your key.
3. Tick the models you want. The first one becomes current.
4. Type a request and press Enter.

## Keys

| Key | Action |
|---|---|
| Enter | Send |
| Ctrl+J | New line |
| Tab | Switch Build / Ask |
| Ctrl+R | Continue after a stop |
| Ctrl+G | Attach a file |
| Ctrl+P, or Ctrl+Home | Menu |
| Ctrl+O | Choose model |
| Ctrl+T | Thinking level |
| Ctrl+E | Show or hide the latest agent steps |
| Ctrl+N | New chat |
| Esc | Back. While the agent runs, press twice to stop it |
| Ctrl+Q | Quit |

Everything under the input box is also tappable.

**Soft keyboard:** while an app uses touch input, Termux does not open the keyboard on
tap. Use the KEYBOARD button in the Termux side drawer, or turn off
*Settings → General → Touch / mouse support* (or run `zerocode --no-mouse`).

## Thinking levels

Choosing a model fetches its details and offers the thinking levels it supports
(for example minimal, low, medium, high, extra high, max), plus **Default** and, where the
model allows it, **Off**. OpenRouter reports this itself. For Gemini, Groq and NVIDIA it
comes from the public [models.dev](https://models.dev) catalogue (a plain download, cached
for a day; nothing of yours is sent). Without either, rules based on the model name are used.

## Agent steps

The work between two pieces of answer text is folded into one line, such as
`+ 2 commands, 1 edit, 2 thoughts`. Tap it (or press Ctrl+E for the latest) to see
everything. Failures are counted on the line even while it is closed.

## Web search and fetch

- `web_search` uses **DuckDuckGo** (no key) or **Tavily**. Add a Tavily key and choose the
  service under *Settings → Web Search*. *Auto* uses Tavily when a key is saved.
- `web_fetch` reads a page or a local server as text.

DuckDuckGo sometimes refuses automated searches with a bot check (it does so to our CI
servers); ZeroCode then says so, and Tavily is the reliable choice.

DuckDuckGo needs no setup: a small built-in client is used. To use the
[`ddgs`](https://pypi.org/project/ddgs/) search library on Termux, run
`bash install.sh --with-ddgs`: part of it is written in Rust and has to be compiled on the
phone. On ordinary Linux the installer includes it.

## Help

Open the menu and choose **Help** for keys, tools, commands and current permissions.

## Modes and tools

- **Build** can `read`, `write`, `edit`, `patch`, `shell`, `glob`, `grep`, `list`, `delegate`,
  `web_search` and `web_fetch`.
- **Ask** is read-only: everything except `write`, `edit`, `patch` and `shell`. Enforced by the app.
- **Goal** has Build's tools but never asks for approval, retries without limit and has no step
  limit: it works until the goal is done or you stop it (Esc Esc). Tap the mode name to choose
  it (Tab skips it), after a warning. It is never a default, and a chat reopened later is back
  in Build. Permissions set to *Deny* still apply, and the agent still cannot open ZeroCode's
  own data (your keys). Switching away from Goal brings approvals and limits back at once.
  Goal can delete anything your Termux user can: use it in projects you have backed up.
- The model is told its mode on every message (`[Mode: …]`), so it knows after you switch.
- `delegate` starts read-only *explore* or *plan* subagents (no web access).
- `AGENTS.md` in your project (and `~/.zerocode/AGENTS.md`) is added to the instructions.

## Continue, files and keys

- **▶ Continue** appears beside the input only when a run ended early: you stopped it, retries
  ran out or the step limit was reached. Tap it (or Ctrl+R) to carry on, or type instead.
- **+** appears for models that accept images (from the provider's model list or the models.dev
  catalogue; if neither says, a name-based guess). *Choose from phone* uses `termux-storage-get`
  (`pkg install termux-api` and the Termux:API app); *Enter a file path* works without them.
  Files are copied to the project's `attachments/` folder. Images (and PDFs on OpenRouter) are
  sent to the model, small text files are quoted, others are only named. Not tested on a phone.
- **Several API keys:** *Settings → API Providers → provider → API Keys*. When a key hits a rate
  limit, runs out of credit or is rejected, the next one is used and the first rests.
- **Hard reset** (*Settings*) erases chats, settings, providers, keys and the project list, after
  confirmation. Project folders are never touched.

## Permissions

*Settings → Permissions* sets Allow / Ask / Deny. Defaults: reading, creating and editing
inside the project are allowed; shell commands, deletions, access outside the project and
destructive commands ask first. Destructive commands can never be approved for a whole
session.

Web search is allowed by default. Fetching a page asks first, because the address the model
chooses is sent to that site; fetching `localhost` or a local network address has its own
setting. A public name or redirect that leads to a private address is refused. Web text is
given to the model marked as untrusted, but a page can still try to steer it, so read what
you approve.

**The shell is not a sandbox.** ZeroCode inspects commands to decide what to ask about,
but a command can hide its intent (a script it runs can do anything your Termux user
can). Read what you approve, and think twice before setting *shell* to Allow.

## Your data

Everything is in `~/.zerocode` (inside Termux's private storage):

- `credentials.json` – API keys, mode 600. Keys are redacted from logs, tool output and errors.
- `zerocode.db` – settings, projects, chats (SQLite).
- `logs/zerocode.log` – technical log.

The agent's file tools cannot open this folder. Your code, prompts and command output are
sent to whichever provider you select.

New projects are created in `~/Projects` (changeable). ZeroCode only deletes a project
folder it created itself.

## AI Config

*Settings → AI Config* controls output tokens, context budget, compaction, maximum steps
(or Unlimited), retries and backoff, timeouts, tool-output limits, subagents, concurrency,
streaming, temperature and top-p. *Show effective configuration* prints exactly what will
be sent. Model and thinking can also be overridden per chat.

## Troubleshooting

`zerocode --doctor` prints versions and paths. If a model rejects a request parameter,
ZeroCode removes it, says so in the chat, and retries.

## Development

```sh
pip install -e '.[dev]'
python -m pytest -q
```

CI also installs and tests ZeroCode inside the Termux ARM64 container. That covers the
Termux userland, but not a physical phone: touch, the soft keyboard and the extra-keys
row still need checking on a device.

ZeroCode takes its workflow ideas from [OpenCode](https://opencode.ai); it shares no code
or branding with it.
