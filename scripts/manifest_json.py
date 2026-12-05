"""JSON helper for validate-manifest.sh, used only when jq is not installed.

Run with `python3 -I`. Standard library only. Subcommands:

  path              read the hook's stdin JSON, print .tool_input.file_path (or nothing)
  body <file>       print {"content": "<the file's text>"}
  hint <text>       print a PostToolUse additionalContext object carrying <text>
  block <text>      print {"decision": "block", "reason": <text>}
  verdict <file>    read owl's validation answer; for valid false print the block object
                    listing each error as "<path> (line N) <message>", else nothing
"""
import json
import sys


def main(argv):
    if len(argv) < 2:
        return
    command = argv[1]
    if command == "path":
        try:
            data = json.load(sys.stdin)
            print((data.get("tool_input") or {}).get("file_path") or "")
        except Exception:
            pass
    elif command == "body":
        with open(argv[2], encoding="utf-8", errors="replace") as f:
            json.dump({"content": f.read()}, sys.stdout)
    elif command == "hint":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": argv[2]}}))
    elif command == "block":
        print(json.dumps({"decision": "block", "reason": argv[2]}))
    elif command == "verdict":
        try:
            with open(argv[2], encoding="utf-8") as f:
                answer = json.load(f)
        except Exception:
            return
        if not isinstance(answer, dict) or answer.get("valid") is not False:
            return
        parts = []
        for error in answer.get("errors") or []:
            if not isinstance(error, dict):
                continue
            path = str(error.get("path") or "(whole file)")
            line = error.get("line")
            where = path + (" (line %s)" % line if line is not None else "")
            parts.append(where + " " + str(error.get("message") or ""))
        print(json.dumps({"decision": "block",
                          "reason": "owl: the manifest does not validate: " + "; ".join(parts)}))


if __name__ == "__main__":
    main(sys.argv)
