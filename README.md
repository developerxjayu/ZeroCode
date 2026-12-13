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
| Ctrl+P, or Ctrl+Home | Menu |
| Ctrl+O | Choose model |
| Ctrl+T | Thinking on/off and level |
| Ctrl+N | New chat |
| Esc | Back. While the agent runs, press twice to stop it |
| Ctrl+Q | Quit |

Everything under the input box is also tappable.

**Soft keyboard:** while an app uses touch input, Termux does not open the keyboard on
tap. Use the KEYBOARD button in the Termux side drawer, or turn off
*Settings → General → Touch / mouse support* (or run `zerocode --no-mouse`).

## Modes and tools

- **Build** can `read`, `write`, `edit`, `patch`, `shell`, `glob`, `grep`, `list` and `delegate`.
- **Ask** is read-only: `read`, `glob`, `grep`, `list`, `delegate`. Enforced by the app.
- `delegate` starts read-only *explore* or *plan* subagents.
- `AGENTS.md` in your project (and `~/.zerocode/AGENTS.md`) is added to the instructions.

## Permissions

*Settings → Permissions* sets Allow / Ask / Deny. Defaults: reading, creating and editing
inside the project are allowed; shell commands, deletions, access outside the project and
destructive commands ask first. Destructive commands can never be approved for a whole
session.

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
