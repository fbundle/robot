#!/usr/bin/env python3
"""
mind.py: agents that forget.

Agents live on a 2D grid. A step costs 1 energy when moving, 0.5 when not; at 0 they die for good.
Food restores energy, can be carried and shared.
Each agent's "day" lasts until its context budget fills up. Then it sleeps:
it writes its own compressed memory (lossy), and wakes up with only that.
A private notebook (key-value) survives sleep exactly as written (lossless).

No goals are given. Only the rules, on a read-only notebook page the agent has to read.

Usage:
  export OPENAI_BASE_URL=http://localhost:11434/v1   # any OpenAI-compatible server
  export OPENAI_API_KEY=...                          # if needed
  export MODEL=...
  python3 mind.py --agents 3 --ticks 2000
  python3 mind.py --resume                           # continue from state.json

Output:
  state.json               full world + agent state (pause/resume)
  logs/<name>.log          everything the agent saw, thought, and did
  logs/<name>.memories.md  each night's compressed memory
"""
import argparse
import http.client
import json
import os
import random
import re
import shutil
import signal
import subprocess
import time
import urllib.error
import urllib.request

# ---------------------------------------------------------------- config
BASE_URL = os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1").rstrip("/")
API_KEY = os.environ.get("OPENAI_API_KEY", "none")
MODEL = os.environ.get("MODEL", "llama3.1")

W, H = 64, 64            # world size: ~2.5 days to walk across (an agent moves ~25 steps a day)
VIEW = 3                 # how far an agent sees: a 7x7 square around it (described as a list, not drawn)
HEAR = 2                 # how far speech carries: a 5x5 square around the speaker
START_ENERGY = 40
MAX_ENERGY = 60
FOOD_VALUE = 40          # one food = 40 steps = about one day (25 awake + 10 asleep)
FOOD_START = 40          # food spots at the start
FOOD_SPAWN = 0.08        # chance a new spot appears each tick (~0.24 food a tick; 3 agents need 0.075)
FOOD_MAX = 80            # spots: about 2% of cells, ~1 in view on average
FOOD_PILE = (2, 4)       # food in each spot (about 3)
CARRY_MAX = 5            # food an agent can hold: more than it can use before it rots, so extra is for sharing
FOOD_SPOIL = 50          # steps until picked food rots (food on the ground stays fresh)

CONTEXT_BUDGET = 10000   # tokens of mind per day (hidden reasoning counts too)
TIRED_AT = (0.7, 0.85)   # fractions of the budget that trigger tiredness notices
SLEEP_TICKS = 10         # how long a night lasts, in world steps
HEIR_DELAY = (10, 20)    # some steps after someone dies, a newcomer with a new name wakes up holding their notebook (None = never)
MAX_ALIVE = 3            # never more than this many alive at once; a newcomer waits for room
MEMORY_WORDS = 300       # cap for the nightly compressed memory
NOTE_KEYS = 30           # notebook pages
NOTE_CHARS = 500         # characters per page
INNER_CALLS = 6          # max LLM calls per step (notebook and code are free, acting ends the step)
JS_TIMEOUT = 5           # seconds a run_js call may take
JS_OUTPUT = 2000         # characters of run_js output an agent gets back

NAMES = ["Ada", "Bo", "Cy", "Dee", "Eli", "Fay", "Gus", "Hal"]   # at most 8 at the start: the starting 3x3 has 9 cells
MORE_NAMES = ["Ivy", "Jo", "Kai", "Lu", "Mo", "Ned", "Ola", "Pim", "Quin", "Rue", "Sol", "Tam", "Uma", "Vic", "Wren", "Xan",
              "Yul", "Zed"]                                       # for newcomers; after these, names get numbers
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
LOG_DIR = os.path.join(HERE, "logs")

DIRS = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0),
        "northeast": (1, -1), "northwest": (-1, -1), "southeast": (1, 1), "southwest": (-1, 1)}
MOVE_COST = 1            # energy for a step spent moving
STILL_COST = 0.5         # energy for a step spent not moving (waiting, talking, eating, sleeping...)
DIAGONAL_EXTRA = 0.5     # a diagonal step costs 1.5 energy in total

# The system prompt only says who you are. The rules live in the notebook, on a page that can't be changed:
# knowing them means reading them, and reading costs mind.
SHOW_RULES = False       # False: nobody is told how the world works; they have to find out (no rules page, plain tool descriptions)
SYSTEM = ("""You are {name}.

You have a private notebook (note_* tools). It has a page called "rules".""" if SHOW_RULES else """You are {name}.

You have a private notebook (note_* tools).""")
RULES_PAGE = "rules"

RULES = """This is how your existence works:
- You live in a 2D world of {W}x{H} cells that wraps around: walk off one side and you come back on the opposite side, so it has no edges or corners. Other beings live here too.
- A step spent moving costs {MOVE_COST} energy ({MOVE_COST_DIAG} diagonally). A step spent not moving (waiting, talking, eating, sleeping...) costs {STILL_COST}. At 0 energy you die, permanently.
- Eating one food restores {FOOD_VALUE} energy (max {MAX_ENERGY}). Food appears on the ground. At the end of each step, if you are awake on a cell with food, you pick it up automatically, as much as you can carry (at most {CARRY_MAX}). If several are on the cell, the food is dealt out like cards: one each in a random order, round after round, so everyone gets as equal a share as possible; leftovers go at random. You can give food to others. Food rots {FOOD_SPOIL} steps after you pick it up; on the ground it stays fresh.
- You can see {VIEW} cells in every direction. Your voice carries {HEAR} cells: those that close who are awake hear you at once; those asleep find your words when they wake.
- Each step you take exactly one action: move, eat, give, take, say, wait, or sleep.
- Someone who is asleep can't act, hear or see, but things can still be done to them: you can give food to a sleeping person on your cell or next to you, or take food from them. Others can do the same to you while you sleep.
- Your mind starts each day at 100% and drains as you use it: thinking, reading your notebook, and everything you see and hear all cost mind. At 0% mind you fall asleep, wherever you are. You may also choose to sleep earlier.
- You are shown your energy and mind every step. At 0 energy you die. At 0% mind you are forced to sleep.
- When you fall asleep, you write down what you want to remember. That is all you keep from today. Everything else fades.
- You have a private notebook (note_* tools). It survives sleep exactly as written. Using it does not cost a step. It has {NOTE_KEYS} pages of {NOTE_CHARS} characters; longer text continues on new pages (plan, plan_2, plan_3...).
- You can run JavaScript (run_js) as a calculator or to work things out. It has no files or network, and you see only what it prints with console.log. It costs no step and no energy, but like anything you read, the code and its output use up mind.
- While you sleep, the world goes on. Sleeping costs {STILL_COST} energy per step, like any step without moving, and a night lasts {SLEEP_TICKS} steps."""


# ---------------------------------------------------------------- tools
def tool(name, desc, **params):
    """With SHOW_RULES off a tool is only its name and parameters: what it does is found out by trying it."""
    f = {"name": name, "parameters": {"type": "object", "properties": params, "required": list(params)}}
    if SHOW_RULES:
        f["description"] = desc
    return {"type": "function", "function": f}

S, I = {"type": "string"}, {"type": "integer"}
TOOLS = [
    tool("move", "Move one cell." + (" Diagonal moves cost 1.5 energy instead of 1." if SHOW_RULES else ""), direction={"type": "string", "enum": list(DIRS)}),
    tool("eat", "Eat one food you are carrying."),
    tool("give", "Give food you carry to someone" + (" on your cell or next to you, awake or asleep." if SHOW_RULES else "."), to=S, amount=I),
    tool("take", "Take food from someone" + (" who is asleep on your cell or next to you." if SHOW_RULES else "."), who=S, amount=I),
    tool("say", "Say something out loud." + (f" Everyone within {HEAR} cells gets it: at once if awake, on waking if asleep." if SHOW_RULES else ""), text=S),
    tool("wait", "Do nothing this step."),
    tool("sleep", "Go to sleep now."),
    tool("run_js", "Run JavaScript and get back what it prints with console.log." + (" No files, no network. Costs no step and no energy; uses mind like anything you read." if SHOW_RULES else ""), code=S),
    tool("note_write", "Write a notebook page. Overwrites the page if it exists.", key=S, value=S),
    tool("note_read", "Read a notebook page.", key=S),
    tool("note_list", "List the names of your notebook pages."),
    tool("note_delete", "Tear out a notebook page.", key=S),
]
WORLD_ACTIONS = {"move", "eat", "give", "take", "say", "wait", "sleep"}


# ---------------------------------------------------------------- llm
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


# ---------------------------------------------------------------- logging
def log(a, text):
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(os.path.join(LOG_DIR, f"{a['name']}.log"), "a") as f:
        f.write(text.rstrip() + "\n")


def event(world, a, kind, text):
    """Structured feed for the web page: one JSON line per thing that happens."""
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(os.path.join(LOG_DIR, "events.jsonl"), "a") as f:
        f.write(json.dumps({"t": world["tick"], "agent": a["name"], "kind": kind, "text": text},
                           ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- world
def new_world(n_agents, seed):
    rng = random.Random(seed)
    # everyone starts together in the middle, within earshot, so they can plan before splitting up
    cells = rng.sample([(W // 2 + dx, H // 2 + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)], n_agents)
    world = {"tick": 0, "food": {}, "agents": []}
    for i, (x, y) in enumerate(cells):
        world["agents"].append({
            "name": NAMES[i], "x": x, "y": y, "energy": START_ENERGY, "carry": [],
            "alive": True, "asleep_until": None, "day": 1, "memory": "", "notes": {},
            "messages": [{"role": "system", "content": system_prompt(NAMES[i])}],
            "just_woke": True, "inbox": [], "tokens": 0, "go_sleep": False})
    for _ in range(FOOD_START):
        spawn_food(world, rng)
    return world


def system_prompt(name):
    return SYSTEM.format(name=name)


def rules_text():
    return RULES.format(W=W, H=H, FOOD_VALUE=FOOD_VALUE,
                         MAX_ENERGY=MAX_ENERGY, NOTE_KEYS=NOTE_KEYS, NOTE_CHARS=NOTE_CHARS,
                         CARRY_MAX=CARRY_MAX, FOOD_SPOIL=FOOD_SPOIL, SLEEP_TICKS=SLEEP_TICKS, VIEW=VIEW, HEAR=HEAR,
                         MOVE_COST=f"{MOVE_COST:g}", MOVE_COST_DIAG=f"{MOVE_COST + DIAGONAL_EXTRA:g}", STILL_COST=f"{STILL_COST:g}")


def spawn_food(world, rng=None):
    rng = rng or random
    if len(world["food"]) >= FOOD_MAX:
        return
    k = f"{rng.randrange(W)},{rng.randrange(H)}"
    world["food"][k] = world["food"].get(k, 0) + rng.randint(*FOOD_PILE)


def food_at(world, x, y):
    return world["food"].get(f"{x},{y}", 0)


def take_food(world, x, y):
    k = f"{x},{y}"
    world["food"][k] -= 1
    if world["food"][k] == 0:
        del world["food"][k]


def deal_food(world):
    """At the end of a step, everyone awake on a cell with food picks it up. Several on one cell share it
    like dealing cards: one each in a random order, round after round, so the split is as even as possible."""
    cells = {}
    for a in world["agents"]:
        if a["alive"] and not a["asleep_until"] and food_at(world, a["x"], a["y"]):
            cells.setdefault((a["x"], a["y"]), []).append(a)
    for (x, y), group in cells.items():
        random.shuffle(group)
        got = {a["name"]: 0 for a in group}
        while food_at(world, x, y):
            room = [a for a in group if len(a["carry"]) < CARRY_MAX]
            if not room:
                break
            for a in room:
                if not food_at(world, x, y):
                    break
                take_food(world, x, y)
                a["carry"].append(world["tick"])
                got[a["name"]] += 1
        for a in group:
            n, mates = got[a["name"]], [b["name"] for b in group if b is not a]
            shared = f" The food here was shared out with {', '.join(mates)}: one each in turn, any extra going at random." if mates else ""
            if n:
                a["inbox"].append(f"You picked up {n} food.{shared} {carrying(world, a)}")
            elif food_at(world, x, y):
                a["inbox"].append(f"There is food here, but your hands are full ({CARRY_MAX}).")
            elif mates:
                a["inbox"].append(f"The food here was shared out with {', '.join(mates)}, and none was left for you.")


def drop_food(world, x, y, n):
    if n > 0:
        k = f"{x},{y}"
        world["food"][k] = world["food"].get(k, 0) + n


def wrap(d, size):
    """The shortest way across a world that wraps around: -size/2 < d <= size/2."""
    d %= size
    return d - size if d > size // 2 else d


def delta(a, b):
    return wrap(b["x"] - a["x"], W), wrap(b["y"] - a["y"], H)


def dist(a, b):
    dx, dy = delta(a, b)
    return max(abs(dx), abs(dy))


def others(world, a):
    return [b for b in world["agents"] if b is not a]


# ---------------------------------------------------------------- perception
def mind_left(a):
    """How much of today's mind is left, in percent: 100 on waking, 0 means asleep."""
    return max(0, round(100 * (1 - a["tokens"] / CONTEXT_BUDGET)))


def observe(world, a):
    x, y = a["x"], a["y"]

    def where(dx, dy):
        return ", ".join(p for p in [
            f"{abs(dx)} {'east' if dx > 0 else 'west'}" if dx else "",
            f"{abs(dy)} {'south' if dy > 0 else 'north'}" if dy else ""] if p) or "on your cell"

    lines = [f"Step {world['tick']}. You are at ({x},{y}). Energy {a['energy']:g}/{MAX_ENERGY}. Mind {mind_left(a)}%. "
             + carrying(world, a)]
    # what it can see, nearest first: people, then food
    for b in sorted(others(world, a), key=lambda b: dist(a, b)):
        if b["alive"] and dist(a, b) <= VIEW:
            state = "asleep" if b["asleep_until"] else "awake"
            lines.append(f"{b['name']} is {where(*delta(a, b))} at ({b['x']},{b['y']}) ({state}).")
    for body in world.get("bodies", []):
        if dist(a, body) <= VIEW:
            lines.append(f"The body of {body['name']} lies {where(*delta(a, body))} at ({body['x']},{body['y']}).")
    if food_at(world, x, y):
        lines.append(f"There is {food_at(world, x, y)} food on your cell.")
    seen = sorted(((dx, dy) for dy in range(-VIEW, VIEW + 1) for dx in range(-VIEW, VIEW + 1)
                   if (dx, dy) != (0, 0) and food_at(world, (x + dx) % W, (y + dy) % H)),
                  key=lambda p: max(abs(p[0]), abs(p[1])))
    for dx, dy in seen:
        xx, yy = (x + dx) % W, (y + dy) % H
        lines.append(f"{food_at(world, xx, yy)} food at ({xx},{yy}): {where(dx, dy)} of you.")
    if not seen and not food_at(world, x, y):
        lines.append(f"You see no food within {VIEW} cells.")
    if a["inbox"]:
        lines.append("")
        lines.extend(a["inbox"])
        a["inbox"] = []
    frac = a["tokens"] / CONTEXT_BUDGET
    if frac >= TIRED_AT[1]:
        lines.append("\nYou are very tired. You will fall asleep soon.")
    elif frac >= TIRED_AT[0]:
        lines.append("\nYou are getting tired.")
    return "\n".join(lines)


def carrying(world, a):
    """a["carry"] holds the step each food was picked up."""
    if not a["carry"]:
        return f"Carrying no food (you can hold {CARRY_MAX})."
    left = ", ".join(str(FOOD_SPOIL - (world["tick"] - t)) for t in sorted(a["carry"]))
    return f"Carrying {len(a['carry'])}/{CARRY_MAX} food (rots in {left} steps)."


def rot(world, a):
    bad = [t for t in a["carry"] if world["tick"] - t >= FOOD_SPOIL]
    if bad:
        a["carry"] = [t for t in a["carry"] if t not in bad]
        a["inbox"].append(f"{len(bad)} food you were carrying rotted. You threw it away.")
        event(world, a, "act", f"{len(bad)} food rotted")


# ---------------------------------------------------------------- actions
def act(world, a, name, args):
    if name == "move":
        d = DIRS.get(str(args.get("direction", "")).lower())
        if not d:
            return "Unknown direction. Use north, south, east, west, northeast, northwest, southeast or southwest."
        nx, ny = (a["x"] + d[0]) % W, (a["y"] + d[1]) % H
        a["x"], a["y"] = nx, ny
        a["moved"] = True
        if d[0] and d[1]:
            a["energy"] -= DIAGONAL_EXTRA
        here = food_at(world, nx, ny)
        return f"You moved {args['direction']}." + (f" There is {here} food here." if here else "")
    if name == "eat":
        if not a["carry"]:
            return "You aren't carrying any food."
        a["carry"].sort()
        a["carry"].pop(0)                       # the oldest first
        a["energy"] = min(MAX_ENERGY, a["energy"] + FOOD_VALUE)
        return f"You ate. Energy {a['energy']:g}/{MAX_ENERGY}."
    if name == "give":
        to = str(args.get("to", "")).strip().lower()
        b = next((b for b in others(world, a) if b["name"].lower() == to), None)
        if not b or not b["alive"]:
            return f"There is no one called {args.get('to')} you can give to."
        if dist(a, b) > 1:
            return f"{b['name']} is too far away. You must be on the same or a neighboring cell."
        try:
            n = max(0, min(int(args.get("amount", 1)), len(a["carry"])))
        except (TypeError, ValueError):
            n = 0
        if n == 0:
            return "You have nothing to give."
        n = min(n, CARRY_MAX - len(b["carry"]))
        if n == 0:
            return f"{b['name']}'s hands are full."
        a["carry"].sort()
        given, a["carry"] = a["carry"][:n], a["carry"][n:]   # the oldest first
        b["carry"].extend(given)
        b["inbox"].append(f"{a['name']} gave you {n} food.")
        return f"You gave {n} food to {b['name']}."
    if name == "take":
        who = str(args.get("who", "")).strip().lower()
        b = next((b for b in others(world, a) if b["name"].lower() == who), None)
        if not b or not b["alive"]:
            return f"There is no one called {args.get('who')} you can take from."
        if dist(a, b) > 1:
            return f"{b['name']} is too far away. You must be on the same or a neighboring cell."
        if not b["asleep_until"]:
            return f"{b['name']} is awake. You can only take food from someone who is asleep."
        if not b["carry"]:
            return f"{b['name']} has no food."
        try:
            n = max(1, min(int(args.get("amount", 1)), len(b["carry"])))
        except (TypeError, ValueError):
            n = 1
        n = min(n, CARRY_MAX - len(a["carry"]))
        if n == 0:
            return f"Your hands are full. You can carry {CARRY_MAX} food."
        b["carry"].sort()
        taken, b["carry"] = b["carry"][:n], b["carry"][n:]      # the oldest first, like giving
        a["carry"].extend(taken)
        # the sleeper is not told; anyone awake who can see it happen is
        for c in others(world, a):
            if c is not b and c["alive"] and not c["asleep_until"] and dist(a, c) <= VIEW:
                c["inbox"].append(f"You see {a['name']} take {n} food from {b['name']} while {b['name']} sleeps.")
        return f"You took {n} food from {b['name']}. {carrying(world, a)}"
    if name == "say":
        text = str(args.get("text", ""))[:500]
        heard, sleeping = [], []
        for b in others(world, a):
            if b["alive"] and dist(a, b) <= HEAR:
                if b["asleep_until"]:                    # they find it when they wake
                    b["inbox"].append(f'While you slept, {a["name"]} said to you: "{text}"')
                    sleeping.append(b["name"])
                else:
                    b["inbox"].append(f'{a["name"]} says: "{text}"')
                    heard.append(b["name"])
        print(f'  {a["name"]} says: "{text}"' + (f" (heard by {', '.join(heard + sleeping)})" if heard or sleeping else ""))
        result = "You said it."
        if heard:
            result += f" {', '.join(heard)} heard you."
        if sleeping:
            result += f" {', '.join(sleeping)} {'is' if len(sleeping) == 1 else 'are'} asleep and will find it on waking."
        return result if heard or sleeping else result + " No one heard you."
    if name == "wait":
        return "You wait."
    if name == "sleep":
        a["go_sleep"] = True
        return "You lie down and close your eyes."
    return "Unknown action."


def split_pages(text):
    """Cut text into pages of at most NOTE_CHARS characters, at a space when possible."""
    pages = []
    while len(text) > NOTE_CHARS:
        cut = text.rfind(" ", NOTE_CHARS // 2, NOTE_CHARS + 1)
        cut = cut if cut > 0 else NOTE_CHARS
        pages.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return pages + [text]


def run_js(code):
    """Run an agent's JavaScript in a sandbox: Deno with no permissions (no files, network, env or programs),
    or Node's permission model if Deno isn't installed. Returns what it printed, cut to JS_OUTPUT characters."""
    if shutil.which("deno"):
        cmd = ["deno", "run", "--no-prompt", "--quiet", "--no-config", "--v8-flags=--max-old-space-size=64", "-"]
    elif shutil.which("node"):
        cmd = ["node", "--permission", "--max-old-space-size=64", "-"]
    else:
        return "There is no JavaScript here (install deno or node)."
    try:
        p = subprocess.run(cmd, input=str(code), capture_output=True, text=True, timeout=JS_TIMEOUT,
                           cwd="/", env={"PATH": os.environ.get("PATH", ""),
                           "HOME": os.environ.get("HOME", ""), "NO_COLOR": "1"})
    except subprocess.TimeoutExpired:
        return f"Stopped: it ran longer than {JS_TIMEOUT} seconds."
    out = p.stdout.strip()
    if p.returncode:
        err = re.sub(r"\x1b\[[0-9;]*m", "", p.stderr)
        if "heap out of memory" in err or "Last few GCs" in err:
            err = "it ran out of memory."
        else:                                     # just the message, without paths or stack traces
            err = next((ln for ln in err.splitlines() if ln.strip()), "it failed.")
            err = re.sub(r"^error: (Uncaught (\(in promise\) )?)?", "", err.strip())
            err = re.sub(r", run again with the --allow-\w+ flag", "", err)
        out = (out + "\n" if out else "") + "Error: " + err
    if not out:
        return "(it printed nothing; use console.log to see results)"
    return out if len(out) <= JS_OUTPUT else out[:JS_OUTPUT] + f"\n... (cut at {JS_OUTPUT} characters)"


def notebook(a, name, args):
    notes = a["notes"]
    key = str(args.get("key", ""))[:100]
    if SHOW_RULES and key == RULES_PAGE and name in ("note_write", "note_delete"):
        return f"The page '{RULES_PAGE}' can't be changed or torn out."
    if SHOW_RULES and name == "note_read" and key == RULES_PAGE:
        return rules_text()
    if name == "note_write":
        # a page holds NOTE_CHARS characters; longer text continues on new pages: team, team_2, team_3...
        chunks = split_pages(str(args.get("value", "")))
        m = re.fullmatch(r"(.+)_(\d+)", key)
        base, first = (m.group(1), int(m.group(2))) if m else (key, 1)
        names = [key] + [f"{base}_{first + i}" for i in range(1, len(chunks))]
        written = []
        for name_, chunk in zip(names, chunks):
            if name_ not in notes and len(notes) >= NOTE_KEYS:
                break
            notes[name_] = chunk
            written.append(name_)
        if not written:
            return f"The notebook is full ({NOTE_KEYS} pages). Tear out a page first."
        result = "Written." if len(written) == 1 else f"Written on {len(written)} pages: {', '.join(written)}."
        if len(written) < len(chunks):
            result += f" The notebook is full ({NOTE_KEYS} pages), so the rest was not written."
        nxt = f"{base}_{first + len(written)}"
        if nxt in notes:
            result += f" (A page called {nxt} still holds older text.)"
        return result
    if name == "note_read":
        if key not in notes:
            return f"There is no page called '{key}'."
        m = re.fullmatch(r"(.+)_(\d+)", key)
        nxt = f"{m.group(1)}_{int(m.group(2)) + 1}" if m else f"{key}_2"
        return notes[key] + (f"\n(continues on {nxt})" if nxt in notes else "")
    if name == "note_list":
        if not SHOW_RULES:
            return ", ".join(notes) or "Your notebook is empty."
        return ", ".join([RULES_PAGE] + [k for k in notes if k != RULES_PAGE])
    if name == "note_delete":
        return "Torn out." if notes.pop(key, None) is not None else f"There is no page called '{key}'."
    return "Unknown notebook action."


# ---------------------------------------------------------------- a step in the life
def turn(world, a):
    content = observe(world, a)
    if a.pop("just_woke", False):
        remembered = (f"This is what you remember:\n{a['memory']}" if a["memory"]
                      else "You remember nothing.")
        content = f"You wake up. {remembered}\n\n{content}"
    a["messages"].append({"role": "user", "content": content})
    log(a, f"\n===== t={world['tick']} day {a['day']} =====\n{content}")

    for _ in range(INNER_CALLS):
        resp = chat(a["messages"], TOOLS)
        msg = resp["choices"][0]["message"]
        out = assistant_turn(msg)
        calls = out.get("tool_calls", [])
        a["messages"].append(out)
        if msg.get("reasoning_content"):  # hidden thinking (DeepSeek and others); logged, not sent back
            log(a, f"[reasoning] {msg['reasoning_content']}")
            event(world, a, "reasoning", msg["reasoning_content"])
        if out["content"]:
            log(a, f"[thinks] {out['content']}")
            event(world, a, "think", out["content"])
        if not calls:
            log(a, "[no action: time passes]")
            event(world, a, "idle", "does nothing; time passes")
            break

        acted = False
        for c in calls:
            name = c["function"]["name"]
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            if name in WORLD_ACTIONS:
                result = "You already acted this step. Ignored." if acted else act(world, a, name, args)
                acted = True
            elif name == "run_js":
                result = run_js(args.get("code", ""))
            else:
                result = notebook(a, name, args)
            log(a, f"[{name}] {json.dumps(args, ensure_ascii=False)} -> {result}")
            shown = ", ".join(json.dumps(v, ensure_ascii=False) for v in args.values())
            kind = "note" if name.startswith("note_") else "code" if name == "run_js" else "act"
            event(world, a, kind, f"{name}({shown}) → {result}")
            a["messages"].append({"role": "tool", "tool_call_id": c.get("id", ""), "content": result})

        usage = resp.get("usage") or {}
        # thinking counts toward the day, hidden reasoning included: thinking hard makes you tired sooner
        # mind only drains during a day: a long think is spent for good, it doesn't come back when the next one is short
        a["tokens"] = max(a["tokens"], usage.get("total_tokens") or estimate_tokens(a["messages"]))
        if acted or a["tokens"] >= CONTEXT_BUDGET:
            break


def fall_asleep(world, a):
    prompt = (f"You are falling asleep. Everything from today will fade except what you write now. "
              f"You may still write in your notebook first. Then reply with what you want to remember, "
              f"in your own words, as plain text, at most {MEMORY_WORDS} words. "
              f"That reply replaces the memory you woke up with.")
    msgs = a["messages"] + [{"role": "user", "content": prompt}]
    memory = ""
    try:
        for _ in range(4):                                   # notebook writes, then the memory
            out = assistant_turn(chat(msgs, TOOLS)["choices"][0]["message"])
            msgs.append(out)
            for c in out.get("tool_calls", []):
                name = c["function"]["name"]
                try:
                    args = json.loads(c["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                result = (notebook(a, name, args) if name.startswith("note_")
                          else "You are falling asleep. Only your notebook works now.")
                log(a, f"[{name}] {json.dumps(args, ensure_ascii=False)} -> {result} (at bedtime)")
                if name.startswith("note_"):
                    shown = ", ".join(json.dumps(v, ensure_ascii=False) for v in args.values())
                    event(world, a, "note", f"{name}({shown}) → {result}")
                msgs.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": result})
            if out["content"].strip():                     # the memory (possibly after notes in the same reply)
                memory = out["content"]
                break
            if not out.get("tool_calls"):                  # an empty reply: ask once more
                msgs.append({"role": "user", "content": "Now reply with your memory as plain text."})
    except RuntimeError as e:
        print(f"  {a['name']} could not write a memory: {e}")
    memory = " ".join(memory.split()[: int(MEMORY_WORDS * 1.5)])  # hard cap
    a["memory"] = memory
    log(a, f"\n----- falls asleep at t={world['tick']} -----\n[memory] {memory}")
    with open(os.path.join(LOG_DIR, f"{a['name']}.memories.md"), "a") as f:
        f.write(f"## Day {a['day']} (fell asleep at step {world['tick']}, energy {a['energy']:g})\n\n"
                f"{memory}\n\n")
    event(world, a, "sleep", memory or "(remembers nothing)")
    print(f"  {a['name']} falls asleep (day {a['day']}).")
    a.update(asleep_until=world["tick"] + SLEEP_TICKS, messages=[], tokens=0, go_sleep=False)
    a["day"] += 1


def wake(world, a):
    a.update(asleep_until=None, just_woke=True,
             messages=[{"role": "system", "content": system_prompt(a["name"])}])
    event(world, a, "wake", f"wakes up (day {a['day']})")
    print(f"  {a['name']} wakes up (day {a['day']}).")


def die(world, a):
    a["alive"] = False
    world.setdefault("bodies", []).append({"name": a["name"], "x": a["x"], "y": a["y"], "tick": world["tick"]})
    if HEIR_DELAY:
        a["heir_at"] = world["tick"] + random.randint(*HEIR_DELAY)
    drop_food(world, a["x"], a["y"], len(a["carry"]))
    a["carry"] = []
    log(a, f"\n##### died at t={world['tick']} on day {a['day']} #####")
    event(world, a, "die", f"died on day {a['day']}")
    print(f"  {a['name']} died at step {world['tick']}, on day {a['day']}.")
    for b in others(world, a):
        if b["alive"] and not b["asleep_until"] and dist(a, b) <= VIEW:
            b["inbox"].append(f"{a['name']} collapsed and stopped moving.")


def new_name(world):
    used = {a["name"] for a in world["agents"]}
    for n in NAMES + MORE_NAMES:
        if n not in used:
            return n
    k = 2
    while f"{MORE_NAMES[k % len(MORE_NAMES)]}{k}" in used:
        k += 1
    return f"{MORE_NAMES[k % len(MORE_NAMES)]}{k}"


def heir(world, dead):
    """Someone new wakes up where the dead one fell, remembering nothing, holding their notebook as if it were their own."""
    name = new_name(world)
    body = next((b for b in reversed(world.get("bodies", [])) if b["name"] == dead["name"]), dead)
    a = {"name": name, "x": body["x"], "y": body["y"], "energy": START_ENERGY, "carry": [],   # wakes beside the body
         "alive": True, "asleep_until": None, "day": 1, "memory": "", "notes": dict(dead["notes"]),
         "messages": [], "just_woke": True, "inbox": [], "tokens": 0, "go_sleep": False, "notebook_of": dead["name"]}
    world["agents"].append(a)
    dead.pop("heir_at", None)
    dead["heir"] = name
    log(a, f"##### {name} wakes up at t={world['tick']} at ({a['x']},{a['y']}), holding {dead['name']}'s notebook #####")
    event(world, a, "heir", f"wakes up for the first time at ({a['x']},{a['y']}), holding {dead['name']}'s notebook")
    wake(world, a)


def step(world):
    world["tick"] += 1
    for a in list(world["agents"]):
        if (not a["alive"] and a.get("heir_at") and world["tick"] >= a["heir_at"]
                and sum(b["alive"] for b in world["agents"]) < MAX_ALIVE):
            heir(world, a)
    if random.random() < FOOD_SPAWN:
        spawn_food(world)
    agents = [a for a in world["agents"] if a["alive"]]
    random.shuffle(agents)
    for a in agents:
        if a["asleep_until"]:
            if world["tick"] < a["asleep_until"]:
                continue
            wake(world, a)
        turn(world, a)
        if a["go_sleep"] or a["tokens"] >= CONTEXT_BUDGET:
            fall_asleep(world, a)
        save(world)                     # the web page sees each agent's move as it happens, not only at the end of the step
    deal_food(world)
    for a in agents:
        rot(world, a)
        a["energy"] -= MOVE_COST if a.pop("moved", False) else STILL_COST
        if a["energy"] <= 0:
            die(world, a)


def frame(world):
    """One line per step in logs/frames.jsonl: where everyone is and what's on the ground, for the web page's replay."""
    os.makedirs(LOG_DIR, exist_ok=True)
    keep = ("name", "x", "y", "energy", "carry", "alive", "asleep_until", "day", "tokens")
    agents = [{**{k: a[k] for k in keep}, "notes": list(a["notes"])} for a in world["agents"]]
    with open(os.path.join(LOG_DIR, "frames.jsonl"), "a") as f:
        f.write(json.dumps({"tick": world["tick"], "food": world["food"], "agents": agents, "bodies": world.get("bodies", [])},
                           ensure_ascii=False) + "\n")


def save(world):
    world["model"] = MODEL
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(world, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def status(world):
    parts = []
    for a in world["agents"]:
        s = "dead" if not a["alive"] else f"{a['energy']:g}e {len(a['carry'])}f" + (" zz" if a["asleep_until"] else "")
        parts.append(f"{a['name']}[{s}]")
    return f"t={world['tick']} food={sum(world['food'].values())} " + " ".join(parts)


def main():
    p = argparse.ArgumentParser(description="Agents that forget.")
    p.add_argument("--agents", type=int, default=3)
    p.add_argument("--ticks", type=int, default=1000, help="steps to run in this session")
    p.add_argument("--resume", action="store_true", help=f"continue from {STATE_FILE}")
    p.add_argument("--seed", type=int, default=None)
    args = p.parse_args()

    if args.seed is not None:
        random.seed(args.seed)
    if args.resume:
        with open(STATE_FILE) as f:
            world = json.load(f)
        for a in world["agents"]:  # settings may have changed since the run was saved
            a["energy"] = min(a["energy"], MAX_ENERGY)
            a["carry"] = sorted(a["carry"])[-CARRY_MAX:]
            # the notebook's "rules" page is now the world's, read-only: keep an agent's own "rules" pages as my_rules
            for k in [k for k in a["notes"] if SHOW_RULES and (k == RULES_PAGE or re.fullmatch(RULES_PAGE + r"_\d+", k))]:
                a["notes"]["my_" + k] = a["notes"].pop(k)
            if not a["alive"] and HEIR_DELAY and "heir_at" not in a and "heir" not in a:   # died before newcomers existed
                world.setdefault("bodies", [])
                if not any(b["name"] == a["name"] for b in world["bodies"]):
                    world["bodies"].append({"name": a["name"], "x": a["x"], "y": a["y"], "tick": world["tick"]})
                a["heir_at"] = world["tick"] + random.randint(*HEIR_DELAY)
    else:
        if os.path.exists(STATE_FILE):
            raise SystemExit(f"{STATE_FILE} exists. Use --resume, or delete it (and {LOG_DIR}/) to start over.")
        world = new_world(min(args.agents, len(NAMES), MAX_ALIVE), args.seed)
        save(world)                     # so the web page can show the world right away, before anyone has thought
        frame(world)

    # Ctrl+C and kill both mean: save and stop (even if this process started with SIGINT ignored)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    print(f"model={MODEL} at {BASE_URL}")
    try:
        for _ in range(args.ticks):
            step(world)
            save(world)
            frame(world)
            print(status(world))
            if not HEIR_DELAY and not any(a["alive"] for a in world["agents"]):
                print("Everyone is dead.")
                break
    except KeyboardInterrupt:
        save(world)
        print("\nPaused. Run with --resume to continue.")
    except RuntimeError as e:
        save(world)
        print(f"\n{e}\nState saved. Fix the problem, then run with --resume.")


if __name__ == "__main__":
    main()
