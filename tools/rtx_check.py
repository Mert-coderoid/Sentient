#!/usr/bin/env python3
"""Is the computer with the big graphics card ready to help? Sends only made-up text, and changes nothing here.

usage: rtx_check.py <its Tailscale address, 100.x.y.z> [model]"""

import ipaddress
import json
import sys
import time
import urllib.request

LETTER = "Musterwerke GmbH, Rechnung Nr. 88-1204 vom 12.12.2026. Bitte überweisen Sie 73,50 EUR bis 27.12.2026 auf unser Konto. "


def ask(base: str, path: str, body: dict | None = None, wait: float = 120) -> dict:
    # Ollama on loopback refuses other host names, so the one it knows is sent
    request = urllib.request.Request(base + path, json.dumps(body).encode() if body else None, {"Content-Type": "application/json", "Host": "localhost:11434"})
    with urllib.request.urlopen(request, timeout=wait) as answer:
        return json.load(answer)


def main() -> int:
    if len(sys.argv) < 2 or ipaddress.ip_address(sys.argv[1]) not in ipaddress.ip_network("100.64.0.0/10"):
        print(__doc__)
        return 2
    base, model = f"http://{sys.argv[1]}:11434", sys.argv[2] if len(sys.argv) > 2 else "qwen3:4b-instruct"
    try:
        print("Ollama", ask(base, "/api/version", wait=10)["version"])
        there = [m["name"] for m in ask(base, "/api/tags", wait=10)["models"]]
    except OSError as exc:
        print("not reachable:", exc)
        return 1
    print("models:", ", ".join(there) or "none")
    if model not in there:
        print(f"missing: ollama pull {model}")
        return 1
    began = time.monotonic()
    r = ask(base, "/api/generate", {"model": model, "prompt": LETTER * 25 + "\nWer verlangt was bis wann?", "stream": False, "options": {"temperature": 0, "num_predict": 80}})
    print(f"{r['prompt_eval_count']} tokens read, {r['eval_count']} written in {time.monotonic() - began:.1f} s")
    for m in ask(base, "/api/ps")["models"]:
        print(f"{m['name']}: {m['size_vram'] / 1e9:.1f} of {m['size'] / 1e9:.1f} GB on the graphics card")
    return 0


if __name__ == "__main__":
    sys.exit(main())
