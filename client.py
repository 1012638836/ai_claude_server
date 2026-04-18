#!/usr/bin/env python3
"""
client.py — Send tasks to the Claude Code Server (claude-agent-sdk backend).

Usage:
    python client.py "/professor-extractor https://sie.bit.edu.cn/szdw/jsml/txjsyjsj/index.htm"
    python client.py "list the files in the current directory"
"""

import json
import sys
import urllib.request
from typing import Iterator

SERVER = "http://127.0.0.1:8000"
API_KEY = "dev-secret"


def _headers():
    return {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }


def _post(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        f"{SERVER}{path}",
        data=json.dumps(body).encode(),
        headers=_headers(),
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def _stream(path: str, body: dict) -> Iterator[dict]:
    req = urllib.request.Request(
        f"{SERVER}{path}",
        data=json.dumps(body).encode(),
        headers=_headers(),
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        for raw in resp:
            line = raw.decode("utf-8", errors="replace").rstrip("\n")
            if line.startswith("data: "):
                try:
                    yield json.loads(line[6:])
                except json.JSONDecodeError:
                    pass


def main():
    # prompt = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else ("/professor-extractor https://sie.bit.edu.cn/szdw/jsml/txjsyjsj/index.htm")

    prompt = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else ("你好")

    print(f"[client] prompt: {prompt}")
    print("[client] creating session...")
    session = _post("/v1/sessions", {})
    sid = session["id"]
    print(f"[client] session: {sid}")
    print("=" * 70)

    for event in _stream(f"/v1/sessions/{sid}/messages/stream", {"content": prompt}):
        t = event.get("type")

        if t == "text":
            print(event["text"], end="", flush=True)

        elif t == "thinking":
            pass  # skip thinking blocks by default

        elif t == "tool_use":
            tool = event["tool"]
            inp = event.get("input", {})
            if tool == "Bash":
                cmd = inp.get("command", inp.get("cmd", ""))
                print(f"\n\n\033[90m[bash] $ {cmd[:120]}\033[0m", flush=True)
            elif tool in ("WebFetch", "web_fetch"):
                print(f"\n\n\033[90m[fetch] {inp.get('url', '')}\033[0m", flush=True)
            else:
                print(f"\n\n\033[90m[{tool}] {json.dumps(inp)[:100]}\033[0m", flush=True)

        elif t == "tool_result":
            out = event.get("output", "")
            first = out.split("\n")[0][:120] if out else ""
            if first:
                print(f"\033[90m  → {first}\033[0m", flush=True)

        elif t == "done":
            print(f"\n{'=' * 70}")
            cost = event.get("total_cost_usd")
            turns = event.get("num_turns")
            cost_str = f"  cost=${cost:.4f}" if cost else ""
            turns_str = f"  turns={turns}" if turns else ""
            print(f"[client] done{cost_str}{turns_str}")
            if event.get("is_error"):
                print(f"[client] ERROR: {event.get('result')}", file=sys.stderr)
                sys.exit(1)

        elif t == "error":
            print(f"\n[ERROR] {event.get('message')}", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()
