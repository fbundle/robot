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
from typing import Literal

from pydantic import BaseModel, ValidationError

BASE_URL = os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1").rstrip("/")
API_KEY = os.environ.get("OPENAI_API_KEY", "none")
MODEL = os.environ.get("OPENAI_MODEL", "llama3.1")


# ---------------------------------------------------------------- the game's own format
class Call(BaseModel):
    id: str = ""
    name: str
    args: dict = {}


class Message(BaseModel):
    """One message of an agent's conversation. role: system | user (what it's told), model (what it said),
    result (what a call gave back, for the call with this id)."""
    role: Literal["system", "user", "model", "result"]
    text: str = ""
    thinking: str = ""
    calls: list[Call] = []
    id: str = ""

    def plain(self):
        """As a plain dict, leaving out what's empty (a call keeps all its fields)."""
        d = {"role": self.role, "text": self.text, "thinking": self.thinking,
             "calls": [c.model_dump() for c in self.calls], "id": self.id}
        return {k: v for k, v in d.items() if v or k == "role"}


class Tool(BaseModel):
    name: str
    params: dict
    desc: str = ""


class Usage(BaseModel):
    tokens: int = 0          # the whole conversation, thinking included: what the agent holds in mind
    cache_hit: int = 0
    cache_miss: int = 0
    output: int = 0
    thinking: int = 0


# ---------------------------------------------------------------- the API's format (OpenAI chat completions, DeepSeek's extras)
class ApiFunction(BaseModel):
    name: str
    arguments: str = "{}"


class ApiCall(BaseModel):
    id: str = ""
    type: str = "function"
    function: ApiFunction


class ApiMessage(BaseModel):
    role: str
    content: str | None = None
    tool_calls: list[ApiCall] | None = None
    tool_call_id: str | None = None
    reasoning_content: str | None = None      # DeepSeek's thinking; read back when tools are on


class ApiUsage(BaseModel):
    total_tokens: int = 0
    prompt_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int | None = None
    completion_tokens: int = 0
    completion_tokens_details: dict | None = None


class ApiChoice(BaseModel):
    message: ApiMessage


class ApiResponse(BaseModel):
    choices: list[ApiChoice]
    usage: ApiUsage = ApiUsage()


def to_api(m: Message) -> ApiMessage:
    if m.role in ("system", "user"):
        return ApiMessage(role=m.role, content=m.text)
    if m.role == "result":
        return ApiMessage(role="tool", tool_call_id=m.id, content=m.text)
    return ApiMessage(role="assistant", content=m.text, reasoning_content=m.thinking or None,
                      tool_calls=[ApiCall(id=c.id, function=ApiFunction(name=c.name, arguments=json.dumps(c.args, ensure_ascii=False)))
                                  for c in m.calls] or None)


def tool_to_api(t: Tool) -> dict:
    f = {"name": t.name, "parameters": {"type": "object", "properties": t.params, "required": list(t.params)}}
    if t.desc:
        f["description"] = t.desc
    return {"type": "function", "function": f}


DSML_INVOKE = re.compile(r'<[｜|]+DSML[｜|]+\s*invoke name="([^"]+)"\s*>(.*?)</[｜|]+DSML[｜|]+\s*invoke>', re.S)
DSML_PARAM = re.compile(r'<[｜|]+DSML[｜|]+\s*parameter name="([^"]+)"[^>]*>(.*?)</[｜|]+DSML[｜|]+\s*parameter>', re.S)
DSML_TAG = re.compile(r'</?[｜|]+DSML[｜|]+[^>]*>')


def from_api(m: ApiMessage) -> Message:
    """The API's reply in the game's format. DeepSeek sometimes writes a tool call out as text instead of making
    it; those become real calls so they still happen."""
    text, calls = m.content or "", []
    for c in m.tool_calls or []:
        try:
            args = json.loads(c.function.arguments or "{}")
        except json.JSONDecodeError:
            args = {}
        calls.append(Call(id=c.id, name=c.function.name, args=args if isinstance(args, dict) else {}))
    if "DSML" in text:
        for n, (name, body) in enumerate(DSML_INVOKE.findall(text)):
            calls.append(Call(id=f"text_call_{n}", name=name, args={k: v.strip() for k, v in DSML_PARAM.findall(body)}))
        text = DSML_TAG.sub("", DSML_INVOKE.sub("", text)).strip()
    return Message(role="model", text=text, thinking=m.reasoning_content or "", calls=calls)


def chat(messages, tools):
    """Ask the model. messages and tools: the game's format (plain dicts). Returns (reply, usage) as plain dicts."""
    body = {"model": MODEL,
            "messages": [to_api(Message.model_validate(m)).model_dump(exclude_none=True) for m in messages],
            "tools": [tool_to_api(Tool.model_validate(t)) for t in tools]}
    req = urllib.request.Request(
        BASE_URL + "/chat/completions", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"})
    err = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                resp = ApiResponse.model_validate_json(r.read())
            break
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}: {e.read()[:500]!r}"
            if 400 <= e.code < 500 and e.code != 429:
                raise RuntimeError(f"LLM call failed: {err}")
        except (OSError, http.client.HTTPException, ValidationError) as e:  # network errors, timeouts, odd replies
            err = f"{type(e).__name__}: {e}"
        time.sleep(2 ** attempt)
    else:
        raise RuntimeError(f"LLM call failed: {err}")
    u = resp.usage
    usage = Usage(tokens=u.total_tokens, cache_hit=u.prompt_cache_hit_tokens,
                  cache_miss=u.prompt_cache_miss_tokens if u.prompt_cache_miss_tokens is not None else u.prompt_tokens - u.prompt_cache_hit_tokens,
                  output=u.completion_tokens, thinking=(u.completion_tokens_details or {}).get("reasoning_tokens") or 0)
    return from_api(resp.choices[0].message).plain(), usage.model_dump()


def estimate_tokens(messages):
    return sum(len(json.dumps(m)) for m in messages) // 4
