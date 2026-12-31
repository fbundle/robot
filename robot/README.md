# robot: agents that forget

A consciousness experiment. Why do humans sleep? Because the context runs out, so the conversation has to be compressed.

AI agents live in a small 2D world. Each agent's "day" lasts until its context window fills up. Then it falls asleep and writes its own compressed memory. It wakes up with only that memory and decides what to do next.

Agents get the rules of the world, never a goal. The rules aren't in their system prompt: it only says who they are and that their notebook has a page called `rules`. That page can't be changed or torn out, and doesn't count toward the notebook's limits. Knowing the rules means reading them, and reading costs mind.

## The rules

- **World:** a 64×64 grid shared by several agents. Several agents can stand on the same cell. Walking across takes about 2.5 days. All agents start together in the middle of the map, within earshot of each other. Each agent sees 3 cells in every direction (a 7×7 square), but its voice carries only 2 cells (5×5), so you can see someone you can't talk to. Anyone in range who is asleep finds the words when they wake, so talking to a sleeper works like leaving a note. What an agent sees is described as a short list (people, food with coordinates, any nearby edge of the world) rather than drawn as a grid. The view is kept small so API costs stay low.
- **Energy:** a step spent moving costs 1 energy (1.5 diagonally); a step spent not moving, including sleeping, costs 0.5. At 0 the agent dies permanently. One food restores 40 energy, about one day (max 60; agents start with 40). Food appears on the ground over time, in piles of 2–4, and stays fresh there. Agents can carry up to 5 food and give food to each other. At the end of each step, anyone awake on a cell with food picks it up automatically, as much as fits. If several agents are on the cell, the food is dealt out like cards (one each in a random order, round after round), so 6 food for 3 agents is 2 each, and 5 food is 2, 2, 1 with the extra going at random. Food rots 50 steps after it's picked up, so one agent can't use that much before it rots: carrying extra is only useful for sharing.
- **Taking:** someone who is asleep can't do anything. Agents can give food to a sleeping agent, or `take` food from one, on their cell or next to it, and every agent knows others can do the same to them. The sleeper isn't told; anyone awake who sees it is.
- **Actions:** one per step: `move` (8 directions), `eat`, `give`, `take`, `say`, `wait` or `sleep`.
- **Sleep:** each agent has a mind of 10k tokens a day, shown to it every step as a percentage left, next to its energy. Thinking (hidden reasoning included), reading the notebook, and everything it sees and hears use it up. At 0% it falls asleep wherever it is; at 0 energy it dies. It also gets "tired" warnings at 30% and 15% left, and can choose to sleep earlier. A night lasts 10 steps (5 energy), and energy keeps draining while it sleeps.
- **Two kinds of memory:**
  - **Memory:** lossy. When it falls asleep, the agent writes what it wants to remember, at most 300 words. That's all it keeps from the day.
  - **Notebook:** lossless. A private key-value notebook of 30 pages, 500 characters each, that survives sleep exactly as written. Longer text continues on new pages (team, team_2, team_3...). Using it doesn't cost a step.
- **JavaScript:** agents can `run_js` as a calculator or to work things out. It runs in a sandbox with no files, network or environment (Deno with no permissions, or Node's permission mode), for at most 5 seconds, and they see only what it prints. It costs no step and no energy, but the code and its output use up mind like anything else the agent reads.
- **Time:** right now agents see the exact step number in every observation.

All of these numbers are constants at the top of `mind.py`.

## Requirements

- Python 3, with nothing to install (standard library only)
- Optional: `deno` (or `node`) for the agents' JavaScript tool. Without it, `run_js` just tells them there's no JavaScript.
- An OpenAI-compatible chat API whose model supports tool calling (DeepSeek, OpenAI, Ollama, llama.cpp, vLLM, …)

## Running

The scripts can be run from any folder. `state.json` and `logs/` always go next to them, in `robot/`.

Set the API. For example, with DeepSeek:

```bash
export OPENAI_BASE_URL=https://api.deepseek.com
export OPENAI_API_KEY=$DEEPSEEK_API_TOKEN
export MODEL=deepseek-flash
```

Open the web page and control everything from there:

```bash
python3 robot/web.py          # opens http://127.0.0.1:8001
```

It starts out waiting. Press **New game** to start a fresh world, or **Continue** to pick up the saved run for more steps, with the current code. See [The web page](#the-web-page).


### Without the viewer

`web.py` is the normal way to run things. `mind.py` is the engine it launches. To run without a screen, for example overnight:

```bash
python3 robot/mind.py --agents 3 --ticks 5000
```

To look in on a run like that, open `python3 robot/web.py` (it shows "running elsewhere").

Options for `mind.py`:

| Option | Meaning |
|---|---|
| `--agents N` | number of agents, up to 8 (default 3) |
| `--ticks N` | steps to run this session (default 1000) |
| `--resume` | continue from `state.json` |
| `--seed N` | random seed for the starting world |

## The web page

```bash
python3 robot/web.py          # opens http://127.0.0.1:8001
```

The page starts out waiting; nothing runs until you press a button.

- **The map:** the whole world on a canvas. Agents move smoothly and leave fading trails. Speech appears in bubbles, sleeping agents are dim with a "z", and food piles show their size. Scroll to zoom, and click an agent to select it.
- **Selecting an agent** outlines its field of view (solid) and how far its voice carries (dashed), filters the feed to it, and (with **Follow**) keeps it centered when zoomed in. `?sel=Ada` in the address preselects one.
- **Feed:** only what passed between agents: lines another agent actually heard, with who heard them (Ada → Bo, Cy), and food changing hands (gifts in green, food taken from a sleeper in red). Talking to nobody and movement are left out; movement is on the map. With an agent selected, the feed shows what it said and what was said to it. Tick **Everything** to see all of it, including moves, notebook use, code they ran, reasoning and sleep.
- **Side panel:** energy, food carried and when it rots, day, how much mind it has left today, and notebook pages. The **Mind** tab shows the memory it woke up with and its whole notebook.
- **Buttons:** **Continue** picks up the saved run for as many more steps as you choose, with the current code (shown when there is a saved run with someone alive). **Stop** (which saves the run) appears while it runs; press **Continue** to carry on. **New game** stops the current run, deletes it, and starts a fresh world with the number of agents and steps you choose. Tick **Keep a copy** in the dialog to move the old run to `robot/runs/<date-time>/` instead. **Voice** (off by default) reads aloud what agents say to each other, as it happens, with a different voice for each agent. Only lines another agent heard are spoken. The world doesn't wait for the voice, so if it falls more than a few lines behind, older lines are skipped. Open the page with `?voice=1` to start with it on. **Reasoning** shows or hides their hidden thinking.

Options: `--port 8002`, and `--no-open` to stop it opening the browser.

## Output

| File | Contents |
|---|---|
| `state.json` | the whole world and every agent, used for resuming |
| `logs/<name>.log` | everything an agent saw, thought and did |
| `logs/<name>.memories.md` | each night's memory, one after another: watch the identity drift here |
| `logs/events.jsonl` | the structured event feed the web page reads |
| `logs/console.log` | `mind.py` output when launched by the web page |

## Cost

Every awake agent makes at least one API call per step, and the context grows through the day. 3 agents × 500 steps is roughly 1,500+ calls, which takes about 40 minutes with `deepseek-flash`. For long runs, a local model is the cheap option.
