# ZeroCode

A small coding agent for the terminal, made for **Android Termux**. Tell it what you want:
it reads your project, edits files, runs commands, checks the results and keeps going,
asking you before anything risky.

Works with Google Gemini, OpenRouter, NVIDIA, Groq or any OpenAI-compatible API. You bring
your own key.

## Install on Termux

1. Install Termux from [F-Droid](https://f-droid.org/packages/com.termux/) or
   [GitHub](https://github.com/termux/termux-app/releases). The Play Store build is outdated.
2. Open Termux and run:

```sh
pkg update && pkg upgrade
pkg install git
git clone https://github.com/developerxjayu/ZeroCode.git
cd ZeroCode
bash install.sh
```

3. Start it:

```sh
zerocode                        # in the current folder
zerocode ~/Projects/my-app      # or in a project folder
```

To update later: `cd ~/ZeroCode && git pull && bash install.sh`

## Setup

1. Open the menu with **Ctrl+P** (tap CTRL on the Termux extra-keys row, then P).
2. Go to **Settings → API Providers**, pick a provider and paste your API key.
3. Tick the models you want. The first one becomes the current model.
4. Type a task and press **Enter**.

Handy keys: **Tab** switches Build / Ask, **Esc Esc** stops the agent, **Ctrl+Q** (or End
twice) quits. If the keyboard does not open on tap, use the KEYBOARD button in the Termux
side drawer.

Optional: `pkg install gh` for GitHub browser login, and `pkg install termux-api` with the
Termux:API app to attach files from your phone.

More detail (modes, permissions, GitHub, web search, your data): [the guide](docs/GUIDE.md).

## Thank you

Thank you for using ZeroCode. It is built with [Textual](https://textual.textualize.io) and
[HTTPX](https://www.python-httpx.org), and its workflow takes ideas from
[OpenCode](https://opencode.ai) and
[opencode-termux](https://github.com/Hope2333/opencode-termux), without sharing their code or
branding. If something breaks or feels awkward, please open an issue.
