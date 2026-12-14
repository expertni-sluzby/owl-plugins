#!/bin/sh
# Claude Code PostToolUse hook: after Write or Edit of a file named .owl-manifest.yaml,
# ask owl to check it (POST <owl>/api/manifest/validate, needs only the read scope).
#
# It never blocks work because owl cannot be reached: with no settings, no curl, neither
# jq nor python3, a network error, a timeout or any answer other than 2xx it prints
# nothing and exits 0. A 401 or 403 adds one short hint for Claude. An invalid manifest
# (or one over owl's 64 KiB limit) is reported back to Claude as
# {"decision":"block","reason":"..."}.
#
# The address and the token come from the plugin's own settings when those are set
# (CLAUDE_PLUGIN_OPTION_OWL_URL / CLAUDE_PLUGIN_OPTION_OWL_TOKEN). A value that still
# contains ${ was not substituted, and counts as unset. When either setting is unset,
# OWL_URL and OWL_TOKEN are used instead: that is the pair Grok and any other harness
# put in the environment. A configured plugin setting is never replaced by those
# variables. The address must be https://, or http:// on this machine's loopback. The
# token is handed to curl in a file readable only by this user; it is never printed
# and never on a command line.

umask 077

here=$(dirname -- "$0")
input=$(cat)

command -v curl >/dev/null 2>&1 || exit 0
if command -v jq >/dev/null 2>&1; then
  json_tool=jq
elif command -v python3 >/dev/null 2>&1 && [ -r "$here/manifest_json.py" ]; then
  json_tool=python3
else
  exit 0
fi

pyjson() {
  python3 -I "$here/manifest_json.py" "$@"
}

# --- which file was written ---------------------------------------------------------
if [ "$json_tool" = jq ]; then
  file_path=$(printf '%s' "$input" | jq -r '.tool_input.file_path // empty' 2>/dev/null)
else
  file_path=$(printf '%s' "$input" | pyjson path 2>/dev/null)
fi

[ -n "$file_path" ] || exit 0
[ "$(basename -- "$file_path")" = ".owl-manifest.yaml" ] || exit 0
# a symlink could point at any file on this machine: never send one
[ -L "$file_path" ] && exit 0
[ -f "$file_path" ] && [ -r "$file_path" ] || exit 0

# --- where owl is: plugin settings, then OWL_URL / OWL_TOKEN ------------------------
# a value that still contains ${ was not substituted by this harness
clean() {
  case "$1" in
    *'${'*) printf '' ;;
    *) printf '%s' "$1" ;;
  esac
}
owl_url=$(clean "${CLAUDE_PLUGIN_OPTION_OWL_URL:-}")
owl_token=$(clean "${CLAUDE_PLUGIN_OPTION_OWL_TOKEN:-}")
if [ -z "$owl_url" ] || [ -z "$owl_token" ]; then
  owl_url=$(clean "${OWL_URL:-}")
  owl_token=$(clean "${OWL_TOKEN:-}")
fi
[ -n "$owl_url" ] && [ -n "$owl_token" ] || exit 0
while [ "${owl_url%/}" != "$owl_url" ]; do owl_url=${owl_url%/}; done

case "$owl_url" in
  *@*|*[[:space:]]*) exit 0 ;;  # user info or spaces: not an address this hook sends to
esac
# the scheme and host compare without case: HTTPS:// is https://
lower_url=$(printf '%s' "$owl_url" | LC_ALL=C tr '[:upper:]' '[:lower:]')
case "$lower_url" in
  https://?*) protocols='=https' ;;
  http://127.0.0.1|http://127.0.0.1[:/]*|http://localhost|http://localhost[:/]*|http://\[::1\]|http://\[::1\][:/]*)
    protocols='=http,https' ;;
  *)  # never send the token in clear text to another machine
    hint="owl: the address must start with https:// (or http:// on this machine's loopback), so the manifest was not checked. In Claude Code fix it with /plugin configure owl@owl-plugins; otherwise set OWL_URL."
    if [ "$json_tool" = jq ]; then
      jq -n --arg c "$hint" '{hookSpecificOutput: {hookEventName: "PostToolUse", additionalContext: $c}}'
    else
      pyjson hint "$hint"
    fi
    exit 0 ;;
esac

# --- owl's own limit: 64 KiB ----------------------------------------------------------
size=$(wc -c <"$file_path" 2>/dev/null | tr -d ' ') || exit 0
if [ -n "$size" ] && [ "$size" -gt 65536 ]; then
  reason="owl: the manifest is $size bytes; owl reads at most 64 KiB (65536 bytes), so it was not sent for checking. Make it smaller."
  if [ "$json_tool" = jq ]; then
    jq -n --arg r "$reason" '{decision: "block", reason: $r}'
  else
    pyjson block "$reason"
  fi
  exit 0
fi

work=$(mktemp -d 2>/dev/null) || exit 0
trap 'rm -rf "$work"' EXIT HUP INT TERM

# --- the request body: {"content": "<the file>"} ------------------------------------
if [ "$json_tool" = jq ]; then
  jq -Rs '{content: .}' <"$file_path" >"$work/body" 2>/dev/null || exit 0
else
  pyjson body "$file_path" >"$work/body" 2>/dev/null || exit 0
fi

printf 'Authorization: Bearer %s\n' "$owl_token" >"$work/headers"

status=$(curl -q -g -s -m 10 --proto "$protocols" -o "$work/response" -w '%{http_code}' \
  -X POST \
  -H @"$work/headers" \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json' \
  --data-binary @"$work/body" \
  "$owl_url/api/manifest/validate" 2>/dev/null) || exit 0

case "$status" in
  401|403)
    hint="owl refused the manifest check ($status): the token is missing, wrong, expired, suspended or revoked, or lacks the read scope. In Claude Code set a new one with /plugin configure owl@owl-plugins; otherwise set OWL_TOKEN. The manifest itself was not checked."
    if [ "$json_tool" = jq ]; then
      jq -n --arg c "$hint" '{hookSpecificOutput: {hookEventName: "PostToolUse", additionalContext: $c}}'
    else
      pyjson hint "$hint"
    fi
    exit 0
    ;;
  2??) ;;
  *) exit 0 ;;
esac

# --- the verdict --------------------------------------------------------------------
if [ "$json_tool" = jq ]; then
  jq -c '
    if (.valid | type) != "boolean" or .valid then empty
    else {decision: "block",
          reason: ("owl: the manifest does not validate: "
                   + ([(.errors // [])[]
                       | ((if (.path // "") == "" then "(whole file)" else (.path | tostring) end)
                          + (if .line != null then " (line \(.line))" else "" end)
                          + " " + (.message // "" | tostring))]
                      | join("; ")))}
    end' "$work/response" 2>/dev/null
else
  pyjson verdict "$work/response" 2>/dev/null
fi
exit 0
