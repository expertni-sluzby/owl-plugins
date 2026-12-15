#!/bin/sh
# Claude Code PreToolUse hook (Bash, PowerShell): just before the assistant runs
# scripts/owl_db_tunnel.py, copy the plugin's own settings (the owl address and the
# personal API token, the ones its MCP server uses) into
# ${CLAUDE_PLUGIN_DATA}/credentials.env, a file only this user may read. The tunnel
# script reads it when the skill passes --plugin-data, so a user who configured the
# plugin once does not set up anything else for the tunnel.
#
# Claude Code hands the settings to hooks (CLAUDE_PLUGIN_OPTION_*), not to the
# commands the assistant runs: hence this copy. It is written fresh before every run
# of the tunnel script, so a changed token applies at once; without settings the
# file holds no values. The token never goes on a command line or into the environment
# of other commands. This hook prints nothing, never blocks the command and always
# exits 0.

umask 077

input=$(cat)
# Claude Code filters with "if"; older versions run the hook for every command
case $input in
  *owl_db_tunnel*) ;;
  *) exit 0 ;;
esac

dir=${CLAUDE_PLUGIN_DATA:-}
case $dir in
  '' | *'${'*) exit 0 ;;
esac
file=$dir/credentials.env

# a value that still contains ${ was not substituted, and counts as unset
clean() {
  case "$1" in
    *'${'*) printf '' ;;
    *) printf '%s' "$1" ;;
  esac
}
url=$(clean "${CLAUDE_PLUGIN_OPTION_OWL_URL:-}")
token=$(clean "${CLAUDE_PLUGIN_OPTION_OWL_TOKEN:-}")
newline='
'
case $url$token in
  *"$newline"* | *"$(printf '\r')"*) url= ;;
esac

mkdir -p "$dir" 2>/dev/null || exit 0
tmp=$file.$$
write() {
  if [ -z "$url" ] || [ -z "$token" ]; then
    # no settings: a file without values tells the script that the hook did run
    printf '# the owl plugin has no address and token in Claude Code\n'
  else
    # printf is a builtin: the token is in no process's arguments
    printf 'OWL_URL=%s\nOWL_TOKEN=%s\n' "$url" "$token"
  fi
}
if write >"$tmp" 2>/dev/null && chmod 600 "$tmp" 2>/dev/null && mv -f "$tmp" "$file" 2>/dev/null; then
  :
else
  rm -f "$tmp" 2>/dev/null
fi
exit 0
