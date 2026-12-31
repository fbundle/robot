"""runlog.py: a run is one file, logs/run.jsonl, holding only what the game can't work out by itself.

One JSON object per line, in the order the game needed them. Every line has "t", the step it belongs to:

  {"t": 0, "config": {...}}                                  the settings: the first line, and again when they change
  {"t": 12, "rand": "step", "v": ...}                        a draw of chance (turn order, food appearing, ...)
  {"t": 12, "agent": "Ada", "reply": {...}, "usage": {...}}  what the model said (thinking included), and its token counts

Everything else (where everyone is, energy, food, diaries, memories, deaths, what was said) follows from these
under the game's rules, so it isn't written down. To continue a run, game.py plays it again from step 0, taking
each of these from the log instead of making it, and goes live where the log ends. Rules may change between
sessions, like laws of physics: the past is replayed under the rules in force now. If they now ask for something
the log doesn't have (say an agent now falls asleep a step earlier and the model is asked something new), the log
is cut there and the run goes on live from that point.

Rewinding to step N is cutting the file after step N: cut(path, N).
"""
import json
import os
import time


def append(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def read(path):
    """Every complete line (a half-written last line, from a crash, is ignored), and the bytes they take."""
    if not os.path.exists(path):
        return [], 0
    out, size = [], 0
    with open(path, "rb") as f:
        for line in f:
            if not line.endswith(b"\n"):
                break
            out.append(json.loads(line))
            size += len(line)
    return out, size


def cut(path, step):
    """Rewind: keep only what steps up to `step` needed. Returns how many lines were dropped."""
    with open(path) as f:
        lines = f.readlines()
    keep = 0
    for i, line in enumerate(lines):
        try:
            if json.loads(line).get("t", 0) > step:
                break
        except json.JSONDecodeError:
            break
        keep = i + 1
    with open(path, "w") as f:
        f.writelines(lines[:keep])
    return len(lines) - keep


def kind_of(e):
    for k in ("config", "rand", "reply"):
        if k in e:
            return k
    return "?"


def describe(e):
    return f"{kind_of(e)} {e.get('agent') or e.get('rand') or ''} at step {e.get('t')}".replace("  ", " ")


class Restart(Exception):
    """The log was rewound or started over under a viewer that is following it."""


class Inputs:
    """The game's way to the log. Whenever the game needs something it can't work out, it asks get(): while the
    log has it, it comes from the log; after that the game makes it and put()s it in the log.

    live=True (game.py): at the end of the log, go live. If the log holds something else than what is asked
    for, the rules changed: cut the log there and go live.
    live=False (a viewer): at the end of the log, wait for game.py to write more."""

    def __init__(self, path, live=True, on_config=None, on_live=None, on_caught_up=None):
        self.path, self.live = path, live
        self.on_config, self.on_live, self.on_caught_up = on_config, on_live, on_caught_up
        self.lines, self.size = read(path)
        self.i = 0
        self.is_live = False
        self.stop = False

    def _more(self):
        """Wait for game.py to add lines (a viewer only)."""
        if self.on_caught_up:               # everything written so far has been played
            self.on_caught_up()
        while not self.stop:
            try:
                size = os.path.getsize(self.path)
            except OSError:
                size = 0
            if size < self.size:
                raise Restart()
            if size > self.size:
                with open(self.path, "rb") as f:
                    f.seek(self.size)
                    chunk = f.read(size - self.size)
                end = chunk.rfind(b"\n") + 1
                if end:
                    for line in chunk[:end].splitlines():
                        self.lines.append(json.loads(line))
                    self.size += end
                    return
            time.sleep(0.3)
        raise Restart()

    def _go_live(self, why=None):
        if self.i < len(self.lines):               # the rules changed: what's left of the log doesn't fit any more
            dropped = len(self.lines) - self.i
            with open(self.path, "rb") as f:
                kept = b"".join(f.read(self.size).splitlines(keepends=True)[:self.i])
            with open(self.path, "wb") as f:
                f.write(kept)
            self.lines, self.size = self.lines[:self.i], len(kept)
            print(f"  The rules changed since this was recorded ({why}): dropped the last {dropped} lines of the log "
                  f"and going on live from here.")
        self.is_live = True
        if self.on_live:
            self.on_live()

    def get(self, t, kind, agent=None, rand=None):
        """The logged line for this need, or None when it has to be made now (and then put() in the log)."""
        if self.is_live:
            return None
        while True:
            while self.i >= len(self.lines):
                if self.live:
                    self._go_live()
                    return None
                self._more()
            e = self.lines[self.i]
            if "config" in e:
                self.i += 1
                if self.on_config:
                    self.on_config(e["config"])
                continue
            if kind_of(e) == kind and e["t"] == t and e.get("agent") == agent and e.get("rand") == rand:
                self.i += 1
                return e
            wanted = describe({"t": t, kind: 1, "agent": agent, "rand": rand})
            if not self.live:
                raise RuntimeError(f"The log doesn't fit the rules: wanted {wanted}, found {describe(e)}.")
            self._go_live(f"wanted {wanted}, found {describe(e)}")
            return None

    def put(self, e):
        append(self.path, e)
        self.lines.append(e)
        self.i = len(self.lines)
        self.size = os.path.getsize(self.path)
