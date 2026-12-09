#!/bin/sh
# Opens a Terminal running Claude Code so the only thing left is: type /mcp, pick the connector, Reconnect.
# A connector can say "Invalid access token" while listed as connected; /mcp -> Reconnect fixes it.
osascript -e 'tell application "Terminal" to do script "claude"' -e 'tell application "Terminal" to activate' >/dev/null
echo "opened Claude Code for reconnecting $1"
