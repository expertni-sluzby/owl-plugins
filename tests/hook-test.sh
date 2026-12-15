#!/bin/sh
# Tests scripts/validate-manifest.sh against a local stub of owl (tests/stub_owl.py).
# Needs python3, curl and jq on this machine. Nothing leaves 127.0.0.1.
# Usage: sh tests/hook-test.sh
set -u

here=$(cd "$(dirname "$0")" && pwd)
hook="$here/../scripts/validate-manifest.sh"
port=${STUB_PORT:-18765}
work=$(mktemp -d)
python3 -I "$here/stub_owl.py" "$port" "$work/received" &
stub=$!
trap 'kill "$stub" 2>/dev/null; rm -rf "$work"' EXIT HUP INT TERM

# wait until the stub answers
i=0
until curl -s -o /dev/null -X POST "http://127.0.0.1:$port/" 2>/dev/null; do
  i=$((i + 1)); [ "$i" -gt 50 ] && { echo "stub did not start"; exit 1; }
  sleep 0.1
done

# a PATH with the basic tools only: with jq + python3, with python3 only, with neither
mk_bin() {
  dir="$work/$1"; shift
  mkdir -p "$dir"
  for tool in sh cat curl basename dirname mktemp rm wc tr printf "$@"; do
    found=$(command -v "$tool" 2>/dev/null) || continue
    case "$found" in /*) ln -sf "$found" "$dir/$tool" ;; esac
  done
}
mk_bin bin-jq jq python3
mk_bin bin-py python3
mk_bin bin-none

mkdir -p "$work/repo"
cat >"$work/repo/.owl-manifest.yaml" <<'EOF'
kind: Project
metadata:
  name: shop
EOF
cat >"$work/repo/bad.yaml" <<'EOF'
INVALID but not a manifest file name
EOF
mkdir -p "$work/repo2"
cat >"$work/repo2/.owl-manifest.yaml" <<'EOF'
# INVALID
kind: Project
EOF

failures=0
# run <name> <bin dir> <file> <url> <token> <expected: empty|block|hint>
run() {
  r_name=$1 r_bin=$2 r_file=$3 r_url=$4 r_token=$5 r_expect=$6
  rm -f "$work/received"
  out=$(printf '{"tool_name":"Write","tool_input":{"file_path":"%s"}}' "$r_file" |
    env -i PATH="$work/$r_bin" HOME="$work" \
      CLAUDE_PLUGIN_OPTION_OWL_URL="$r_url" CLAUDE_PLUGIN_OPTION_OWL_TOKEN="$r_token" \
      "$work/$r_bin/sh" "$hook" 2>"$work/stderr")
  code=$?
  ok=yes
  [ "$code" -eq 0 ] || ok="no (exit $code)"
  [ -s "$work/stderr" ] && ok="no (stderr: $(cat "$work/stderr"))"
  case "$out" in *owl_pat_*) ok="no (the token was printed)" ;; esac
  case "$r_expect" in
    empty) [ -z "$out" ] || ok="no (output: $out)" ;;
    block)
      [ -n "$out" ] && printf '%s' "$out" | jq -e '.decision == "block"
        and (.reason | startswith("owl: the manifest does not validate: "))
        and (.reason | contains("/spec/apps/0/port (line 9) port is required"))
        and (.reason | contains("(whole file) a whole-file problem."))' >/dev/null 2>&1 ||
        ok="no (output: $out)" ;;
    hint)
      [ -n "$out" ] && printf '%s' "$out" | jq -e '.hookSpecificOutput.hookEventName == "PostToolUse"
        and (.hookSpecificOutput.additionalContext | contains("refused the manifest check"))' >/dev/null 2>&1 ||
        ok="no (output: $out)" ;;
  esac
  if [ "$ok" = yes ]; then echo "ok   $r_name"; else echo "FAIL $r_name: $ok"; failures=$((failures + 1)); fi
}

good="$work/repo/.owl-manifest.yaml"
bad="$work/repo2/.owl-manifest.yaml"
url="http://127.0.0.1:$port"

for bin in bin-jq bin-py; do
  run "$bin: valid manifest -> nothing" "$bin" "$good" "$url" owl_pat_test_ok empty
  if cmp -s "$good" "$work/received"; then echo "ok   $bin: owl received the file unchanged"
  else echo "FAIL $bin: owl did not receive the file unchanged"; failures=$((failures + 1)); fi
  run "$bin: invalid manifest -> block" "$bin" "$bad" "$url" owl_pat_test_ok block
  run "$bin: 401 -> hint" "$bin" "$good" "$url" owl_pat_test_401 hint
  run "$bin: 403 -> hint" "$bin" "$good" "$url" owl_pat_test_403 hint
  run "$bin: 500 -> nothing" "$bin" "$good" "$url" owl_pat_test_500 empty
  run "$bin: unreachable owl -> nothing" "$bin" "$good" "http://127.0.0.1:9" owl_pat_test_ok empty
  run "$bin: other file name -> nothing" "$bin" "$work/repo/bad.yaml" "$url" owl_pat_test_ok empty
  run "$bin: no address -> nothing" "$bin" "$bad" "" owl_pat_test_ok empty
  run "$bin: trailing slash in the address" "$bin" "$bad" "$url/" owl_pat_test_ok block
done
run "neither jq nor python3 -> nothing" bin-none "$bad" "$url" owl_pat_test_ok empty

# --- hardening -------------------------------------------------------------------
# check <name> <expected: empty|block|big> <received: none|any> [env assignments...]: runs the hook
# (jq unless C_BIN is set) on the invalid manifest unless FILE is set; "none" also checks that owl
# received nothing
check() {
  c_name=$1 c_expect=$2 c_received=$3; shift 3
  rm -f "$work/received"
  out=$(printf '{"tool_input":{"file_path":"%s"}}' "${FILE:-$bad}" |
    env -i PATH="$work/${C_BIN:-bin-jq}" HOME="${C_HOME:-$work}" "$@" "$work/${C_BIN:-bin-jq}/sh" "$hook" 2>/dev/null)
  ok=yes
  case "$c_expect" in
    empty) [ -z "$out" ] || ok="no (output: $out)" ;;
    block) [ -n "$out" ] && printf '%s' "$out" | jq -e '.decision == "block" and (.reason | contains("does not validate"))' >/dev/null 2>&1 || ok="no (output: $out)" ;;
    address) [ -n "$out" ] && printf '%s' "$out" | jq -e '.hookSpecificOutput.additionalContext | contains("must start with https://")' >/dev/null 2>&1 || ok="no (output: $out)" ;;
    big) [ -n "$out" ] && printf '%s' "$out" | jq -e '.decision == "block" and (.reason | contains("64 KiB"))' >/dev/null 2>&1 || ok="no (output: $out)" ;;
  esac
  if [ "$c_received" = none ] && [ -e "$work/received" ]; then ok="no (owl received the file)"; fi
  if [ "$ok" = yes ]; then echo "ok   $c_name"; else echo "FAIL $c_name: $ok"; failures=$((failures + 1)); fi
}
tok=CLAUDE_PLUGIN_OPTION_OWL_TOKEN=owl_pat_test_ok

check "OWL_URL and OWL_TOKEN are used when the plugin has no settings" block any OWL_URL="$url" OWL_TOKEN=owl_pat_test_ok
check "plugin settings win over OWL_URL and OWL_TOKEN" block any \
  CLAUDE_PLUGIN_OPTION_OWL_URL="$url" "$tok" OWL_URL="http://127.0.0.1:9" OWL_TOKEN=owl_pat_other
check "an unsubstituted plugin setting falls back to OWL_URL" block any \
  'CLAUDE_PLUGIN_OPTION_OWL_URL=${user_config.owl_url}' \
  'CLAUDE_PLUGIN_OPTION_OWL_TOKEN=${user_config.owl_token}' \
  OWL_URL="$url" OWL_TOKEN=owl_pat_test_ok
check "settings address without the settings token -> nothing" empty none CLAUDE_PLUGIN_OPTION_OWL_URL="$url" OWL_TOKEN=owl_pat_test_ok
check "http://localhost is allowed" block any CLAUDE_PLUGIN_OPTION_OWL_URL="http://localhost:$port" "$tok"
check "http to a name that is not the loopback list -> hint, nothing sent" address none CLAUDE_PLUGIN_OPTION_OWL_URL="http://localhost.:$port" "$tok"
check "an address with user info -> nothing sent" empty none CLAUDE_PLUGIN_OPTION_OWL_URL="http://127.0.0.1:1@127.0.0.1:$port" "$tok"
check "another scheme -> hint, nothing sent" address none CLAUDE_PLUGIN_OPTION_OWL_URL="ftp://127.0.0.1:$port" "$tok"
check "https to nothing listening -> nothing" empty none CLAUDE_PLUGIN_OPTION_OWL_URL="https://127.0.0.1:9" "$tok"
check "an uppercase scheme and host are read without case" block any CLAUDE_PLUGIN_OPTION_OWL_URL="HTTP://LOCALHOST:$port" "$tok"
C_BIN=bin-py check "bin-py: another scheme -> hint, nothing sent" address none CLAUDE_PLUGIN_OPTION_OWL_URL="ftp://127.0.0.1:$port" "$tok"
check "braces in the address are not expanded by curl" empty none CLAUDE_PLUGIN_OPTION_OWL_URL="http://127.0.0.1:{$port,$port}" "$tok"

mkdir -p "$work/curlhome"
printf 'data = "x=1"\n' >"$work/curlhome/.curlrc"
C_HOME="$work/curlhome" check "a .curlrc in HOME is ignored" block any CLAUDE_PLUGIN_OPTION_OWL_URL="$url" "$tok"

mkdir -p "$work/repo3"
ln -s "$bad" "$work/repo3/.owl-manifest.yaml"
FILE="$work/repo3/.owl-manifest.yaml" check "a symlinked manifest is not sent" empty none CLAUDE_PLUGIN_OPTION_OWL_URL="$url" "$tok"

mkdir -p "$work/repo4"
{ echo "# INVALID"; i=0; while [ "$i" -lt 1100 ]; do echo "# padding line of about sixty characters to pass 64 KiB ....."; i=$((i + 1)); done; } >"$work/repo4/.owl-manifest.yaml"
FILE="$work/repo4/.owl-manifest.yaml" check "a manifest over 64 KiB -> block, not sent" big none CLAUDE_PLUGIN_OPTION_OWL_URL="$url" "$tok"
FILE="$work/repo4/.owl-manifest.yaml" C_BIN=bin-py check "bin-py: a manifest over 64 KiB -> block, not sent" big none CLAUDE_PLUGIN_OPTION_OWL_URL="$url" "$tok"
C_BIN=bin-py check "bin-py: http://localhost is allowed" block any CLAUDE_PLUGIN_OPTION_OWL_URL="http://localhost:$port" "$tok"

# no tracing, and the token is never on curl's command line (other users can see it there)
if ! grep -Eq '^[^#]*set -[a-z]*x' "$hook" &&
  ! grep -A 7 '^status=.(curl' "$hook" | grep -q 'owl_token'; then
  echo "ok   no tracing, the token reaches curl through a file"
else
  echo "FAIL tracing is on or the token is on curl's command line"; failures=$((failures + 1))
fi

# --- scripts/tunnel-credentials.sh: the plugin's settings for the tunnel ------------
creds_hook="$here/../scripts/tunnel-credentials.sh"
tunnel="$here/../scripts/owl_db_tunnel.py"
tunnel_cmd='{"tool_name":"Bash","tool_input":{"command":"python3 -I \"/p/scripts/owl_db_tunnel.py\" check"}}'
# creds <name> <input> <data dir> [env assignments...]: runs the hook; fails on any output
creds() {
  k_name=$1 k_input=$2 k_dir=$3; shift 3
  out=$(printf '%s' "$k_input" | env -i PATH="$work/bin-none" HOME="$work" \
    CLAUDE_PLUGIN_DATA="$k_dir" "$@" "$work/bin-none/sh" "$creds_hook" 2>&1)
  code=$?
  k_ok=yes
  [ "$code" -eq 0 ] || k_ok="no (exit $code)"
  [ -z "$out" ] || k_ok="no (output: $out)"
}
report() {
  if [ "$k_ok" = yes ]; then echo "ok   $1"; else echo "FAIL $1: $k_ok"; failures=$((failures + 1)); fi
}
mk_bin bin-none chmod mkdir mv
ptok=owl_pat_plugin_secret

data="$work/plugin data 'x'"
creds "tunnel hook" "$tunnel_cmd" "$data" CLAUDE_PLUGIN_OPTION_OWL_URL="$url" CLAUDE_PLUGIN_OPTION_OWL_TOKEN="$ptok"
if [ "$k_ok" = yes ]; then
  [ "$(cat "$data/credentials.env" 2>/dev/null)" = "OWL_URL=$url
OWL_TOKEN=$ptok" ] || k_ok="no (file: $(cat "$data/credentials.env" 2>/dev/null | sed 's/owl_pat_.*/owl_pat_.../'))"
  mode=$(stat -c %a "$data/credentials.env" 2>/dev/null || stat -f %Lp "$data/credentials.env")
  [ "$mode" = 600 ] || k_ok="no (mode $mode)"
  ls "$data" | grep -q '\.[0-9]' && k_ok="no (a temporary file was left)"
fi
report "tunnel hook: the plugin's settings land in a file only this user reads, nothing printed"

data2="$work/data2"
creds "other command" '{"tool_name":"Bash","tool_input":{"command":"ls"}}' "$data2" \
  CLAUDE_PLUGIN_OPTION_OWL_URL="$url" CLAUDE_PLUGIN_OPTION_OWL_TOKEN="$ptok"
[ -e "$data2" ] && k_ok="no (written for another command)"
report "tunnel hook: another command writes nothing"

creds "placeholders" "$tunnel_cmd" "$data" 'CLAUDE_PLUGIN_OPTION_OWL_URL=${user_config.owl_url}' \
  'CLAUDE_PLUGIN_OPTION_OWL_TOKEN=${user_config.owl_token}'
grep -q owl_pat_ "$data/credentials.env" 2>/dev/null && k_ok="no (the old token stayed)"
grep -q '^#' "$data/credentials.env" 2>/dev/null || k_ok="no (no marker file)"
report "tunnel hook: without settings the old token is replaced by a file without values"

creds "newline" "$tunnel_cmd" "$data" CLAUDE_PLUGIN_OPTION_OWL_URL="$url
OWL_TOKEN=owl_pat_injected" CLAUDE_PLUGIN_OPTION_OWL_TOKEN="$ptok"
grep -q owl_pat_ "$data/credentials.env" 2>/dev/null && k_ok="no (a value with a newline was written)"
report "tunnel hook: a value with a line break is not written"

creds "no data dir" "$tunnel_cmd" "" CLAUDE_PLUGIN_OPTION_OWL_URL="$url" CLAUDE_PLUGIN_OPTION_OWL_TOKEN="$ptok"
report "tunnel hook: without CLAUDE_PLUGIN_DATA it does nothing and exits 0"

if grep -Eq '^[^#]*set -[a-z]*x' "$creds_hook"; then
  echo "FAIL tunnel hook: tracing is on"; failures=$((failures + 1))
fi

# hook -> tunnel script: the script uses the copy and never prints the token
creds "end to end" "$tunnel_cmd" "$data" CLAUDE_PLUGIN_OPTION_OWL_URL="$url" CLAUDE_PLUGIN_OPTION_OWL_TOKEN="$ptok"
out=$(env -i PATH="$PATH" HOME="$work" XDG_RUNTIME_DIR="$work/none" python3 -I "$tunnel" --plugin-data "$data" check 2>&1)
case $out in
  *owl_pat_*) k_ok="no (the token was printed)" ;;
  *'"credentials":"plugin","pluginSettings":"set"'*) ;;
  *) k_ok="no (check: $out)" ;;
esac
report "tunnel hook + owl_db_tunnel.py check: the address and the token come from the plugin"

echo
if [ "$failures" -eq 0 ]; then echo "all hook tests passed"; else echo "$failures hook test(s) failed"; exit 1; fi
