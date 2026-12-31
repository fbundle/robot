#!/usr/bin/env python3
"""
web.py: watch the robot world in your browser.

  uv run robot/web.py

Opens http://127.0.0.1:8001 and waits: press Load on the page to read the run. It only reads the run log (robot/logs/run.jsonl): it shows the run as game.py writes it,
and replays it from the start. It never runs or changes the game; start and stop that with game.py.
"""
import argparse
import http.server
import json
import os
import signal
import threading
import time
import urllib.parse
import webbrowser

import game
import runlog

HERE = os.path.dirname(os.path.abspath(__file__))
RUN = game.RUN_FILE

class Shadow:
    """The world as the run log says it is: the game itself plays the log (never asking the model), and keeps
    following it as game.py adds to it. Rewound or started over: it plays it again from the start."""

    def __init__(self):
        self.lock = threading.Lock()
        self.gen = 0
        self.started = False                # nothing is read until the page asks (the Load button)
        self.reset()

    def start(self):
        with self.lock:
            if self.started:
                return
            self.started = True
        threading.Thread(target=self.run, daemon=True).start()

    def reset(self):
        with self.lock:
            self.gen += 1
            self.world, self.frames, self.minds, self.events, self.error = None, [], [], [], None
            self.ready = False              # still catching up with the log: the page waits instead of showing old steps

    def watch(self, world):
        w = shape(json.loads(json.dumps(world)))
        with self.lock:
            self.world = w

    def feed(self, e):
        with self.lock:
            self.events.append(e)

    def caught_up(self):
        with self.lock:
            self.ready = True

    def frame(self, world):
        # each step's minds, kept apart from the frames: shallow copies, so unchanged pages and memories are shared
        mind = {a["name"]: {"memory": a["memory"], "diary": dict(a["diary"]), "day": a["day"]} for a in world["agents"]}
        w = shape(json.loads(json.dumps(world)))
        for a in w["agents"]:
            a["diary"] = {k: "" for k in a["diary"]}
            a.pop("memory", None)
        with self.lock:
            self.world, self.frames = w, self.frames + [w]
            self.minds.append(mind)

    def run(self):
        game.WATCH, game.FEED = self.watch, self.feed
        while True:
            try:
                game.INPUTS = runlog.Inputs(RUN, live=False, on_config=game.apply_settings, on_caught_up=self.caught_up)
                world = game.new_world(game.AGENTS)
                self.frame(world)
                while True:
                    game.step(world)
                    self.frame(world)
            except runlog.Restart:
                self.reset()
            except Exception as e:                 # the log doesn't fit the game: wait for it to change
                with self.lock:
                    self.error = str(e)
                size = os.path.getsize(RUN) if os.path.exists(RUN) else 0
                while (os.path.getsize(RUN) if os.path.exists(RUN) else 0) == size:
                    time.sleep(1)
                self.reset()


SHADOW = None


def shape(w):
    """What the page needs of a world: no conversations, food as a count with rot timers, dropped food on the map."""
    for k, ticks in w.pop("dropped", {}).items():
        w["food"][k] = w["food"].get(k, 0) + len(ticks)
    for a in w["agents"]:
        a.pop("messages", None)
        a.pop("inbox", None)
        c = a["carry"]
        a["rots_in"] = sorted(game.FOOD_SPOIL - (w["tick"] - t) for t in c)
        a["carry"] = len(c)
    return w


def world_state():
    with SHADOW.lock:
        return SHADOW.world if SHADOW.ready else None


def loading():
    """While catching up with the log: the step reached so far, else None."""
    with SHADOW.lock:
        if SHADOW.ready or not SHADOW.started:
            return None
        return SHADOW.world["tick"] if SHADOW.world else 0


def read_mind(i, name):
    """One agent's memory and diary as they were at frame i of the replay."""
    with SHADOW.lock:
        return SHADOW.minds[i].get(name) if 0 <= i < len(SHADOW.minds) else None


def read_frames():
    with SHADOW.lock:
        return list(SHADOW.frames) if SHADOW.ready else []


def all_events():
    with SHADOW.lock:
        return list(SHADOW.events)


def read_events(offset):
    """Feed events after `offset` ("generation.count"); reset when the log was rewound or started over."""
    try:
        gen, n = (int(x) for x in str(offset).split("."))
    except ValueError:
        gen, n = 0, 0
    with SHADOW.lock:
        reset = gen != SHADOW.gen and offset not in ("0", 0)
        if gen != SHADOW.gen:
            n = 0
        if not SHADOW.ready:
            return [], "0", False
        return SHADOW.events[n:], f"{SHADOW.gen}.{len(SHADOW.events)}", reset


def run_status():
    """Is game.py writing to the log right now? (It's run separately; this page only watches.)"""
    w = world_state()
    try:
        fresh = time.time() - os.path.getmtime(RUN) < 15
    except OSError:
        fresh = False
    return {"live": fresh, "tick": w["tick"] if w else None, "exists": os.path.exists(RUN), "loading": loading(),
            "loaded": SHADOW.started}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "web.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if url.path == "/api/state":
            offset = urllib.parse.parse_qs(url.query).get("offset", ["0"])[0]
            events, offset, reset = read_events(offset)
            return self.send(200, {
                "world": world_state(), "events": events, "offset": offset, "reset": reset, "run": run_status(),
                "config": dict(W=game.W, H=game.H, WRAP=game.WRAP, MAP=game.MAP, MOUNTAIN_VIEW=game.MOUNTAIN_VIEW, VIEW=game.VIEW, HEAR=game.HEAR, MAX_ENERGY=game.MAX_ENERGY, CARRY_MAX=game.CARRY_MAX,
                               CONTEXT_BUDGET=game.CONTEXT_BUDGET, DIARY_PAGES=game.DIARY_PAGES, FOOD_SPOIL=game.FOOD_SPOIL)})
        if url.path == "/api/mind":
            q = urllib.parse.parse_qs(url.query)
            try:
                return self.send(200, {"mind": read_mind(int(q.get("i", ["-1"])[0]), q.get("agent", [""])[0])})
            except ValueError:
                return self.send(400, {"error": "bad request"})
        if url.path == "/api/replay":
            return self.send(200, {"frames": read_frames(), "events": all_events()})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/api/load":               # start reading the run log (it then keeps following it)
            SHADOW.start()
            return self.send(200, {"ok": True})
        self.send(404, {"error": "not found"})


def main():
    import sys
    args = sys.argv[1:]
    own = argparse.ArgumentParser(add_help=False)
    own.add_argument("--port", type=int, default=8001)
    own.add_argument("--no-open", action="store_true")
    if "-h" in args or "--help" in args:
        print(__doc__)
        return
    opts, _ = own.parse_known_args(args)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    global SHADOW
    SHADOW = Shadow()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", opts.port), Handler)
    url = f"http://127.0.0.1:{opts.port}"
    print(f"Watching {RUN} at {url}  (run the game with game.py). Ctrl+C to stop.")
    if not opts.no_open:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
