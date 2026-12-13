#!/data/data/com.termux/files/usr/bin/bash
# Runs inside termux/termux-docker (see .github/workflows/test.yml).
set -eu
yes | pkg update -y >/dev/null
pkg install -y python git tmux >/dev/null
cp -r /src "$HOME/zerocode"
cd "$HOME/zerocode"
python --version
bash install.sh
zerocode --doctor
pip install -q 'pytest>=8' 'pytest-asyncio>=0.24'
python -m pytest -q

echo "== start the installed app in a real terminal and open the menu =="
tmux new-session -d -s zc -x 80 -y 30 "zerocode $HOME; sleep 30"
sleep 8
tmux capture-pane -p -t zc | tee screen.txt
grep -q "Ask anything" screen.txt
tmux send-keys -t zc C-p
sleep 3
tmux capture-pane -p -t zc | tee menu.txt
grep -q "Projects" menu.txt
tmux kill-server
echo "Termux checks passed."
