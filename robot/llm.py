"""llm.py: the one thing the agents' minds run on, an OpenAI-compatible chat API (standard library only).

  export OPENAI_BASE_URL=https://api.deepseek.com    # any OpenAI-compatible server (default: local Ollama)
  export OPENAI_API_KEY=...                          # kept in the environment, never in a file
  export OPENAI_MODEL=deepseek-flash
"""
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request

BASE_URL = os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1").rstrip("/")
API_KEY = os.environ.get("OPENAI_API_KEY", "none")
MODEL = os.environ.get("OPENAI_MODEL", "llama3.1")


def chat(messages, tools=None, tool_choice=None):
    body = {"model": MODEL, "messages": messages}
    if tools:
        body["tools"] = tools
    if tool_choice:
        body["tool_choice"] = tool_choice
    req = urllib.request.Request(
        BASE_URL + "/chat/completions", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"})
    err = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}: {e.read()[:500]!r}"
            if 400 <= e.code < 500 and e.code != 429:
                break
        except (OSError, http.client.HTTPException) as e:  # network errors, timeouts, dropped connections
            err = f"{type(e).__name__}: {e}"
        time.sleep(2 ** attempt)
    raise RuntimeError(f"LLM call failed: {err}")


DSML_INVOKE = re.compile(r'<[｜|]+DSML[｜|]+\s*invoke name="([^"]+)"\s*>(.*?)</[｜|]+DSML[｜|]+\s*invoke>', re.S)
DSML_PARAM = re.compile(r'<[｜|]+DSML[｜|]+\s*parameter name="([^"]+)"[^>]*>(.*?)</[｜|]+DSML[｜|]+\s*parameter>', re.S)
DSML_TAG = re.compile(r'</?[｜|]+DSML[｜|]+[^>]*>')


def assistant_turn(msg):
    """The model's reply as a clean assistant message. Some models (DeepSeek) sometimes write a tool call
    out as text instead of making it; those are turned into real tool calls so they still happen."""
    content = msg.get("content") or ""
    calls = list(msg.get("tool_calls") or [])
    if "DSML" in content:
        for n, (name, body) in enumerate(DSML_INVOKE.findall(content)):
            args = {k: v.strip() for k, v in DSML_PARAM.findall(body)}
            calls.append({"id": f"text_call_{n}", "type": "function",
                          "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}})
        content = DSML_TAG.sub("", DSML_INVOKE.sub("", content)).strip()
    for c in calls:
        c.setdefault("type", "function")
    out = {"role": "assistant", "content": content}
    if calls:
        out["tool_calls"] = calls
    return out


def estimate_tokens(messages):
    return sum(len(json.dumps(m)) for m in messages) // 4
