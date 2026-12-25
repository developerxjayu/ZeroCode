# ZeroCode guide

Everything ZeroCode does, in one place. To install it, see the [README](../README.md).

## First run

1. Press **Ctrl+P** (CTRL then P on the extra-keys row) to open the menu.
2. **Settings → API Providers**, pick Google Gemini, OpenRouter, NVIDIA or Groq
   (or **+ Add Provider** for any OpenAI-compatible endpoint) and paste your key.
3. Tick the models you want. The first one becomes current.
4. Type a request and press Enter.

## Keys

| Key | Action |
|---|---|
| Enter | Send (or queue a follow-up while the agent works) |
| Ctrl+J | New line |
| Tab | Switch Build / Ask |
| Ctrl+R | Continue after a stop |
| Ctrl+G | Attach a file |
| Ctrl+P, or Ctrl+Home | Menu |
| Ctrl+O | Choose model |
| Ctrl+T | Thinking level |
| Ctrl+E | Show or hide the latest block of agent steps |
| Ctrl+N | New chat |
| Esc | Back. While the agent runs, press twice to stop it |
| Ctrl+Q | Quit |
| End End | Quit (End twice within 1.5 s) |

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

While the agent works, the steps between two pieces of answer text are one line, such as
`+ 2 commands, 1 edit, 2 thoughts`. When it finishes, the steps and the text written along the way
fold into **Worked for 2m 14s** above the final answer, with the list of changed files at the
bottom. Tap it (or press Ctrl+E) to open it. Failures are counted on the line even while it is closed.

Under each answer are the model, the tokens the whole task used (every step and subagent, not the
occasional context summary) and **⧉ Copy**; code blocks have their own Copy. Copying uses Termux:API when installed,
otherwise the terminal's clipboard. Rate-limit and retry warnings disappear once the model replies
again; other warnings and errors disappear when you send the next message. **↓ Latest** appears
after you scroll up, and jumps back to the newest text.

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
  `web_search`, `web_fetch`, `question`, `todo`, `github_get`, `github_api` and `gh`.
- **Ask** is read-only: everything except `write`, `edit`, `patch`, `shell`, `github_api` and `gh`.
  Enforced by the app.
- **Goal** has Build's tools but never asks for approval, retries without limit and has no step
  limit: it works until the goal is done or you stop it (Esc Esc). Tap the mode name to choose
  it (Tab skips it), after a warning. It is never a default, and a chat reopened later is back
  in Build. Permissions set to *Deny* still apply, and the agent still cannot open ZeroCode's
  own data (your keys). Switching away from Goal brings approvals and limits back at once.
  Goal can delete anything your Termux user can: use it in projects you have backed up.
- The model is told its mode on every message (`[Mode: …]`), so it knows after you switch.
- `delegate` starts read-only *explore* or *plan* subagents (no web access).
- `AGENTS.md` in your project (and `~/.zerocode/AGENTS.md`) is added to the instructions.

## Task checklist (plan)

For a task with three or more steps the agent first makes a checklist with the `todo` tool and ticks
steps off as it finishes and checks them. ZeroCode keeps the list in the chat's saved data (not in
the conversation), so **context compaction cannot lose it**, and it is sent to the model again,
after the history, on every request.

- A one-line strip above the text box shows `Plan 3/7 · current step`. Tap it for the full list
  (✓ done, ◉ working on, ○ waiting, – skipped). The list is read-only for you: to change or drop
  it, tell the agent in the chat.
- It is kept per chat: it comes back when you reopen the chat or tap its tab, and goes away with the
  chat or a hard reset. It is also available in Ask mode (it only changes ZeroCode's own notes,
  never your project) and needs no permission.
- **Goal mode** does not end while items are open: the agent is reminded up to two times, then stops
  and says which items are not done. In Build mode a plan left unfinished is shown honestly
  (`Plan 1/4` stays above the input and **▶ Continue** carries on).
- Settings → General → **Approve the plan first** (OFF by default): when the agent makes a new plan
  (or one with new work in it), a question asks "Start / Change the plan"; your answer is passed to
  the agent, and closing the question counts as *not approved*. This is a pause the agent is told
  to respect, **not** a gate the app enforces: file changes and commands still go through the normal
  permission prompts. Not used in Goal mode.
- The checklist is the agent's own record, so the app treats its wording as untrusted: your latest
  message always wins over it, and Goal mode only holds a run back for a checklist made in that run.
- The agent is told to tick an item only after a tool result showed it worked. That is a rule it
  follows, not something the app can prove, so read the list as the agent's claim.

## GitHub

The menu order is Chat, Projects, **GitHub**, Settings, Help. The GitHub popup shows your profile
once connected (name, bio, repositories, the token's access and the project's repository, read from
`git remote origin`). A white **Connect** button offers:

- **Browser login** (recommended; needs `pkg install gh`): ZeroCode runs `gh auth login --web` for
  you and answers all of gh's questions itself. It shows the one-time code with a small copy button
  beside it, an **Open browser** button and a **Cancel** button; approve it on github.com and the
  popup closes. gh works in a private folder that is deleted afterwards (also after a crash, on the next start), and the token is kept only in
  ZeroCode's own 600-mode credentials file. Without the Termux:API app, open
  github.com/login/device yourself and copy the code by hand.
- **Access token**: paste one (*github.com/settings/tokens*; classic with `repo`, or fine-grained for
  chosen repositories).
- **Use my gh login**: take the token your own `gh` is signed in with.

The agent then has `github_get` (read the REST API, also in Ask mode), `github_api` (any method)
and `gh` (the GitHub CLI, given as a list of arguments, with no shell). Git itself (clone, commit,
push) runs through the shell tool. *Shell commands may use the token* (GitHub → Permissions) is OFF
by default; turn it ON and `git` and `gh` inside shell commands sign in with the token, so
`git push` works. Be aware that then every shell command can read the token (`env`,
`echo $GH_TOKEN | rev`, …) and could send it anywhere, so use a fine-grained token limited to the
repositories you need, and only then.

- GitHub → **Permissions** holds *Read GitHub* (allowed), *Change GitHub* (asks first, showing the
  request body) and *Delete on GitHub* (asks every time, or Deny; never approved for a session).
  They are no longer in Settings → Permissions. Pushing is a shell command, so the shell setting
  decides.
- The token is stored with your API keys (mode 600), is only sent to api.github.com or handed to
  `gh`, and is redacted from everything the model sees (except through shell commands when the
  setting above is ON). `gh` runs only a fixed list of commands (`pr`, `issue`, `repo`, `release`,
  `run`, `workflow`, `api`, `search` and the like): `auth`, `config`, aliases, extensions,
  codespaces and any host other than github.com are refused. Uploading a file from outside the
  project asks first. Redirects are not followed. Unclear `gh api` flags
  are treated as a destructive change and ask every time.
- Issue and pull-request text is untrusted: it is given to the model marked as such, but it can
  still try to steer it. In Goal mode nothing asks, so be careful what you point it at.

## Questions, instructions and landscape

- The agent can ask you a question (`question` tool) with options and *Type your own answer…*.
  Esc skips it. Not available in Goal mode, which never waits for you.
- **Projects → a project → Custom Instruction** sets instructions for every chat of that project,
  kept inside ZeroCode (not a file in the project), added after any `AGENTS.md`.
- Esc Esc stops the agent wherever the focus is; Ctrl+C always does too.
- End twice (within 1.5 s) quits, the same as Ctrl+Q. In the text box the first End moves the cursor to
  the end of the line; anywhere else in the chat it goes to the newest text. A file with unsaved changes
  in the editor still asks first.

## Continue, files and keys

- The button beside the input changes with the situation: **↑** sends what you typed (Enter works
  too); **▶ Continue** shows only when a run ended early (you stopped it, retries ran out or the
  step limit was reached, or it finished with plan items open) and the box is empty, and becomes **↑** as soon as you type; while the
  agent works it is **↳ Follow up** (queues your message, sent when the run finishes; if you stop the
  run it returns to the text box, and tapping the *Queued* line takes it back) or **■ Stop** when
  the box is empty. Ctrl+R still continues.
- The **top bar** lists this project's recent chats as tabs (● working, ⚠ waiting for you, ✗ failed,
  ■ stopped); tap one to open it, **+** starts a new chat in the same project. Unsent text is kept
  per tab. You cannot switch while the agent works, and the bar hides on very short (landscape)
  screens; Ctrl+N still starts a new chat.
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

*Settings → Permissions* sets Allow / Ask / Deny (GitHub's are in the GitHub menu). Defaults: reading, creating and editing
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
can). That includes reading ZeroCode's own key file: the file tools are blocked from it and
commands that name it are refused, but no inspection can catch every way of writing a path.
Read what you approve, think twice before setting *shell* to Allow, and remember that Goal
mode approves everything.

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

## Long runs and searches

- A very long run keeps only the newest items on screen ("older items are not shown here").
  Nothing is removed from the saved chat.
- `grep` runs in a separate process and is stopped after 20 seconds, so a bad pattern cannot
  freeze the app. It says how many files it could not search (too large or binary).
- Goal mode stops if replies keep being cut off without any progress.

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
