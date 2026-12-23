"""Local web server for the demo. Standard library only.

  python -m featurestore.server

It builds a small invented world, runs the real store through one day of it, and answers the page's questions.
"""
from __future__ import annotations

import argparse
import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

from .definitions import DAY, HOUR, MINUTE
from .online import Refused
from .replay import replay
from .world import COURIER, DELIVERIES, START, VIEWS, make_world

HERE = Path(__file__).resolve().parent
STATIC, RESULTS = HERE / "static", HERE.parent / "results"
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}
SEED, DAYS = 7, 10
TODAY = START + (DAYS - 1) * DAY
MIDNIGHT = TODAY + DAY
RUN_EVERY = 30 * MINUTE
SHOWN = ("known", "served", "event_time", "same_day")
ACTIONS = ("late_event", "publish", "backdate", "tamper")


class BadRequest(ValueError):
    pass


class Demo:
    """One courier's day. The four actions must be taken in order, so a recording can replay them."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.world = make_world(SEED, DAYS, couriers=12, kitchens=5, per_day=170, late_share=0.2, mean_delay=3 * HOUR)
        self.start_over()

    def start_over(self) -> dict:
        self.store = replay(self.world, TODAY, MIDNIGHT, RUN_EVERY)
        self.done = 0
        self.courier = self.hardest_courier()
        return self.state()

    def hardest_courier(self) -> str:
        """The courier with the most deliveries today that were heard about over an hour later."""
        w = self.world
        hidden = (w.happened_at >= TODAY) & (w.arrived_at < MIDNIGHT) & (w.arrived_at - w.happened_at > HOUR)
        names, counts = np.unique(w.courier[hidden], return_counts=True)
        return str(names[counts.argmax()])

    def state(self) -> dict:
        now = self.store.online.now()
        [online] = self.store.online.read(COURIER, [self.courier], now + 1)
        [known] = self.store.lookup(COURIER, [self.courier], [now], "known")
        return {"courier": self.courier, "now": now, "done": self.done, "actions": list(ACTIONS),
                "online": {"values": online.values, "cutoff": online.cutoff, "status": online.status},
                "known": known.values, "features": COURIER.names,
                "couriers": sorted(set(self.world.courier.tolist())), "run_every": RUN_EVERY}

    def day(self, courier: str) -> dict:
        """Every event of one courier, and all four answers for each order of the day."""
        if courier not in self.world.courier:
            raise BadRequest("Unknown courier.")
        w = self.world
        orders = np.flatnonzero((w.courier == courier) & (w.placed_at >= TODAY) & (w.placed_at < MIDNIGHT))
        times = w.placed_at[orders].tolist()
        answers = {kind: self.store.lookup(COURIER, [courier] * len(times), times, kind) for kind in SHOWN}
        events = self.store.offline.run(
            "SELECT event_id, happened_at, arrived_at, seconds_late FROM deliveries "
            "WHERE courier = $courier AND happened_at >= $since ORDER BY seq",
            {"courier": courier, "since": TODAY - DAY})
        return {
            "courier": courier, "today": TODAY, "features": COURIER.names, "window": DAY,
            "events": [{"id": e, "happened": h, "arrived": a, "late": s} for e, h, a, s in events],
            "orders": [{"id": f"order-{i}", "placed": t, "late": int(w.seconds_late[i]),
                        "answers": {kind: {"values": answers[kind][n].values, "status": answers[kind][n].status,
                                           "cutoff": answers[kind][n].cutoff} for kind in SHOWN}}
                       for n, (i, t) in enumerate(zip(orders.tolist(), times, strict=True))]}

    def act(self, name: str) -> dict:
        if self.done >= len(ACTIONS) or name != ACTIONS[self.done]:
            raise BadRequest("The steps must be taken in order. Start over to repeat one.")
        message = getattr(self, name)()
        self.done += 1
        return {"message": message, **self.state()}

    def late_event(self) -> str:
        """A delivery from 16:40 that was very late. The phone was off until five past midnight."""
        self.ingest("order-phone-was-off", TODAY + 16 * HOUR + 40 * MINUTE, MIDNIGHT + 5 * MINUTE)
        self.store.online.advance(MIDNIGHT + 6 * MINUTE)
        return "The delivery was stored with both times: happened 16:40, arrived 00:05."

    def ingest(self, event_id: str, happened_at: int, arrived_at: int) -> None:
        self.store.ingest(DELIVERIES, {
            "event_id": [event_id], "happened_at": [happened_at], "courier": [self.courier], "kitchen": ["kitchen-01"],
            "seconds_late": [1500], "was_late": [1]}, arrived_at)

    def publish(self) -> str:
        cutoff = MIDNIGHT + 10 * MINUTE
        runs = [self.store.prepare(view, cutoff) for view in VIEWS]
        for run in runs:
            self.store.online.publish(run, cutoff + 20)
        return (f"The run was computed at 00:10 and published 20 seconds later. It rewrote {len(runs[0].entities)} of "
                f"{len(set(self.world.courier))} couriers: only those whose values can have changed.")

    def backdate(self) -> str:
        try:
            self.ingest("order-backdated", TODAY + 15 * HOUR, TODAY + 15 * HOUR + 5 * MINUTE)
        except Refused:
            return ("Refused. The clock is at 00:10 and an event cannot claim it arrived at 15:05 yesterday. "
                    "That would change training rows already built.")
        raise AssertionError("The store accepted a backdated event.")

    def tamper(self) -> str:
        """Change one stored value behind the store's back, serve it, then let the check look for it."""
        now = MIDNIGHT + 15 * MINUTE
        before = self.store.check_served(COURIER)
        [row] = self.store.online.db.execute(
            'SELECT "values" FROM online WHERE entity = ? ORDER BY cutoff DESC LIMIT 1', (self.courier,)).fetchone()
        wrong = json.loads(row)
        wrong[1] = 0.0
        self.store.online.db.execute('UPDATE online SET "values" = ? WHERE entity = ?',
                                     (json.dumps(wrong), self.courier))
        self.store.serve("after the edit", VIEWS, {"courier": self.courier, "kitchen": "kitchen-01"}, now)
        after = self.store.check_served(COURIER)
        assert not before.different
        return (f"Before the edit, {before.compared} of {before.compared} served answers matched. After it, "
                f"{len(after.different)} of {after.compared} did not: the check found the changed value.")


def results() -> dict:
    leak = json.loads((RESULTS / "leak.json").read_text())
    consistency = json.loads((RESULTS / "consistency.json").read_text())
    return {"leak": {k: leak[k] for k in ("worlds", "orders_per_world", "joins", "run_every_minutes", "days")},
            "consistency": [{k: row[k] for k in ("late_share", "run_every_minutes", "compared", "rate")}
                            for row in consistency["settings"]]}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int]) -> None:
        self.demo = Demo()
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server: Server

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        routes = {"/api/state": self.server.demo.state, "/api/results": results,
                  "/api/day": lambda: self.server.demo.day(query.get("courier", [""])[0])}
        if url.path in routes:
            self.answer(routes[url.path])
            return
        file = STATIC / (url.path.lstrip("/") or "index.html")
        if file.parent != STATIC or file.suffix not in TYPES or not file.is_file():
            self.reply_json(404, {"error": "Not found."})
            return
        self.reply(200, TYPES[file.suffix], file.read_bytes())

    def do_POST(self) -> None:
        if self.headers.get("X-Demo") != "1":  # another site cannot send this header, so it cannot press the buttons
            self.reply_json(403, {"error": "This request did not come from the demo page."})
        elif self.path == "/api/start-over":
            self.answer(self.server.demo.start_over)
        elif self.path.startswith("/api/act/"):
            self.answer(lambda: self.server.demo.act(self.path.removeprefix("/api/act/")))
        else:
            self.reply_json(404, {"error": "Not found."})

    def answer(self, work) -> None:
        try:
            with self.server.demo.lock:
                body = work()
        except (BadRequest, Refused) as problem:
            self.reply_json(400, {"error": str(problem)})
        except Exception as problem:
            self.reply_json(500, {"error": "Something broke in the demo server. The terminal has the details."})
            raise problem
        else:
            self.reply_json(200, body)

    def reply_json(self, status: int, body: dict) -> None:
        self.reply(status, "application/json", json.dumps(body).encode())

    def reply(self, status: int, kind: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


def start(port: int = 0) -> Server:
    """Port 0 picks a free one. The socket is already listening when this returns."""
    return Server(("127.0.0.1", port))


def main() -> None:
    parser = argparse.ArgumentParser(description="Open the feature store demo in your browser.")
    parser.add_argument("--port", type=int, default=0, help="default: any free port")
    parser.add_argument("--no-open", action="store_true", help="do not open a browser")
    args = parser.parse_args()
    server = start(args.port)
    link = f"http://127.0.0.1:{server.server_port}/"
    print(f"The feature store demo is running at {link}  (Ctrl+C to stop)", flush=True)
    if not args.no_open:
        webbrowser.open(link)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
