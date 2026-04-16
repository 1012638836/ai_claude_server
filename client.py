#!/usr/bin/env python3
"""
client.py — Send a professor-extractor task to the Claude Code Server.

Usage:
    python client.py <URL>
    python client.py https://sie.bit.edu.cn/szdw/jsml/txjsyjsj/index.htm
"""

import json
import sys
import urllib.request
import urllib.error
from pathlib import Path

SERVER = "http://127.0.0.1:8000"
API_KEY = "dev-secret"

# Load the professor-extractor skill instructions
SKILL_PATH = Path.home() / ".claude/skills/professor-extractor/SKILL.md"


def _headers():
    return {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }


def _post(path: str, body: dict) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        f"{SERVER}{path}",
        data=data,
        headers=_headers(),
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def _post_stream(path: str, body: dict):
    """POST and yield SSE data dicts line by line."""
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        f"{SERVER}{path}",
        data=data,
        headers=_headers(),
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").rstrip("\n")
            if line.startswith("data: "):
                try:
                    yield json.loads(line[6:])
                except json.JSONDecodeError:
                    pass


def build_prompt(url: str) -> str:
    skill_instructions = ""
    if SKILL_PATH.exists():
        skill_instructions = f"\n\n---\n# Professor Extractor Skill\n\n{SKILL_PATH.read_text()}"

    return f"""\
Please execute the professor-extractor skill on the following URL:

URL: {url}

Your task is to analyze this teacher/professor directory page and return a JSON object with:
{{
  "detailUrlSelector": "<CSS or XPath selector for teacher detail page links>",
  "teacherNameSelector": "<CSS or XPath selector for teacher names>",
  "teacherContentSelector": "<CSS or XPath selector for teacher detail page main content>"
}}

Follow the algorithm described below. Use the bash tool to run Python code (pip install requests beautifulsoup4 if needed), or use web_fetch to inspect pages directly.

When done, output ONLY the final JSON result on its own line.
{skill_instructions}
"""


def main():
    url = sys.argv[1] if len(sys.argv) > 1 else "https://sie.bit.edu.cn/szdw/jsml/txjsyjsj/index.htm"

    print(f"[client] Target URL: {url}")
    print("[client] Creating session...")
    session = _post("/v1/sessions", {})
    sid = session["id"]
    print(f"[client] Session: {sid}")
    print("[client] Sending professor-extractor task...\n")
    print("=" * 70)

    prompt = build_prompt(url)
    final_text = []

    for event in _post_stream(f"/v1/sessions/{sid}/messages/stream", {"content": prompt}):
        etype = event.get("type")

        if etype == "text":
            chunk = event["text"]
            print(chunk, end="", flush=True)
            final_text.append(chunk)

        elif etype == "tool_use":
            tool = event["tool"]
            inp = event.get("input", {})
            if tool == "bash":
                print(f"\n\n[bash] $ {inp.get('command', '')[:120]}", flush=True)
            elif tool == "web_fetch":
                print(f"\n\n[web_fetch] {inp.get('url', '')}", flush=True)
            else:
                print(f"\n\n[{tool}] {json.dumps(inp)[:100]}", flush=True)

        elif etype == "tool_result":
            output = event.get("output", "")
            # Show only first line of output to keep terminal clean
            first_line = output.split("\n")[0][:100]
            print(f"  → {first_line}", flush=True)

        elif etype == "done":
            print(f"\n{'=' * 70}")
            print(f"[client] Done (stop_reason={event.get('stop_reason')})")

        elif etype == "error":
            print(f"\n[ERROR] {event.get('message')}", file=sys.stderr)
            sys.exit(1)

    # Try to extract JSON from final text
    full_text = "".join(final_text)
    result_json = None
    for line in reversed(full_text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                result_json = json.loads(line)
                break
            except json.JSONDecodeError:
                pass

    if not result_json:
        # Try to find JSON block in output
        import re
        m = re.search(r"\{[^{}]*\"detailUrlSelector\"[^{}]*\}", full_text, re.DOTALL)
        if m:
            try:
                result_json = json.loads(m.group())
            except json.JSONDecodeError:
                pass

    if result_json:
        print("\n[client] Extracted result:")
        print(json.dumps(result_json, ensure_ascii=False, indent=2))
    else:
        print("\n[client] (Could not auto-extract JSON from response)")


if __name__ == "__main__":
    main()
