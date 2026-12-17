#!/bin/bash
# claude-router-live: Claude Code (top) + live router feed (bottom pane).
# Close Claude Code normally; the watch pane dies with the session.
set -u
SESSION="cr-live"
if tmux has-session -t "$SESSION" 2>/dev/null; then
    exec tmux attach -t "$SESSION"
fi
tmux new-session -d -s "$SESSION" -c "$HOME"
tmux send-keys -t "$SESSION":0.0 "claude --settings $HOME/.claude/router-settings.json" Enter
tmux split-window -v -t "$SESSION":0 -l 8 \
    "tail -n 40 -f $HOME/vllm-sr-stack/.vllm-sr/logs/vllm-sr/router.log | python3 -u $HOME/vllm-sr-stack/vsr_watch.py"
tmux select-pane -t "$SESSION":0.0
exec tmux attach -t "$SESSION"
