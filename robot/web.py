#!/usr/bin/env python3
"""
web.py: the robot world in your browser.

  python3 robot/web.py

Opens http://127.0.0.1:8001 and waits. Start a new game, stop it, and continue the saved one, all from the
page. It also shows a run started elsewhere (python3 robot/mind.py ...) in the same folder. Standard library only.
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

import mind

HERE = os.path.dirname(os.path.abspath(__file__))
EVENTS = os.path.join(mind.LOG_DIR, "events.jsonl")
CONSOLE = os.path.join(mind.LOG_DIR, "console.log")

CHILD = None          # mind.py, when we started it
CHILD_ENDED = 0.0     # when it exited
MIND_ARGS = []


def start(args):
    global CHILD, CHILD_ENDED
    CHILD_ENDED = 0.0
    os.makedirs(mind.LOG_DIR, exist_ok=True)
    out = open(CONSOLE, "a")
    CHILD = subprocess.Popen([sys.executable, os.path.join(HERE, "mind.py")] + args, stdout=out,
                             stderr=subprocess.STDOUT, start_new_session=True,
                             env={**os.environ, "PYTHONUNBUFFERED": "1"})


def stop():
    if CHILD is None or CHILD.poll() is not None:
        return
    os.kill(CHILD.pid, signal.SIGINT)          # mind.py saves state on interrupt
    try:
        CHILD.wait(timeout=15)
    except subprocess.TimeoutExpired:
        CHILD.kill()


def last_line(path):
    try:
        with open(path) as f:
            lines = [ln.strip() for ln in f if ln.strip()]
        return lines[-1] if lines else ""
    except OSError:
        return ""


def world_state():
    """state.json without the agents' conversations (the page doesn't need them, and they're big)."""
    try:
        with open(mind.STATE_FILE) as f:
            w = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    for a in w["agents"]:
        a.pop("messages", None)
        a.pop("inbox", None)
        c = a["carry"]
        a["rots_in"] = sorted(mind.FOOD_SPOIL - (w["tick"] - t) for t in c)
        a["carry"] = len(c)
    return w


def read_frames():
    """Every step recorded so far, shaped like world_state(), for the replay."""
    frames = []
    try:
        with open(os.path.join(mind.LOG_DIR, "frames.jsonl")) as f:
            for line in f:
                try:
                    w = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for a in w["agents"]:
                    c = a["carry"]
                    a["rots_in"] = sorted(mind.FOOD_SPOIL - (w["tick"] - t) for t in c)
                    a["carry"] = len(c)
                    a["notes"] = {k: "" for k in a["notes"]}
                frames.append(w)
    except OSError:
        pass
    return frames


def all_events():
    events = []
    try:
        with open(EVENTS) as f:
            for line in f:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    except OSError:
        pass
    return events


def read_events(offset):
    """Whole lines of events.jsonl from a byte offset."""
    try:
        size = os.path.getsize(EVENTS)
    except OSError:
        return [], 0, offset != 0
    reset = offset > size                       # the run was started over
    if reset:
        offset = 0
    with open(EVENTS, "rb") as f:
        f.seek(offset)
        chunk = f.read(2_000_000)
    end = chunk.rfind(b"\n") + 1
    events = []
    for line in chunk[:end].splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return events, offset + end, reset


def arg(name, default):
    """A value from the mind.py arguments this page was started with."""
    return MIND_ARGS[MIND_ARGS.index(name) + 1] if name in MIND_ARGS[:-1] else default


def running_elsewhere():
    """A mind.py we didn't start is writing to this folder."""
    global CHILD_ENDED
    if CHILD is not None:
        if CHILD.poll() is None:
            return False
        CHILD_ENDED = CHILD_ENDED or time.time()       # when our own run ended: its last save is ours
    try:
        mtime = os.path.getmtime(mind.STATE_FILE)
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
        return "Another mind.py seems to be running here. Stop it first."
    saved = saved_world()
    if not saved:
        return "There is no saved run to continue. Start a new game."
    if not saved["alive"] and not mind.HEIR_DELAY:
        return "Everyone in the saved run is dead. Start a new game."
    MIND_ARGS = ["--resume", "--agents", str(saved["agents"]), "--ticks", str(ticks)]
    start(MIND_ARGS)
    return {"ok": True}


def new_run(agents, ticks, keep=False):
    """Stop the current run, delete it (or move it to runs/<time>/ with keep), and start a fresh world."""
    global MIND_ARGS
    if running_elsewhere():
        return "Another mind.py seems to be running here. Stop it first."
    stop()
    saved = None
    if not keep:
        if os.path.exists(mind.STATE_FILE):
            os.remove(mind.STATE_FILE)
        shutil.rmtree(mind.LOG_DIR, ignore_errors=True)
    elif os.path.exists(mind.STATE_FILE) or os.path.exists(mind.LOG_DIR):
        saved = os.path.join(HERE, "runs", time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(saved, exist_ok=True)
        for path in (mind.STATE_FILE, mind.LOG_DIR):
            if os.path.exists(path):
                shutil.move(path, os.path.join(saved, os.path.basename(path)))
    MIND_ARGS = ["--agents", str(agents), "--ticks", str(ticks)]
    start(MIND_ARGS)
    return {"ok": True, "saved": os.path.relpath(saved, os.path.dirname(HERE)) if saved else None}


def run_status():
    saved = saved_world()
    base = {"saved": saved, "elsewhere": running_elsewhere(),
            "agents": int(arg("--agents", saved["agents"] if saved else 3)), "ticks": int(arg("--ticks", 500))}
    if CHILD is None:
        return {**base, "launched": False}
    code = CHILD.poll()
    return {**base, "launched": True, "running": code is None,
            "exit": code, "last": last_line(CONSOLE)}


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
            offset = int(urllib.parse.parse_qs(url.query).get("offset", ["0"])[0])
            events, offset, reset = read_events(offset)
            return self.send(200, {
                "world": world_state(), "events": events, "offset": offset, "reset": reset, "run": run_status(),
                "config": dict(W=mind.W, H=mind.H, VIEW=mind.VIEW, HEAR=mind.HEAR, MAX_ENERGY=mind.MAX_ENERGY, CARRY_MAX=mind.CARRY_MAX,
                               CONTEXT_BUDGET=mind.CONTEXT_BUDGET, NOTE_KEYS=mind.NOTE_KEYS, FOOD_SPOIL=mind.FOOD_SPOIL)})
        if url.path == "/api/replay":
            return self.send(200, {"frames": read_frames(), "events": all_events()})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if self.path in ("/api/new", "/api/continue"):
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                agents = max(1, min(int(body.get("agents", 3)), len(mind.NAMES), mind.MAX_ALIVE))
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
    signal.signal(signal.SIGTERM, signal.default_int_handler)     # killed: still stop mind.py cleanly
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
            print("mind.py: " + last_line(CONSOLE))


if __name__ == "__main__":
    main()
