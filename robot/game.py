#!/usr/bin/env python3
"""
game.py: agents that forget.

Agents live on a 2D grid. A step costs 1 energy when moving, 0.5 when not; at 0 they die for good.
Food restores energy and can be carried, dropped and picked up again.
Each agent's "day" lasts until its context budget fills up. Then it sleeps:
it writes its own compressed memory (lossy), and wakes up with only that.
A diary (key-value pages) survives sleep exactly as written (lossless). The prompt says "Here is a diary", not whose.

No goals are given, and by default no rules either: they find out how the world works (settings: config.py).

Usage:
  export OPENAI_BASE_URL=http://localhost:11434/v1   # any OpenAI-compatible server
  export OPENAI_API_KEY=...                          # if needed
  export OPENAI_MODEL=...
  uv run game.py --ticks 2000                        # continues the run in logs/run.jsonl, or starts a new world
  uv run game.py --rewind 407                        # cut the run back to the end of step 407
  rm -rf logs && uv run game.py                      # start over (AGENTS in config.py, or --agents N)

Output:
  logs/run.jsonl           the whole run as a sequence of events (runlog.py): settings, every change to the
                           world and to each agent (conversations with their thinking, diaries, memories), and the
                           feed. Continuing rebuilds the world from it; rewinding is cutting it.
"""
import argparse
import json
import os
import math
import random
import re
import signal

from config import Config
from llm import BASE_URL, MODEL, chat, estimate_tokens
import runlog


HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HERE, "logs")
RUN_FILE = os.path.join(LOG_DIR, "run.jsonl")        # the run: only what the game can't work out itself (runlog.py)
INPUTS = None                                        # runlog.Inputs: the log, replayed and then added to
WATCH = None                                         # set by a viewer (web.py) to see the world after each turn

DIRS = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0),
        "northeast": (1, -1), "northwest": (-1, -1), "southeast": (1, 1), "southwest": (-1, 1)}

# The system prompt only says who you are. The rules live in the diary, on a page that can't be changed:
# knowing them means reading them, and reading costs mind.

# ---------------------------------------------------------------- settings (config.py)
CFG = Config()
SETTINGS = None          # the settings in force, as written in the log


def apply_settings(cfg):
    """Make these the settings in force: from config.py, or from the log while replaying a run."""
    global SETTINGS, SYSTEM, TOOLS
    SETTINGS = dict(cfg)
    c = type(CFG).model_validate(cfg)
    g = globals()
    for k in type(CFG).model_fields:
        g[k] = getattr(c, k)
    SYSTEM = SYSTEM_SHOWN if SHOW_RULES else SYSTEM_HIDDEN
    TOOLS = make_tools()


SYSTEM_SHOWN = """You are {name}.

Here is a diary (diary_* tools). It has a page called "rules"."""
SYSTEM_HIDDEN = "You are {name}."            # nothing else: the diary is found among the tools
RULES_PAGE = "rules"

RULES = """This is how your existence works:
- You live in a 2D world of {W}x{H} cells{shape}. Other beings live here too.
- A step spent moving costs {MOVE_COST} energy ({MOVE_COST_DIAG} diagonally). A step spent not moving (waiting, talking, eating, sleeping...) costs {STILL_COST}. At 0 energy you die, permanently.
- Eating one food restores {FOOD_VALUE} energy (max {MAX_ENERGY}). Food grows on trees. Each action moves 1 food: pick_tree and pick_ground pick it from a tree or the ground on your cell, take takes it from someone asleep or dead on your cell, and drop puts it on the ground. You can carry at most {CARRY_MAX}. To hand food to someone, drop it where they can pick it up. Food rots {FOOD_SPOIL} steps after it is first picked up, wherever it is after that; food that has never been picked up stays fresh.
- You can see {VIEW} cells in every direction.{terrain} Your voice carries {HEAR} cells: those that close who are awake hear you at once; those asleep find your words when they wake.
- Each step you take exactly one action: move, eat, pick_tree, pick_ground, take, drop, say, wait, or sleep.
- Someone who is asleep can't act, hear or see, but things can still be done to them: anyone on their cell can take food from them, as from the dead. Others can do the same to you while you sleep.
- Your mind starts each day at 100% and drains as you use it: thinking, reading the diary, and everything you see and hear all cost mind. At 0% mind you fall asleep, wherever you are. You may also choose to sleep earlier.
- You never see your energy or mind as numbers. You feel hungry when energy runs low and starving when it is nearly gone; you feel tired when your mind runs low. At 0 energy you die. At 0% mind you are forced to sleep.
- When you fall asleep, you write down what you want to remember. That is all you keep from today. Everything else fades.
- Here is a diary (diary_* tools). It survives sleep exactly as written. Using it does not cost a step. It has {DIARY_PAGES} pages of {DIARY_CHARS} characters; longer text continues on new pages (plan, plan_2, plan_3...).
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
        tool("pick_tree", f"Pick 1 food from a tree on your cell."),
        tool("pick_ground", f"Pick up 1 food lying on the ground on your cell."),
        tool("take", f"Take 1 food from someone asleep or dead on your cell.", who=S),
        tool("drop", "Put 1 food on the ground on your cell (the oldest you carry)."),
        *([tool("fish", "Try to catch a fish (1 food) in a river on your cell or next to you. It doesn't always work.")] if MAP else []),
        tool("say", "Say something out loud." + (f" Everyone within {HEAR} cells gets it: at once if awake, on waking if asleep." if SHOW_RULES else ""), text=S),
        tool("wait", "Do nothing this step."),
        tool("sleep", "Go to sleep now."),
        tool("diary_write", "Write a diary page. Overwrites the page if it exists.", key=S, value=S),
        tool("diary_read", "Read a diary page.", key=S),
        tool("diary_list", "List the names of the diary's pages."),
        tool("diary_delete", "Tear out a diary page.", key=S),
    ]


apply_settings(CFG.model_dump(mode="json"))
WORLD_ACTIONS = {"move", "eat", "pick_tree", "pick_ground", "take", "drop", "fish", "say", "wait", "sleep"}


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


def ask(world, a):
    """The model's reply to an agent's conversation, and its token counts: logged, or asked now."""
    e = INPUTS.get(world["tick"], "reply", agent=a["name"])
    if e:
        return e["reply"], e["usage"]
    reply, usage = chat(a["messages"], TOOLS)
    INPUTS.put({"t": world["tick"], "agent": a["name"], "reply": reply, "usage": usage})
    return reply, usage


def make_terrain(seed):
    """The map from its seed: rivers that cross the world from edge to edge, and mountain ranges.
    {cell: "river" | "mountain"}. The same seed always gives the same map, so nothing needs logging."""
    random = __import__("random").Random(seed)
    t = {}
    def stamp(cx, cy, r, kind):             # a filled disc
        for y in range(cy - r, cy + r + 1):
            for x in range(cx - r, cx + r + 1):
                k = cell(x, y)
                if k and (x - cx) ** 2 + (y - cy) ** 2 <= r * r + r:
                    t.setdefault(f"{k[0]},{k[1]}", kind)

    for vertical in (True, False):          # one river roughly north-south, one roughly east-west, 2 cells wide
        a, b = (W, H) if vertical else (H, W)
        p = random.randrange(a // 6, a - a // 6 - 1)
        for q in range(b):
            for w in (0, 1):
                x, y = (p + w, q) if vertical else (q, p + w)
                k = cell(x, y)
                if k:
                    t[f"{k[0]},{k[1]}"] = "river"
            p = max(0, min(a - 2, p + random.choice((-1, 0, 0, 1))))
    for _ in range(4):                      # mountain ranges: a winding ridge of overlapping peaks, in one piece
        while True:
            cx, cy = random.randrange(W), random.randrange(H)
            if max(abs(cx - W // 2), abs(cy - H // 2)) > 10:
                break
        dx, dy = random.choice(((1, 0), (0, 1), (1, 1), (1, -1)))
        for _ in range(random.randint(5, 9)):
            stamp(cx, cy, random.randint(1, 2), "mountain")
            cx, cy = cx + dx * 2 + random.randint(-1, 1), cy + dy * 2 + random.randint(-1, 1)
    # no holes: any patch of ground that mountains wall off from the rest of the world becomes mountain too
    outside, todo = set(), [(x, y) for x in range(W) for y in range(H) if x in (0, W - 1) or y in (0, H - 1)]
    while todo:
        x, y = todo.pop()
        if (x, y) in outside or not (0 <= x < W and 0 <= y < H) or t.get(f"{x},{y}") == "mountain":
            continue
        outside.add((x, y))
        todo += [(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)]
    for x in range(W):
        for y in range(H):
            if (x, y) not in outside and f"{x},{y}" not in t:
                t[f"{x},{y}"] = "mountain"
    return t


def set_map(world):
    """The map in force: MAP 0 is the plain meadow, any other number the seed of rivers and mountains."""
    if world.get("map", 0) != MAP:
        world["map"] = MAP
        world["terrain"] = make_terrain(MAP) if MAP else {}


def compass(dx, dy):
    """One of 8 directions for an offset (north is up, y smaller)."""
    names = ("east", "northeast", "north", "northwest", "west", "southwest", "south", "southeast")
    return names[round(math.atan2(-dy, dx) / (math.pi / 4)) % 8]


def terrain_at(world, x, y):
    return world.get("terrain", {}).get(f"{x},{y}")


def seeded(*key):
    """Chance that belongs to the world, from its seed (MAP): the same seed, step and key always give the same draw."""
    return random.Random(":".join(map(str, (MAP,) + key)))


def tree_cell(world, rng):
    """Where a new tree grows: not in a river or on a mountain; often near a river, which is fertile."""
    rivers = [k for k, v in world.get("terrain", {}).items() if v == "river"]
    for _ in range(100):
        if rivers and rng.random() < RIVER_FERTILE:
            rx, ry = map(int, rng.choice(rivers).split(","))
            k = cell(rx + rng.randint(-2, 2), ry + rng.randint(-2, 2))
        else:
            k = (rng.randrange(W), rng.randrange(H))
        if k and not terrain_at(world, *k):
            return f"{k[0]},{k[1]}"
    return f"{rng.randrange(W)},{rng.randrange(H)}"


def new_world(n_agents):
    world = {"tick": 0, "food": {}, "dropped": {}, "agents": [], "bodies": []}
    set_map(world)

    def make():
        # everyone starts together in the middle, within earshot, so they can plan before splitting up
        cells = random.sample([(W // 2 + dx, H // 2 + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)], n_agents)
        food, rng = {}, seeded("start")      # the first trees come from the world's seed
        for _ in range(FOOD_START):
            if len(food) < FOOD_MAX:
                k = tree_cell(world, rng)
                food[k] = food.get(k, 0) + rng.randint(*FOOD_PILE)
        return {"agents": cells, "food": food}
    start = draw(world, "start", make)
    world["food"] = dict(start["food"])
    for i, (x, y) in enumerate(start["agents"]):
        world["agents"].append({
            "name": NAMES[i], "x": x, "y": y, "energy": START_ENERGY, "carry": [],
            "alive": True, "asleep_until": None, "day": 1, "memory": "", "diary": {},
            "messages": [{"role": "system", "text": system_prompt(NAMES[i])}],
            "just_woke": True, "inbox": [], "tokens": 0, "go_sleep": False})
    return world


def system_prompt(name):
    return SYSTEM.format(name=name)


def rules_text():
    return RULES.format(W=W, H=H, FOOD_VALUE=FOOD_VALUE,
                         MAX_ENERGY=MAX_ENERGY, DIARY_PAGES=DIARY_PAGES, DIARY_CHARS=DIARY_CHARS,
                         CARRY_MAX=CARRY_MAX, FOOD_SPOIL=FOOD_SPOIL, SLEEP_TICKS=SLEEP_TICKS, VIEW=VIEW, HEAR=HEAR,
                         MOVE_COST=f"{MOVE_COST:g}", MOVE_COST_DIAG=f"{MOVE_COST + DIAGONAL_EXTRA:g}", STILL_COST=f"{STILL_COST:g}",
                         terrain=(f" Rivers and mountains cross the world: swimming a river cell costs {RIVER_COST:g} energy, trees grow more often near rivers, and you can fish in a river beside you; climbing onto a mountain cell costs {MOUNTAIN_COST:g} energy, no trees grow there, and from a mountain you see {MOUNTAIN_VIEW} cells." if MAP else ""),
                         shape=" that wraps around: walk off one side and you come back on the opposite side, so it has no edges or corners" if WRAP else " with edges you cannot cross",
)


def new_pile(world):
    """Where food appears this step, if it does: [cell, amount] or None."""
    rng = seeded("tree", world["tick"])     # from the world's seed
    if rng.random() >= FOOD_SPAWN or len(world["food"]) >= FOOD_MAX:
        return None
    return [tree_cell(world, rng), rng.randint(*FOOD_PILE)]


def food_at(world, x, y):
    """Food on the ground: fresh piles, which never rot, and food dropped there, which keeps rotting."""
    k = f"{x},{y}"
    return world["food"].get(k, 0) + len(world["dropped"].get(k, []))


def food_desc(world, x, y):
    """What food a cell holds, as agents see it: a tree, food lying on the ground, or both."""
    k = f"{x},{y}"
    tree, ground = world["food"].get(k, 0), len(world["dropped"].get(k, []))
    return " and ".join(([f"a tree with {tree} food"] if tree else []) + ([f"{ground} food on the ground"] if ground else []))


def wrap(d, size):
    """The shortest way across: around the world if it wraps (-size/2 < d <= size/2), else straight."""
    if not WRAP:
        return d
    d %= size
    return d - size if d > size // 2 else d


def cell(x, y):
    """The cell at (x, y), wrapped around if the world wraps; None past an edge."""
    if WRAP:
        return x % W, y % H
    return (x, y) if 0 <= x < W and 0 <= y < H else None


def delta(a, b):
    return wrap(b["x"] - a["x"], W), wrap(b["y"] - a["y"], H)


def dist(a, b):
    dx, dy = delta(a, b)
    return max(abs(dx), abs(dy))


def others(world, a):
    return [b for b in world["agents"] if b is not a]


# ---------------------------------------------------------------- perception
def observe(world, a):
    x, y = a["x"], a["y"]

    def where(dx, dy):
        return ", ".join(p for p in [
            f"{abs(dx)} {'east' if dx > 0 else 'west'}" if dx else "",
            f"{abs(dy)} {'south' if dy > 0 else 'north'}" if dy else ""] if p) or "on your cell"

    here = terrain_at(world, x, y)
    v = MOUNTAIN_VIEW if here == "mountain" else VIEW     # a mountain is a lookout
    lines = [f"Step {world['tick']}. You are at ({x},{y})"
             + {"mountain": ", on a mountain", "river": ", in a river"}.get(here, "") + ". "
             + carrying(world, a)]
    # what it can see, nearest first: people, then food
    for b in sorted(others(world, a), key=lambda b: dist(a, b)):
        if b["alive"] and dist(a, b) <= v:
            state = "asleep" if b["asleep_until"] else "awake"
            lines.append(f"{b['name']} is {where(*delta(a, b))} at ({b['x']},{b['y']}) ({state}).")
    for body in world.get("bodies", []):
        if dist(a, body) <= v:
            lines.append(f"The body of {body['name']} lies {where(*delta(a, body))} at ({body['x']},{body['y']}).")
    if food_at(world, x, y):
        lines.append(f"On your cell: {food_desc(world, x, y)}.")
    seen = sorted(((dx, dy) for dy in range(-v, v + 1) for dx in range(-v, v + 1)
                   if (dx, dy) != (0, 0) and cell(x + dx, y + dy) and food_at(world, *cell(x + dx, y + dy))),
                  key=lambda p: max(abs(p[0]), abs(p[1])))
    for dx, dy in seen:
        xx, yy = cell(x + dx, y + dy)
        lines.append(f"{food_desc(world, xx, yy)[0].upper()}{food_desc(world, xx, yy)[1:]} at ({xx},{yy}): {where(dx, dy)} of you.")
    if not seen and not food_at(world, x, y):
        lines.append(f"You see no food within {v} cells.")
    for kind in ("river", "mountain"):      # terrain in sight: grow the radius from 1 until it shows up
        for r in range(1, v + 1):
            ways = []
            for dy in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    k = cell(x + dx, y + dy)
                    if max(abs(dx), abs(dy)) == r and k and terrain_at(world, *k) == kind and compass(dx, dy) not in ways:
                        ways.append(compass(dx, dy))
            if ways:
                ways.sort(key=("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest").index)
                and_ = ways[0] if len(ways) == 1 else ", ".join(ways[:-1]) + " and " + ways[-1]
                lines.append(f"A {kind} {'right beside you' if r == 1 else f'{r} cells away'}, to the {and_}.")
                break
    if not WRAP:                            # the edge of the world is something you can see
        for name, d in (("west", x), ("east", W - 1 - x), ("north", y), ("south", H - 1 - y)):
            if d < v:
                lines.append(f"The world ends {d + 1} cell{'s' if d else ''} to the {name}: nothing lies beyond." if d
                             else f"The world ends right beside you to the {name}: nothing lies beyond.")
    if a["inbox"]:
        lines.append("")
        lines.extend(a["inbox"])
        a["inbox"] = []
    if a["energy"] <= HUNGRY_AT[1]:         # energy and mind are never shown as numbers: only felt when low
        lines.append("\nYou are starving.")
    elif a["energy"] <= HUNGRY_AT[0]:
        lines.append("\nYou are hungry.")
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
        to = cell(a["x"] + d[0], a["y"] + d[1])
        if not to:
            return f"You can't go {args['direction']}: the world ends there."
        nx, ny = to
        a["x"], a["y"] = nx, ny
        a["moved"] = True
        if d[0] and d[1]:
            a["energy"] -= DIAGONAL_EXTRA
        ground = terrain_at(world, nx, ny)
        a["energy"] -= {"river": RIVER_COST, "mountain": MOUNTAIN_COST}.get(ground, MOVE_COST) - MOVE_COST
        verb = {"river": "swam", "mountain": "climbed"}.get(ground, "moved")
        here = food_desc(world, nx, ny)
        return f"You {verb} {args['direction']}." + (f" Here: {here}." if here else "")
    if name == "eat":
        if not a["carry"]:
            return "You aren't carrying any food."
        a["carry"].sort()
        a["carry"].pop(0)                       # the oldest first
        full = a["energy"] + FOOD_VALUE >= MAX_ENERGY
        a["energy"] = min(MAX_ENERGY, a["energy"] + FOOD_VALUE)
        return "You ate. You feel full." if full else "You ate."
    if name in ("pick_tree", "pick_ground", "take", "fish") and len(a["carry"]) >= CARRY_MAX:
        return f"Your hands are full. You can carry {CARRY_MAX} food."
    if name == "pick_tree":                 # fresh food: it starts rotting now
        k = f"{a['x']},{a['y']}"
        if not world["food"].get(k):
            return "There is no tree with food on your cell."
        world["food"][k] -= 1
        if not world["food"][k]:
            del world["food"][k]
        a["carry"].append(world["tick"])
        return f"You picked 1 food from the tree at ({k}). {carrying(world, a)}"
    if name == "pick_ground":               # dropped food, still rotting; the freshest first
        k = f"{a['x']},{a['y']}"
        if not world["dropped"].get(k):
            return "There is no food on the ground on your cell."
        world["dropped"][k].sort()
        a["carry"].append(world["dropped"][k].pop())
        if not world["dropped"][k]:
            del world["dropped"][k]
        return f"You picked up 1 food from the ground at ({k}). {carrying(world, a)}"
    if name == "take":                      # from someone asleep or dead; the freshest first
        who = str(args.get("who", "")).strip().lower()
        b = next((b for b in others(world, a) if b["name"].lower() == who), None)
        if not b:
            return f"There is no one called {args.get('who')} you can take from."
        whom = b["name"] if b["alive"] else f"{b['name']}'s body"      # death is sleeping forever
        if (a["x"], a["y"]) != (b["x"], b["y"]):
            return f"{whom} is too far away. You must be on the same cell."
        if b["alive"] and not b["asleep_until"]:
            return f"{b['name']} is awake. You can only take food from someone who is asleep."
        if not b["carry"]:
            return f"{whom} has no food."
        b["carry"].sort()
        a["carry"].append(b["carry"].pop())
        for c in others(world, a):          # the sleeper isn't told; anyone awake who sees it is
            if c is not b and c["alive"] and not c["asleep_until"] and dist(a, c) <= VIEW:
                c["inbox"].append(f"You see {a['name']} take 1 food from {whom}.")
        return f"You took 1 food from {whom}. {carrying(world, a)}"
    if name == "fish" and MAP:              # from a river on your cell or next to it; the catch is the world's chance
        near = [cell(a["x"] + dx, a["y"] + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)]
        if not any(k and terrain_at(world, *k) == "river" for k in near):
            return "There is no river on your cell or next to you."
        if seeded("fish", world["tick"], a["name"]).random() >= FISH_CHANCE:
            return "You fished but caught nothing."
        a["carry"].append(world["tick"])
        return f"You caught a fish. {carrying(world, a)}"
    if name == "drop":                      # one piece, the oldest; it keeps rotting on the ground
        if not a["carry"]:
            return "You have no food to drop."
        a["carry"].sort()
        world["dropped"].setdefault(f"{a['x']},{a['y']}", []).append(a["carry"].pop(0))
        return f"You put 1 food on the ground. {carrying(world, a)}"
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
    """Cut text into pages of at most DIARY_CHARS characters, at a space when possible."""
    pages = []
    while len(text) > DIARY_CHARS:
        cut = text.rfind(" ", DIARY_CHARS // 2, DIARY_CHARS + 1)
        cut = cut if cut > 0 else DIARY_CHARS
        pages.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return pages + [text]


def diary(a, name, args):
    pages = a["diary"]
    key = str(args.get("key", ""))[:100]
    if SHOW_RULES and key == RULES_PAGE and name in ("diary_write", "diary_delete"):
        return f"The page '{RULES_PAGE}' can't be changed or torn out."
    if SHOW_RULES and name == "diary_read" and key == RULES_PAGE:
        return rules_text()
    if name == "diary_write":
        # a page holds DIARY_CHARS characters; longer text continues on new pages: team, team_2, team_3...
        chunks = split_pages(str(args.get("value", "")))
        m = re.fullmatch(r"(.+)_(\d+)", key)
        base, first = (m.group(1), int(m.group(2))) if m else (key, 1)
        names = [key] + [f"{base}_{first + i}" for i in range(1, len(chunks))]
        written = []
        for name_, chunk in zip(names, chunks):
            if name_ not in pages and len(pages) >= DIARY_PAGES:
                break
            pages[name_] = chunk
            written.append(name_)
        if not written:
            return f"The diary is full ({DIARY_PAGES} pages). Tear out a page first."
        result = "Written." if len(written) == 1 else f"Written on {len(written)} pages: {', '.join(written)}."
        if len(written) < len(chunks):
            result += f" The diary is full ({DIARY_PAGES} pages), so the rest was not written."
        nxt = f"{base}_{first + len(written)}"
        if nxt in pages:
            result += f" (A page called {nxt} still holds older text.)"
        return result
    if name == "diary_read":
        if key not in pages:
            return f"There is no page called '{key}'."
        m = re.fullmatch(r"(.+)_(\d+)", key)
        nxt = f"{m.group(1)}_{int(m.group(2)) + 1}" if m else f"{key}_2"
        return pages[key] + (f"\n(continues on {nxt})" if nxt in pages else "")
    if name == "diary_list":
        if not SHOW_RULES:
            return ", ".join(pages) or "The diary is empty."
        return ", ".join([RULES_PAGE] + [k for k in pages if k != RULES_PAGE])
    if name == "diary_delete":
        return "Torn out." if pages.pop(key, None) is not None else f"There is no page called '{key}'."
    return "Unknown diary action."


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
            kind = "diary" if c["name"].startswith("diary_") else "act"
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
        if name in WORLD_ACTIONS:                    # one action a step; the diary is free
            if acted:
                return "You already acted this step. Ignored."
            acted.append(name)
            return act(world, a, name, args)
        return diary(a, name, args)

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
        f"You may still write in the diary first. Then reply with what you want to remember, "
        f"in your own words, as plain text, at most {MEMORY_WORDS} words. "
        f"That reply replaces the memory you woke up with.")})

    def handle(name, args):
        return diary(a, name, args) if name.startswith("diary_") else "You are falling asleep. Only the diary works now."

    def until(reply):
        if reply.get("text", "").strip():            # the memory (possibly after diary writes in the same reply)
            return True
        if not reply.get("calls"):                   # an empty reply: ask once more
            a["messages"].append({"role": "user", "text": "Now reply with your memory as plain text."})
        return False

    try:
        reply = converse(world, a, handle, until, 4)
    except RuntimeError as e:
        tell(f"  {a['name']} could not write a memory: {e}")
        reply = None
    written = " ".join((reply or {}).get("text", "").split()[: int(MEMORY_WORDS * 1.5)])  # hard cap
    if written:
        a["memory"] = written
    event(world, a, "sleep", written or "(passed out before writing a memory: keeps the one it woke up with)")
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
    """Someone new wakes up where the dead one fell, remembering nothing, holding their diary as if it were their own."""
    name = new_name(world)
    body = next((b for b in reversed(world.get("bodies", [])) if b["name"] == dead["name"]), dead)
    a = {"name": name, "x": body["x"], "y": body["y"], "energy": START_ENERGY, "carry": [],   # wakes beside the body
         "alive": True, "asleep_until": None, "day": 1, "memory": "", "diary": dict(dead["diary"]),
         "messages": [], "just_woke": True, "inbox": [], "tokens": 0, "go_sleep": False, "diary_of": dead["name"]}
    world["agents"].append(a)
    dead.pop("heir_at", None)
    dead["heir"] = name
    event(world, a, "heir", f"wakes up for the first time at ({a['x']},{a['y']}), holding {dead['name']}'s diary")
    wake(world, a)


def step(world):
    world["tick"] += 1
    set_map(world)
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
    for a in world["agents"]:
        if not a["alive"]:                  # food on a body rots like any carried food
            a["carry"] = [t for t in a["carry"] if world["tick"] - t < FOOD_SPOIL]
    for k in list(world["dropped"]):        # and so does food dropped on the ground: once picked up, it rots
        world["dropped"][k] = [t for t in world["dropped"][k] if world["tick"] - t < FOOD_SPOIL]
        if not world["dropped"][k]:
            del world["dropped"][k]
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
    now = CFG.model_dump(mode="json")
    logged = {"config": None}
    world = None

    def on_config(cfg):                 # the log switches settings where they changed
        logged["config"] = cfg
        apply_settings(cfg)

    def on_live():                      # the end of the log; a new run starts with the settings in config.py
        t = world["tick"] if world else 0
        if logged["config"] is None:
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
            step(world)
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
