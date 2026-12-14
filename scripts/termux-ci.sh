#!/data/data/com.termux/files/usr/bin/bash
# Runs inside termux/termux-docker (see .github/workflows/test.yml).
set -eu
export PYTHONUNBUFFERED=1
step() { echo "== $(date +%T) $*"; }
step "update packages"
yes | pkg update -y >/dev/null
step "install python, git, tmux"
pkg install -y python git tmux >/dev/null
cp -r /src "$HOME/zerocode"
cd "$HOME/zerocode"
python --version
step "install ZeroCode"
bash install.sh </dev/null
zerocode --doctor
step "install test tools"
pip install -q 'pytest>=8' 'pytest-asyncio>=0.24' pytest-timeout
step "run tests"
timeout 600 python -m pytest -v --timeout=90 </dev/null

step "start the installed app in a real terminal and open the menu"
tmux new-session -d -s zc -x 80 -y 30 "zerocode $HOME; sleep 30"
sleep 8
tmux capture-pane -p -t zc | tee screen.txt
grep -q "Ask anything" screen.txt
tmux send-keys -t zc C-p
sleep 3
tmux capture-pane -p -t zc | tee menu.txt
grep -q "Projects" menu.txt
tmux kill-server

# Optional, so a failure here is reported but does not fail the run.
step "build the optional DuckDuckGo library"
if timeout 900 bash install.sh --with-ddgs </dev/null >ddgs.log 2>&1 &&
        python -c 'from zerocode.tools import web; raise SystemExit(web.library() is None)'; then
    echo "DDGS_ON_TERMUX=works"
else
    echo "DDGS_ON_TERMUX=failed"
    tail -n 30 ddgs.log
fi
step "done"
echo "Termux checks passed."
