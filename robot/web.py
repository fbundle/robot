#!/usr/bin/env python3
"""
web.py: the robot world in your browser.

  python3 robot/web.py

Opens http://127.0.0.1:8001 and waits. Start a new game, stop it, and continue the saved one, all from the
page. It also shows a run started elsewhere (uv run robot/game.py ...) in the same folder. Standard library only.
"""
import argparse
import http.server
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser

import game
import runlog

HERE = os.path.dirname(os.path.abspath(__file__))
RUN = game.RUN_FILE

CHILD = None          # game.py, when we started it
CHILD_ENDED = 0.0     # when it exited
CHILD_LAST = ""       # the last line it printed
MIND_ARGS = []


def start(args):
    global CHILD, CHILD_ENDED, CHILD_LAST
    CHILD_ENDED, CHILD_LAST = 0.0, ""
    CHILD = subprocess.Popen([sys.executable, os.path.join(HERE, "game.py")] + args, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, start_new_session=True, text=True,
                             env={**os.environ, "PYTHONUNBUFFERED": "1"})

    def follow(proc):
        global CHILD_LAST
        for line in proc.stdout:
            if line.strip():
                CHILD_LAST = line.strip()
    threading.Thread(target=follow, args=(CHILD,), daemon=True).start()


def stop():
    if CHILD is None or CHILD.poll() is not None:
        return
    os.kill(CHILD.pid, signal.SIGINT)          # game.py saves state on interrupt
    try:
        CHILD.wait(timeout=15)
    except subprocess.TimeoutExpired:
        CHILD.kill()


class Shadow:
    """The world as the run log says it is: the game itself plays the log (never asking the model), and keeps
    following it as game.py adds to it. Rewound or started over: it plays it again from the start."""

    def __init__(self):
        self.lock = threading.Lock()
        self.gen = 0
        self.reset()
        threading.Thread(target=self.run, daemon=True).start()

    def reset(self):
        with self.lock:
            self.gen += 1
            self.world, self.frames, self.events, self.error = None, [], [], None

    def watch(self, world):
        w = shape(json.loads(json.dumps(world)))
        with self.lock:
            self.world = w

    def feed(self, e):
        with self.lock:
            self.events.append(e)

    def frame(self, world):
        w = shape(json.loads(json.dumps(world)))
        for a in w["agents"]:
            a["diary"] = {k: "" for k in a["diary"]}
            a.pop("memory", None)
        with self.lock:
            self.world, self.frames = w, self.frames + [w]

    def run(self):
        game.WATCH, game.FEED = self.watch, self.feed
        while True:
            try:
                game.INPUTS = runlog.Inputs(RUN, live=False, on_config=game.apply_settings)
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
        return SHADOW.world


def read_frames():
    with SHADOW.lock:
        return list(SHADOW.frames)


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
        return SHADOW.events[n:], f"{SHADOW.gen}.{len(SHADOW.events)}", reset


def arg(name, default):
    """A value from the game.py arguments this page was started with."""
    return MIND_ARGS[MIND_ARGS.index(name) + 1] if name in MIND_ARGS[:-1] else default


def running_elsewhere():
    """A game.py we didn't start is writing to this folder."""
    global CHILD_ENDED
    if CHILD is not None:
        if CHILD.poll() is None:
            return False
        CHILD_ENDED = CHILD_ENDED or time.time()       # when our own run ended: its last save is ours
    try:
        mtime = os.path.getmtime(RUN)
    except OSError:
        return False
    return time.time() - mtime < 10 and mtime > CHILD_ENDED + 1


def saved_world():
    """What the saved run looks like, for the Continue button: None if there is nothing to continue."""
    w = world_state()
    if not w:
        return None
    return {"tick": w["tick"], "alive": sum(a["alive"] for a in w["agents"]), "agents": len(w["agents"])}


def continue_run(ticks):
    """Continue the saved run for some more steps, with the current code."""
    global MIND_ARGS
    if CHILD is not None and CHILD.poll() is None:
        return "It's already running."
    if running_elsewhere():
        return "Another game.py seems to be running here. Stop it first."
    saved = saved_world()
    if not saved:
        return "There is no saved run to continue. Start a new game."
    if not saved["alive"] and not game.HEIR_DELAY:
        return "Everyone in the saved run is dead. Start a new game."
    MIND_ARGS = ["--ticks", str(ticks)]
    start(MIND_ARGS)
    return {"ok": True}


def new_run(agents, ticks, keep=False):
    """Stop the current run, delete it (or move it to runs/<time>/ with keep), and start a fresh world."""
    global MIND_ARGS
    if running_elsewhere():
        return "Another game.py seems to be running here. Stop it first."
    stop()
    saved = None
    if not keep:
        shutil.rmtree(game.LOG_DIR, ignore_errors=True)       # the run log lives in there
    elif os.path.exists(game.LOG_DIR):
        saved = os.path.join(HERE, "runs", time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(saved, exist_ok=True)
        shutil.move(game.LOG_DIR, os.path.join(saved, "logs"))
    MIND_ARGS = ["--agents", str(agents), "--ticks", str(ticks)]
    start(MIND_ARGS)
    return {"ok": True, "saved": os.path.relpath(saved, os.path.dirname(HERE)) if saved else None}


def run_status():
    saved = saved_world()
    base = {"saved": saved, "elsewhere": running_elsewhere(),
            "agents": int(arg("--agents", saved["agents"] if saved else game.AGENTS)), "ticks": int(arg("--ticks", 500))}
    if CHILD is None:
        return {**base, "launched": False}
    code = CHILD.poll()
    return {**base, "launched": True, "running": code is None,
            "exit": code, "last": CHILD_LAST}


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
                "config": dict(W=game.W, H=game.H, VIEW=game.VIEW, HEAR=game.HEAR, MAX_ENERGY=game.MAX_ENERGY, CARRY_MAX=game.CARRY_MAX,
                               CONTEXT_BUDGET=game.CONTEXT_BUDGET, DIARY_PAGES=game.DIARY_PAGES, FOOD_SPOIL=game.FOOD_SPOIL)})
        if url.path == "/api/replay":
            return self.send(200, {"frames": read_frames(), "events": all_events()})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if self.path in ("/api/new", "/api/continue"):
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                agents = max(1, min(int(body.get("agents", 3)), len(game.NAMES), game.MAX_ALIVE))
                ticks = max(1, min(int(body.get("ticks", 500)), 1_000_000))
            except (ValueError, json.JSONDecodeError):
                return self.send(400, {"error": "bad request"})
            result = (new_run(agents, ticks, keep=bool(body.get("keep"))) if self.path == "/api/new"
                      else continue_run(ticks))
            return self.send(200 if isinstance(result, dict) else 409, result if isinstance(result, dict) else {"error": result})
        if CHILD is None or CHILD.poll() is not None:
            return self.send(409, {"error": "no run started by this page"})
        if self.path == "/api/stop":
            threading.Thread(target=stop, daemon=True).start()
        self.send(200, run_status())


def main():
    global MIND_ARGS
    args = sys.argv[1:]
    own = argparse.ArgumentParser(add_help=False)
    own.add_argument("--port", type=int, default=8001)
    own.add_argument("--no-open", action="store_true")
    if "-h" in args or "--help" in args:
        print(__doc__)
        return
    opts, _ = own.parse_known_args(args)
    signal.signal(signal.SIGTERM, signal.default_int_handler)     # killed: still stop game.py cleanly
    global SHADOW
    SHADOW = Shadow()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", opts.port), Handler)
    url = f"http://127.0.0.1:{opts.port}"
    print(f"Robot world at {url}  Start or continue a game from the page. Ctrl+C to stop.")
    if not opts.no_open:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        stop()
        if CHILD:
            print("game.py: " + CHILD_LAST)


if __name__ == "__main__":
    main()
