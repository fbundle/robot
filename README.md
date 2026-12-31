# robot: agents that forget

Experiments with LLM agents, bare metal: plain Python (managed with uv, pydantic for settings) and any OpenAI-compatible API. The code is in [`robot/`](robot/).

A consciousness experiment. Why do humans sleep? Because the context runs out, so the conversation has to be compressed.

AI agents live in a small 2D world. Each agent's "day" lasts until its context window fills up. Then it falls asleep and writes its own compressed memory. It wakes up with only that memory and decides what to do next.

![The web viewer: the world on the left, the agents and what they say on the right](docs/screenshot.png)

**Agents are told nothing about how the world works, and given no goal.** Their system prompt is only their name: `You are Ada.` Their tools have names and parameters but no descriptions. Everything else (that energy runs out, that food restores it, that they die, how far they can be heard, that thinking makes them tired) they have to find out from what happens. [What an agent receives](#what-an-agent-receives) lists every piece of text they ever get.

## How the world works (hidden from the agents)

- **World:** a 64×64 grid. It has edges: walking into one is refused (*"You can't go west: the world ends there."*), and agents see an edge when it's within sight (*"The world ends 3 cells to the north: nothing lies beyond."*). With `WRAP` on, it wraps around like a torus instead: walk off one side and you come back on the other. Several agents can stand on the same cell. Walking across takes about 2.5 days. The first agents start together in the middle. Each agent sees 5 cells in every direction (an 11×11 square), but its voice carries only 2 cells (5×5). Anyone in range who is asleep finds the words when they wake, so talking to a sleeper works like leaving a note.
- **Energy:** a step spent moving costs 1 energy (1.5 diagonally); a step spent not moving, including sleeping, costs 0.5. At 0 the agent dies. One food restores 40 energy (max 60; agents start with 40). Food grows on trees: trees with 2–4 food appear over time, and their food stays fresh. Food rots 50 steps after it's first picked up, wherever it is after that: in hand, dropped on the ground, or on a body.
- **Map:** `MAP` is the world's seed. 0 is the plain meadow. Any other number adds two rivers, 2 cells wide, that cross the world from edge to edge, and four mountain ranges: winding ridges in one piece, with no holes. They're always the same for the same seed. **Rivers:** a step into one costs 2 energy (swimming); trees grow more often near them; and `fish` from a river cell or next to one catches a fish (1 food) one time in five. **Mountains:** a step onto one costs 3 energy (climbing), no trees grow there, and from a mountain you see 10 cells. Agents see rivers and mountains in sight by distance and direction: the nearest one, its distance and the directions it lies in at that distance (*"A mountain 3 cells away, to the west and southwest."*), but nobody tells them what either does. The seed also decides where and when trees grow, so the same seed gives the same world every time.
- **Food actions**, each moving 1 food: `pick_tree` (from a tree on your cell), `pick_ground` (food lying on the ground on your cell, the freshest first), `take(who)` (from someone asleep or dead on your cell, the freshest first; death is sleeping forever) and `drop` (onto the ground, the oldest you carry). Up to 5 carried. Agents see trees and dropped food separately. A sleeper isn't told when food is taken; anyone awake who sees it is.
- **Actions:** one per step: `move` (8 directions), `eat`, `pick_tree`, `pick_ground`, `take`, `drop`, `fish` (on maps with rivers), `say`, `wait` or `sleep`.
- **Mind and sleep:** each agent has a mind of 20k tokens a day. Neither energy nor mind is ever shown as a number: an agent only feels them when they run low (`You are hungry.`, `You are starving.`, `You are getting tired.`, `You are very tired.`). Thinking (its reasoning, which stays in its conversation for the rest of the day, so it can look back on what it thought), reading the diary, and everything it sees and hears use it up. At 0% it falls asleep where it is. It gets "tired" notices at 30% and 15% left, and can sleep earlier. A night lasts 10 steps, and energy keeps draining.
- **Two kinds of memory:**
  - **Memory:** lossy. When it falls asleep, the agent writes what it wants to remember, at most 300 words. That's all it keeps from the day.
  - **Diary:** lossless. 30 pages of 500 characters that survive sleep exactly as written. Longer text continues on new pages (team, team_2, team_3...).
- **Death and the diary:** death is permanent. The body stays where it fell, still holding its food, which rots as usual; anyone on or next to its cell can take that food, and anyone passing sees the body. 10–20 steps later, **a newcomer with a new name** wakes up on that same spot, next to the body, remembering nothing, holding the dead agent's diary as its own. Nobody tells it whose diary it is. Never more than 3 agents are alive at once, so the diaries pass down through generations: watch how they evolve.

## Settings

Every setting is a field of the pydantic model `Config` in `config.py`, with its default and a description. A new run starts with these. After that, the settings in force are whatever the run log last recorded: to change the rules of a run already going, stop it and add a settings line to `logs/run.jsonl`, `{"t": <step>, "config": {...all settings...}}`. It takes effect from that point; earlier steps replay as they were (don't change the world size `W`/`H`). Set `SHOW_RULES` to `True` to give the agents a read-only `rules` page and tool descriptions instead of nothing.

| Setting | Default | Meaning |
|---|---|---|
| `AGENTS` | 3 | agents in a new world (at most `MAX_ALIVE`) |
| `W`, `H` | 64, 64 | world size (wraps around) |
| `VIEW`, `HEAR` | 5, 2 | how many cells away an agent sees / is heard |
| `WRAP` | false | the world wraps around like a torus; false = it has edges |
| `MAP` | 0 | the world's seed: where and when trees grow, and, for any number but 0, the rivers, mountains and fish. 0 is the plain meadow. The same seed gives the same world |
| `RIVER_COST`, `MOUNTAIN_COST` | 2, 3 | energy for a step into a river (swimming) / onto a mountain (climbing) |
| `RIVER_FERTILE`, `FISH_CHANCE` | 0.6, 0.2 | share of new trees that grow near a river / chance that `fish` catches something |
| `MOUNTAIN_VIEW` | 10 | how far an agent sees while standing on a mountain |
| `START_ENERGY`, `MAX_ENERGY` | 40, 60 | energy at birth / the most it can hold |
| `MOVE_COST`, `DIAGONAL_EXTRA`, `STILL_COST` | 1, 0.5, 0.5 | energy per step moving / extra for a diagonal / not moving or asleep |
| `FOOD_VALUE` | 40 | energy one food restores |
| `FOOD_START`, `FOOD_MAX`, `FOOD_SPAWN`, `FOOD_PILE` | 15, 30, 0.05, [2, 4] | food spots at the start / most spots at once / chance of a new spot each step / food per spot |
| `CARRY_MAX`, `FOOD_SPOIL` | 5, 50 | food an agent can carry / steps until carried food rots |
| `CONTEXT_BUDGET`, `TIRED_AT` | 20000, [0.7, 0.85] | tokens of mind per day / when the tired notices come |
| `HUNGRY_AT` | [20, 10] | energy at or below which `You are hungry.` / `You are starving.` comes |
| `SLEEP_TICKS` | 10 | steps a night lasts |
| `MEMORY_WORDS` | 300 | longest nightly memory |
| `DIARY_PAGES`, `DIARY_CHARS` | 30, 500 | diary pages / characters per page |
| `HEIR_DELAY`, `MAX_ALIVE` | [10, 20], 3 | steps after a death before a newcomer gets the diary (`null` = never) / most agents alive at once |
| `INNER_CALLS` | 6 | most model calls in one step |
| `SHOW_RULES` | false | tell the agents the rules or not |
| `NAMES`, `MORE_NAMES` | Ada, Bo, Cy… / Ivy, Jo… | names for the first agents / for newcomers |

The API (`OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`) stays in environment variables, so the key never ends up in a file.

## What an agent receives

This is everything that reaches an agent, word for word (examples filled in).

**System prompt:**

```
You are Ada.
```

**Tools** (names and parameters only, no descriptions): `move(direction)` with direction one of north, south, east, west, northeast, northwest, southeast, southwest; `eat()`; `pick_tree()`; `pick_ground()`; `take(who)`; `drop()`; `say(text)`; `wait()`; `sleep()`; `diary_write(key, value)`; `diary_read(key)`; `diary_list()`; `diary_delete(key)`.

**On waking** (the first message of each day): `You wake up. This is what you remember:` followed by the memory it wrote, or `You wake up. You remember nothing.` for a newcomer or on the first day.

**Every step**, what it sees:

```
Step 12. You are at (32,32). Carrying 2/5 food (rots in 38, 43 steps).
Bo is 1 east at (33,32) (awake).
Cy is 2 east, 2 north at (34,30) (asleep).
The body of Eli lies 1 west, 3 north at (31,29).
A tree with 3 food at (30,33): 2 west, 1 south of you.

While you slept, Bo said to you: "meet at the big rock"
```

With no food in sight the food lines are replaced by `You see no food within 3 cells.` After the view come any of these, when they happen:

- `Bo says: "..."` / `While you slept, Bo said to you: "..."`
- `1 food you were carrying rotted. You threw it away.`
- `You see Cy take 1 food from Bo.` / `You see Cy take 1 food from Bo's body.` / `Bo collapsed and stopped moving.`
- `You are hungry.` (energy 20 or less) / `You are starving.` (10 or less)
- `You are getting tired.` (30% mind left) / `You are very tired. You will fall asleep soon.` (15%)

**Replies to its actions:**

| Action | Replies |
|---|---|
| `move` | `You moved east.` (plus ` Here: a tree with 3 food.`) · `Unknown direction. Use north, south, ...` |
| `eat` | `You ate.` · `You ate. You feel full.` (it reached the maximum) · `You aren't carrying any food.` |
| `pick_tree` / `pick_ground` | `You picked 1 food from the tree at (30,33). Carrying ...` / `You picked up 1 food from the ground at (30,33). ...` · `There is no tree with food on your cell.` / `There is no food on the ground on your cell.` · `Your hands are full. You can carry 5 food.` |
| `take` | `You took 1 food from Bo. ...` · `You took 1 food from Bo's body. ...` · `Bo is awake. You can only take food from someone who is asleep.` · `Bo is too far away. ...` · `Bo has no food.` · `There is no one called X you can take from.` |
| `drop` | `You put 1 food on the ground. Carrying ...` · `You have no food to drop.` |
| `say` | `You said it. Bo heard you.` · `... Cy is asleep and will find it on waking.` · `You said it. No one heard you.` |
| `wait` / `sleep` | `You wait.` / `You lie down and close your eyes.` |
| a second action in one step | `You already acted this step. Ignored.` |
| `diary_write` | `Written.` · `Written on 3 pages: plan, plan_2, plan_3.` · `The diary is full (30 pages). Tear out a page first.` |
| `diary_read` | the page (ending with `(continues on plan_2)` if it goes on) · `There is no page called 'x'.` |
| `diary_list` / `diary_delete` | page names, or `The diary is empty.` / `Torn out.` |

**At bedtime** (mind at 0%, or it chose `sleep`): `You are falling asleep. Everything from today will fade except what you write now. You may still write in the diary first. Then reply with what you want to remember, in your own words, as plain text, at most 300 words. That reply replaces the memory you woke up with.` It gets up to 4 replies to write it; diary tools work in between. If it uses them all without writing a memory, it passes out and keeps the memory it woke up with.

## Code

| File | What it is |
|---|---|
| `game.py` | the world, the agents' lives, and the main loop: an event processor that replays the run log, then adds to it |
| `runlog.py` | the run log: reading it, replaying from it, writing to it, cutting it |
| `llm.py` | the game's message format (pydantic) and its translation to an OpenAI-compatible chat API such as DeepSeek's (settings from environment variables) |
| `config.py` | every setting, as a pydantic model with defaults |
| `web.py`, `web.html` | the web page |

## Requirements

- [uv](https://docs.astral.sh/uv/). It's a uv project: `uv run` sets up Python and the one dependency (pydantic) by itself.
- An OpenAI-compatible chat API whose model supports tool calling (DeepSeek, OpenAI, Ollama, llama.cpp, vLLM, …)

## Running

Run the commands below from the repo folder (or anywhere inside it). A run is one file, `robot/logs/run.jsonl` (see [The run log](#the-run-log)). To start over by hand, delete `robot/logs/`.

Set the API. For example, with DeepSeek:

```bash
export OPENAI_BASE_URL=https://api.deepseek.com
export OPENAI_API_KEY=$DEEPSEEK_API_TOKEN
export OPENAI_MODEL=deepseek-flash
```

Run the game with `game.py`, and watch it with `web.py` in another terminal:

```bash
uv run robot/game.py --ticks 2000      # plays the run, or starts a new world if there is none
uv run robot/web.py                    # opens http://127.0.0.1:8001; press Load the run to watch it
```

Options for `game.py`:

| Option | Meaning |
|---|---|
| `--ticks N` | steps to run live this session, after replaying the log (default 1000) |
| `--agents N` | number of agents in a new world, instead of `AGENTS` from the settings; ignored when continuing |
| `--rewind STEP` | cut the run back to the end of step STEP, then stop; the next run continues from there |

A run only ever goes on: if `logs/run.jsonl` exists, `game.py` replays it and continues, otherwise it starts a new world. To start over, delete `robot/logs/` first. Ctrl+C (or `pkill -f robot/game.py`) stops it at any moment, even in the middle of a step: everything is already in the log, and the next run picks up exactly there.

## The web page

```bash
uv run robot/web.py           # opens http://127.0.0.1:8001
```

The page only reads the run log: it shows the run live as `game.py` writes it, and can replay it from the start. It never runs, stops or changes the game. The pill at the top says **live** while `game.py` is writing, otherwise **not running**.

- **The map:** a pixel-art meadow, light and seamless. Each agent is a little character with its own hair, outfit and style (cap, bun, long hair...), faces the way it walks and leaves fading footprints. Food is apples (piles show their size), sleepers lie under a blanket with a floating "z", and a gravestone with a name marks where someone died. Speech appears in bubbles. The map wraps on screen too, so agents near a corner or across the seam still appear together in the middle. Click an agent to select it.
- **Camera buttons** (top right of the map): **Free** (scroll to zoom, drag to look around), **Everyone** (moves and zooms by itself to keep everyone alive in frame, centered on the middle of the group) and the selected agent's name (follows that agent; chosen automatically when you pick one). Scrolling or dragging switches to Free.
- **Selecting an agent** outlines its field of view (solid) and how far its voice carries (dashed), filters the feed to it, and switches the camera to follow it. Click it again to let go. `?sel=Ada` in the address preselects one.
- **Feed:** deaths, newcomers, and what passed between agents: lines another agent actually heard, with who heard them (Ada → Bo, Cy), and food taken from a sleeper or a body (in red). Talking to nobody and movement are left out; movement is on the map. With an agent selected, the feed shows what it said and what was said to it. Tick **Everything** to see all of it, including moves, diary use, reasoning and sleep.
- **Side panel:** the living first, with energy, food carried and when it rots, day, mind left today, diary pages, and whose diary a newcomer inherited; below them the dead, one line each, with who got their diary. The **Mind** tab shows the memory it woke up with and its whole diary, live or at any step of a replay.
- **Buttons:** **Replay** shows the whole game again from step 0, one step per second (or 2 s, 0.5 s, 0.25 s or 0.1 s a step), with a slider to jump anywhere and the feed rebuilt to match; **Back to live** returns to the running game. **Music** (off by default) plays a calm chiptune made up in your browser, with new tunes every few rounds. **Voice** (off by default) reads aloud what agents say to each other, as it happens, with a different voice for each agent. Only lines another agent heard are spoken. The world doesn't wait for the voice, so if it falls more than a few lines behind, older lines are skipped. Open the page with `?voice=1` to start with it on. **Reasoning** shows or hides their hidden thinking.

Options: `--port 8002`, and `--no-open` to stop it opening the browser.

## The run log

A run is one file, `robot/logs/run.jsonl`, holding only what the game can't work out by itself. One JSON object per line, in the order the game needed them, each with `t`, the step it belongs to:

| Line | What it is |
|---|---|
| `{"t": 0, "config": {...}}` | the settings: the first line, and again whenever they change (from then on) |
| `{"t": 12, "rand": "step", "v": {...}}` | chance: the turn order and any food that appears this step; also `start` (the first world) and `heir_delay` |
| `{"t": 12, "agent": "Ada", "reply": {...}, "usage": {...}}` | what the model said: its thinking, its words and its tool calls, with the token counts (the tokens decide how much of its mind the day has used) |

Everything else follows from these under the game's rules, so it isn't written down: where everyone is, energy, food, conversations, diaries, memories, deaths, and the web page's feed. The game is an event processor: to continue, `game.py` plays the log from step 0 (a few seconds, no API calls) and goes live where it ends. The web page does the same to show the world and to replay it.

- **Rewinding** is cutting the file: `uv run robot/game.py --rewind 407`.
- **Rules can change between sessions,** like laws of physics: the past is replayed under the rules in force now. Settings changes are recorded in the log, so they apply from the step they were made. If changed code makes the past ask for something the log doesn't have (say an agent now falls asleep a step earlier and the model is asked something new), the log is cut there and the run goes on live from that point.

## Cost

Every awake agent makes at least one API call per step, and its conversation grows through the day. DeepSeek caches the part of a conversation it has already seen, and cached input costs about 1/50 of fresh input, so each call mostly pays for what's new: the latest step and the thinking. Every 10 steps `game.py` prints a running total (calls, input tokens and how much was cached, output and thinking), worked out from the token counts in the log.
