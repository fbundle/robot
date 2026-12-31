#!/usr/bin/env python3
"""
game.py: agents that forget.

Agents live on a 2D grid. A step costs 1 energy when moving, 0.5 when not; at 0 they die for good.
Food restores energy, can be carried and shared.
Each agent's "day" lasts until its context budget fills up. Then it sleeps:
it writes its own compressed memory (lossy), and wakes up with only that.
A private notebook (key-value) survives sleep exactly as written (lossless).

No goals are given, and by default no rules either: they find out how the world works (settings: config.py).

Usage:
  export OPENAI_BASE_URL=http://localhost:11434/v1   # any OpenAI-compatible server
  export OPENAI_API_KEY=...                          # if needed
  export OPENAI_MODEL=...
  uv run game.py --ticks 2000                        # continues the run in logs/run.jsonl, or starts a new world
  uv run game.py --rewind 407                        # cut the run back to the end of step 407
  rm -rf logs && uv run game.py                      # start over (AGENTS in config.json, or --agents N)

Output:
  logs/run.jsonl           the whole run as a sequence of events (runlog.py): settings, every change to the
                           world and to each agent (conversations with their thinking, notes, memories), and the
                           feed. Continuing rebuilds the world from it; rewinding is cutting it.
"""
import argparse
import json
import os
import random
import re
import shutil
import signal
import subprocess

from config import CONFIG_FILE, load_config
from llm import BASE_URL, MODEL, chat, estimate_tokens
import runlog


HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HERE, "logs")
RUN_FILE = os.path.join(LOG_DIR, "run.jsonl")        # the run: only what the game can't work out itself (runlog.py)
INPUTS = None                                        # runlog.Inputs: the log, replayed and then added to
WATCH = None                                         # set by a viewer (web.py) to see the world after each turn

DIRS = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0),
        "northeast": (1, -1), "northwest": (-1, -1), "southeast": (1, 1), "southwest": (-1, 1)}

# The system prompt only says who you are. The rules live in the notebook, on a page that can't be changed:
# knowing them means reading them, and reading costs mind.

# ---------------------------------------------------------------- settings (config.py, config.json)
CFG = load_config()
SETTINGS = None          # the settings in force, as written in the log


def apply_settings(cfg):
    """Make these the settings in force: from config.json, or from the log while replaying a run."""
    global SETTINGS, SYSTEM, TOOLS
    SETTINGS = dict(cfg)
    c = type(CFG).model_validate(cfg)
    g = globals()
    for k in type(CFG).model_fields:
        g[k] = getattr(c, k)
    SYSTEM = SYSTEM_SHOWN if SHOW_RULES else SYSTEM_HIDDEN
    TOOLS = make_tools()


SYSTEM_SHOWN = """You are {name}.

You have a private notebook (note_* tools). It has a page called "rules"."""
SYSTEM_HIDDEN = """You are {name}.

You have a private notebook (note_* tools)."""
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
    return {"name": name, "params": params, **({"desc": desc} if SHOW_RULES else {})}

S, I = {"type": "string"}, {"type": "integer"}


def make_tools():
    return [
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


apply_settings(CFG.model_dump(mode="json"))
WORLD_ACTIONS = {"move", "eat", "give", "take", "say", "wait", "sleep"}


# ---------------------------------------------------------------- logging
def tally(world, usage):
    """Running totals of what the model was sent and wrote, for cost: cached input is ~50x cheaper on DeepSeek."""
    u = world.setdefault("usage", {"calls": 0, "cache_hit": 0, "cache_miss": 0, "output": 0, "thinking": 0})
    u["calls"] += 1
    for k in ("cache_hit", "cache_miss", "output", "thinking"):
        u[k] = u.get(k, 0) + usage.get(k, 0)



FEED = None          # set by a viewer (web.py) to hear what happens; the game itself keeps no feed


def tell(text):
    """Print, but not while replaying the log: that already happened."""
    if INPUTS is None or INPUTS.is_live:
        print(text)


def event(world, a, kind, text):
    """Tell a viewer what just happened. Not logged: it all follows from the run log."""
    if FEED:
        FEED({"t": world["tick"], "agent": a["name"], "kind": kind, "text": text})

# ---------------------------------------------------------------- what the game can't work out: from the log, or made now
def draw(world, kind, make):
    """A draw of chance: the logged one while replaying, otherwise make() it now and log it."""
    e = INPUTS.get(world["tick"], "rand", rand=kind)
    if e:
        return e["v"]
    v = make()
    INPUTS.put({"t": world["tick"], "rand": kind, "v": v})
    return v


class Halt(Exception):
    """The step was cut short: a run stopped while waiting for a reply, by a version of the game that then went on
    with the next step (logged as a reply of null). The rest of the step never happened."""


def ask(world, a):
    """The model's reply to an agent's conversation, and its token counts: logged, or asked now."""
    e = INPUTS.get(world["tick"], "reply", agent=a["name"])
    if e:
        if e["reply"] is None:
            raise Halt()
        return e["reply"], e["usage"]
    reply, usage = chat(a["messages"], TOOLS)
    INPUTS.put({"t": world["tick"], "agent": a["name"], "reply": reply, "usage": usage})
    return reply, usage


def js(world, a, code):
    """What an agent's JavaScript printed: logged, or run now (timing makes it not quite repeatable)."""
    e = INPUTS.get(world["tick"], "js", agent=a["name"])
    if e:
        return e["js"]
    out = run_js(code)
    INPUTS.put({"t": world["tick"], "agent": a["name"], "js": out})
    return out


def new_world(n_agents):
    world = {"tick": 0, "food": {}, "agents": [], "bodies": []}

    def make():
        # everyone starts together in the middle, within earshot, so they can plan before splitting up
        cells = random.sample([(W // 2 + dx, H // 2 + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)], n_agents)
        food = {}
        for _ in range(FOOD_START):
            if len(food) < FOOD_MAX:
                k = f"{random.randrange(W)},{random.randrange(H)}"
                food[k] = food.get(k, 0) + random.randint(*FOOD_PILE)
        return {"agents": cells, "food": food}
    start = draw(world, "start", make)
    world["food"] = dict(start["food"])
    for i, (x, y) in enumerate(start["agents"]):
        world["agents"].append({
            "name": NAMES[i], "x": x, "y": y, "energy": START_ENERGY, "carry": [],
            "alive": True, "asleep_until": None, "day": 1, "memory": "", "notes": {},
            "messages": [{"role": "system", "text": system_prompt(NAMES[i])}],
            "just_woke": True, "inbox": [], "tokens": 0, "go_sleep": False})
    return world


def system_prompt(name):
    return SYSTEM.format(name=name)


def rules_text():
    return RULES.format(W=W, H=H, FOOD_VALUE=FOOD_VALUE,
                         MAX_ENERGY=MAX_ENERGY, NOTE_KEYS=NOTE_KEYS, NOTE_CHARS=NOTE_CHARS,
                         CARRY_MAX=CARRY_MAX, FOOD_SPOIL=FOOD_SPOIL, SLEEP_TICKS=SLEEP_TICKS, VIEW=VIEW, HEAR=HEAR,
                         MOVE_COST=f"{MOVE_COST:g}", MOVE_COST_DIAG=f"{MOVE_COST + DIAGONAL_EXTRA:g}", STILL_COST=f"{STILL_COST:g}")


def new_pile(world):
    """Where food appears this step, if it does: [cell, amount] or None."""
    if random.random() >= FOOD_SPAWN or len(world["food"]) >= FOOD_MAX:
        return None
    return [f"{random.randrange(W)},{random.randrange(H)}", random.randint(*FOOD_PILE)]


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
        if len(group) > 1:                  # who is dealt to first
            order = draw(world, "share", lambda: random.sample([a["name"] for a in group], len(group)))
            group.sort(key=lambda a: order.index(a["name"]))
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
        if not b:
            return f"There is no one called {args.get('who')} you can take from."
        whom = b["name"] if b["alive"] else f"{b['name']}'s body"      # death is sleeping forever
        if dist(a, b) > 1:
            return f"{whom} is too far away. You must be on the same or a neighboring cell."
        if b["alive"] and not b["asleep_until"]:
            return f"{b['name']} is awake. You can only take food from someone who is asleep."
        if not b["carry"]:
            return f"{whom} has no food."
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
                c["inbox"].append(f"You see {a['name']} take {n} food from {b['name']} while {b['name']} sleeps."
                                  if b["alive"] else f"You see {a['name']} take {n} food from {b['name']}'s body.")
        return f"You took {n} food from {whom}. {carrying(world, a)}"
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
        tell(f'  {a["name"]} says: "{text}"' + (f" (heard by {', '.join(heard + sleeping)})" if heard or sleeping else ""))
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
def converse(world, a, handle, until, tries):
    """Let the model answer the agent's conversation, reply after reply until until(reply) or `tries` replies.
    handle(name, args) carries out each tool call; what it gives back goes into the conversation. The thinking
    stays in the conversation too, so the agent knows later why it did what it did."""
    for _ in range(tries):
        reply, usage = ask(world, a)
        tally(world, usage)
        a["messages"].append(reply)
        if reply.get("thinking"):
            event(world, a, "reasoning", reply["thinking"])
        for c in reply.get("calls", []):
            result = handle(c["name"], c["args"])
            shown = ", ".join(json.dumps(v, ensure_ascii=False) for v in c["args"].values())
            kind = "note" if c["name"].startswith("note_") else "code" if c["name"] == "run_js" else "act"
            event(world, a, kind, f"{c['name']}({shown}) → {result}")
            a["messages"].append({"role": "result", "id": c["id"], "text": result})
        # mind only drains during a day: a long think is spent for good, it doesn't come back when the next one is short
        a["tokens"] = max(a["tokens"], usage.get("tokens") or estimate_tokens(a["messages"]))
        if until(reply):
            return reply
    return None


def turn(world, a):
    text = observe(world, a)
    if a.pop("just_woke", False):
        remembered = f"This is what you remember:\n{a['memory']}" if a["memory"] else "You remember nothing."
        text = f"You wake up. {remembered}\n\n{text}"
    a["messages"].append({"role": "user", "text": text})
    acted = []

    def handle(name, args):
        if name in WORLD_ACTIONS:                    # one action a step; notebook and run_js are free
            if acted:
                return "You already acted this step. Ignored."
            acted.append(name)
            return act(world, a, name, args)
        if name == "run_js":
            return js(world, a, args.get("code", ""))
        return notebook(a, name, args)

    def until(reply):
        if reply.get("text"):
            event(world, a, "think", reply["text"])
        if not reply.get("calls"):
            event(world, a, "idle", "does nothing; time passes")
        return acted or not reply.get("calls") or a["tokens"] >= CONTEXT_BUDGET

    converse(world, a, handle, until, INNER_CALLS)


def fall_asleep(world, a):
    a["messages"].append({"role": "user", "text": (
        f"You are falling asleep. Everything from today will fade except what you write now. "
        f"You may still write in your notebook first. Then reply with what you want to remember, "
        f"in your own words, as plain text, at most {MEMORY_WORDS} words. "
        f"That reply replaces the memory you woke up with.")})

    def handle(name, args):
        return notebook(a, name, args) if name.startswith("note_") else "You are falling asleep. Only your notebook works now."

    def until(reply):
        if reply.get("text", "").strip():            # the memory (possibly after notes in the same reply)
            return True
        if not reply.get("calls"):                   # an empty reply: ask once more
            a["messages"].append({"role": "user", "text": "Now reply with your memory as plain text."})
        return False

    try:
        reply = converse(world, a, handle, until, 4)
    except RuntimeError as e:
        tell(f"  {a['name']} could not write a memory: {e}")
        reply = None
    a["memory"] = " ".join((reply or {}).get("text", "").split()[: int(MEMORY_WORDS * 1.5)])  # hard cap
    event(world, a, "sleep", a["memory"] or "(remembers nothing)")
    tell(f"  {a['name']} falls asleep (day {a['day']}).")
    a.update(asleep_until=world["tick"] + SLEEP_TICKS, messages=[], tokens=0, go_sleep=False)
    a["day"] += 1


def wake(world, a):
    a.update(asleep_until=None, just_woke=True,
             messages=[{"role": "system", "text": system_prompt(a["name"])}])
    event(world, a, "wake", f"wakes up (day {a['day']})")
    tell(f"  {a['name']} wakes up (day {a['day']}).")


def die(world, a):
    a["alive"] = False
    world.setdefault("bodies", []).append({"name": a["name"], "x": a["x"], "y": a["y"], "tick": world["tick"]})
    if HEIR_DELAY:
        a["heir_at"] = world["tick"] + draw(world, "heir_delay", lambda: random.randint(*HEIR_DELAY))
    event(world, a, "die", f"died on day {a['day']}")
    tell(f"  {a['name']} died at step {world['tick']}, on day {a['day']}.")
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
    event(world, a, "heir", f"wakes up for the first time at ({a['x']},{a['y']}), holding {dead['name']}'s notebook")
    wake(world, a)


def step(world):
    world["tick"] += 1
    for a in list(world["agents"]):
        if (not a["alive"] and a.get("heir_at") and world["tick"] >= a["heir_at"]
                and sum(b["alive"] for b in world["agents"]) < MAX_ALIVE):
            heir(world, a)
    alive = [a["name"] for a in world["agents"] if a["alive"]]
    chance = draw(world, "step", lambda: {"order": random.sample(alive, len(alive)), "food": new_pile(world)})
    if chance["food"]:
        cell, n = chance["food"]
        world["food"][cell] = world["food"].get(cell, 0) + n
    agents = sorted((a for a in world["agents"] if a["alive"]), key=lambda a: chance["order"].index(a["name"]))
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
    for a in world["agents"]:
        if not a["alive"]:                  # food on a body rots like any carried food
            a["carry"] = [t for t in a["carry"] if world["tick"] - t < FOOD_SPOIL]
    for a in agents:
        rot(world, a)
        a["energy"] -= MOVE_COST if a.pop("moved", False) else STILL_COST
        if a["energy"] <= 0:
            die(world, a)


def save(world):
    """Nothing to save: the log already has all it needs. A viewer gets to see the world here."""
    if WATCH:
        WATCH(world)


def cost_line(world):
    u = world.get("usage")
    if not u or not u["calls"]:
        return ""
    total_in = u["cache_hit"] + u["cache_miss"]
    return (f"  [{u['calls']} calls, input {total_in:,} tokens ({100 * u['cache_hit'] // max(total_in, 1)}% cached), "
            f"output {u['output']:,} ({u['thinking']:,} thinking)]")


def status(world):
    parts = []
    for a in world["agents"]:
        s = "dead" if not a["alive"] else f"{a['energy']:g}e {len(a['carry'])}f" + (" zz" if a["asleep_until"] else "")
        parts.append(f"{a['name']}[{s}]")
    return f"t={world['tick']} food={sum(world['food'].values())} " + " ".join(parts)


def main():
    """The game is an event processor: it plays the run log from the start, under today's rules, and then goes
    on making new events (asking the model, drawing chance) and adding them to the log."""
    global INPUTS
    p = argparse.ArgumentParser(description="Agents that forget.")
    p.add_argument("--agents", type=int, default=None, help="agents in a new world, instead of AGENTS from the config (ignored when continuing)")
    p.add_argument("--ticks", type=int, default=1000, help="steps to run live in this session, after replaying the log")
    p.add_argument("--rewind", type=int, metavar="STEP", help="cut the run back to the end of STEP, then stop")
    args = p.parse_args()

    if args.rewind is not None:
        if not os.path.exists(RUN_FILE):
            raise SystemExit(f"There is no run to rewind ({RUN_FILE}).")
        dropped = runlog.cut(RUN_FILE, args.rewind)
        print(f"Rewound to the end of step {args.rewind}: dropped {dropped} lines. Run it again to continue from there.")
        return
    changed = [k for k, v in CFG.model_dump().items() if v != type(CFG)().model_dump()[k]]
    print(f"Settings: {CONFIG_FILE}" + (f" (changed: {', '.join(changed)})" if changed else " (all defaults)") if os.path.exists(CONFIG_FILE) else "Settings: the defaults (no config.json)")
    now = CFG.model_dump(mode="json")
    logged = {"config": None}
    world = None

    def on_config(cfg):                 # the log switches settings where they changed
        logged["config"] = cfg
        apply_settings(cfg)

    def on_live():                      # the end of the log: today's settings, written down if they're new
        t = world["tick"] if world else 0
        if logged["config"] != now:
            INPUTS.put({"t": t, "config": now})
            on_config(now)
        print(f"Replayed the log up to step {t}; going on live." if t else f"A new world, recorded in {RUN_FILE}.")

    INPUTS = runlog.Inputs(RUN_FILE, on_config=on_config, on_live=on_live)
    print(f"Replaying {RUN_FILE} ({len(INPUTS.lines)} events)..." if INPUTS.lines else "No run yet, so starting a new world.")
    signal.signal(signal.SIGINT, signal.default_int_handler)      # Ctrl+C and kill both stop it cleanly
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    live_steps = 0
    try:
        world = new_world(min(args.agents or AGENTS, len(NAMES), MAX_ALIVE))
        world["model"] = MODEL
        if INPUTS.is_live:
            print(f"model={MODEL} at {BASE_URL}")
        while live_steps < args.ticks:
            was_live = INPUTS.is_live
            try:
                step(world)
            except Halt:
                pass
            save(world)
            if INPUTS.is_live:
                if not was_live:
                    print(f"model={MODEL} at {BASE_URL}")
                live_steps += 1
                print(status(world) + (cost_line(world) if world["tick"] % 10 == 0 else ""))
            if not HEIR_DELAY and not any(a["alive"] for a in world["agents"]):
                print("Everyone is dead.")
                break
    except KeyboardInterrupt:
        print(f"\nStopped at step {world['tick'] if world else 0}. Run it again to continue.")
    except RuntimeError as e:
        print(f"\n{e}\nStopped at step {world['tick'] if world else 0}. Fix the problem, then run it again to continue.")


if __name__ == "__main__":
    main()
