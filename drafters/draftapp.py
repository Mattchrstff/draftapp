"""Pokemon Snake Draft - backend.  Run: pip install flask && python app.py"""
import csv, json, os, random, re, secrets, string, threading
from flask import Flask, jsonify, request, send_from_directory

BASE = os.path.dirname(os.path.abspath(__file__))
POINTS_CSV = os.path.join(BASE, "pokemon_points.csv")   # name,points  (1-20)
ROOMS_FILE = os.path.join(BASE, "rooms.json")           # rooms persist, so keys are reusable
BUDGET, ROUNDS = 100, 10

app = Flask(__name__, static_folder=BASE)
lock = threading.Lock()
rooms = json.load(open(ROOMS_FILE)) if os.path.exists(ROOMS_FILE) else {}


def save():
    json.dump(rooms, open(ROOMS_FILE, "w"), indent=1)


def load_pool():
    """Each form (e.g. 'Charizard' vs 'Charizard-Mega-X') is its own row = its own mon."""
    pool = {}
    with open(POINTS_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                name, pts = row["name"].strip(), int(row["points"])
            except (KeyError, ValueError, AttributeError):
                continue
            if name and 1 <= pts <= 20:
                pool[name] = pts
    return pool


def err(msg, code=400):
    return jsonify(error=msg), code


def clean(s):
    return re.sub(r"\s+", " ", (s or "").strip())[:20]


def get_room(key):
    return rooms.get(key.upper())


def player(room, name):
    return next((p for p in room["players"] if p["name"] == name), None)


def by_token(room, token):
    return next((p for p in room["players"] if token and p["token"] == token), None)


def snake_sequence(room):
    seq = []
    for r in range(ROUNDS):
        seq += room["order"] if r % 2 == 0 else room["order"][::-1]
    return seq


def spent(p):
    return sum(x["points"] for x in p["picks"])


def max_cost(room, p):
    """Must keep at least the cheapest mon's price for every pick still to make."""
    left_after = ROUNDS - len(p["picks"]) - 1
    floor = min(room["pool"].values())
    return BUDGET - spent(p) - left_after * floor


def public(room, me=None):
    seq = snake_sequence(room) if room["order"] else []
    n = len(room["picks"])
    drafting = room["status"] == "drafting"
    taken = {x["mon"] for x in room["picks"]}
    return {
        "key": room["key"], "status": room["status"], "host": room["host"],
        "budget": BUDGET, "rounds": ROUNDS, "order": room["order"],
        "pick_number": n, "total": len(seq),
        "current": seq[n] if drafting and n < len(seq) else None,
        "players": [{"name": p["name"], "spent": spent(p), "remaining": BUDGET - spent(p),
                     "max_cost": max_cost(room, p) if room["pool"] else BUDGET,
                     "picks": p["picks"]} for p in room["players"]],
        "available": sorted(({"name": k, "points": v} for k, v in room["pool"].items()
                             if k not in taken), key=lambda m: (-m["points"], m["name"])),
        "picks": room["picks"],
    }


def export_text(room):
    lines = [f"**Pokémon Draft League – Room {room['key']}**", ""]
    for name in room["order"] or [p["name"] for p in room["players"]]:
        p = player(room, name)
        lines.append(f"**{p['name']}** — {spent(p)}/{BUDGET} pts")
        lines += [f"{i}. {x['mon']} ({x['points']})" for i, x in enumerate(p["picks"], 1)]
        lines.append("")
    return "\n".join(lines).strip()


def new_player(name):
    return {"name": name, "token": secrets.token_hex(8), "picks": []}


@app.get("/")
def index():
    return send_from_directory(BASE, "index.html")


@app.post("/api/room")
def create_room():
    d = request.get_json(force=True)
    user = clean(d.get("username"))
    key = re.sub(r"[^A-Z0-9]", "", (d.get("key") or "").upper())[:12] or \
        "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(5))
    if not user:
        return err("Enter a username.")
    with lock:
        if key in rooms:
            return err("That room key already exists. Join it, or pick another key.")
        p = new_player(user)
        rooms[key] = {"key": key, "host": user, "status": "lobby", "players": [p],
                      "order": [], "picks": [], "pool": {}}
        save()
        return jsonify(key=key, token=p["token"], username=user)


@app.post("/api/room/<key>/join")
def join(key):
    d = request.get_json(force=True)
    user, token = clean(d.get("username")), d.get("token")
    with lock:
        room = get_room(key)
        if not room:
            return err("Room not found.", 404)
        existing = player(room, user)
        if existing:   # rejoin only with the token this browser got earlier
            if existing["token"] == token:
                return jsonify(key=room["key"], token=token, username=user)
            return err("That username is taken in this room.")
        if room["status"] != "lobby":
            return err("The draft already started.")
        if not user:
            return err("Enter a username.")
        p = new_player(user)
        room["players"].append(p)
        save()
        return jsonify(key=room["key"], token=p["token"], username=user)


@app.get("/api/room/<key>")
def state(key):
    room = get_room(key)
    return jsonify(public(room)) if room else err("Room not found.", 404)


@app.post("/api/room/<key>/start")
def start(key):
    d = request.get_json(force=True)
    with lock:
        room = get_room(key)
        if not room:
            return err("Room not found.", 404)
        me = by_token(room, d.get("token"))
        if not me or me["name"] != room["host"]:
            return err("Only the host can start.", 403)
        if room["status"] != "lobby" or len(room["players"]) < 2:
            return err("Need at least 2 players in the lobby.")
        try:
            pool = load_pool()
        except FileNotFoundError:
            return err("pokemon_points.csv not found.", 500)
        if len(pool) < len(room["players"]) * ROUNDS:
            return err(f"Point list too small: need at least {len(room['players']) * ROUNDS} mons.")
        room["pool"] = pool                      # locked in for this draft
        room["order"] = [p["name"] for p in room["players"]]
        random.shuffle(room["order"])
        room["status"], room["picks"] = "drafting", []
        for p in room["players"]:
            p["picks"] = []
        save()
        return jsonify(ok=True)


@app.post("/api/room/<key>/pick")
def pick(key):
    d = request.get_json(force=True)
    with lock:
        room = get_room(key)
        if not room:
            return err("Room not found.", 404)
        if room["status"] != "drafting":
            return err("Draft is not active.")
        me = by_token(room, d.get("token"))
        seq = snake_sequence(room)
        if not me or seq[len(room["picks"])] != me["name"]:
            return err("It's not your turn.", 403)
        mon = d.get("mon")
        if mon not in room["pool"]:
            return err("Unknown mon.")
        if any(x["mon"] == mon for x in room["picks"]):
            return err("Already taken.")
        cost = room["pool"][mon]
        if cost > max_cost(room, me):
            return err(f"Too expensive: you must save enough points to finish all {ROUNDS} picks.")
        entry = {"player": me["name"], "mon": mon, "points": cost, "n": len(room["picks"]) + 1}
        room["picks"].append(entry)
        me["picks"].append({"mon": mon, "points": cost})
        if len(room["picks"]) == len(seq):
            room["status"] = "done"
        save()
        return jsonify(ok=True)


@app.post("/api/room/<key>/reset")
def reset(key):
    """Host sends everyone back to the lobby (same players, same key) for another draft."""
    d = request.get_json(force=True)
    with lock:
        room = get_room(key)
        me = by_token(room, d.get("token")) if room else None
        if not me or me["name"] != room["host"]:
            return err("Only the host can reset.", 403)
        room.update(status="lobby", order=[], picks=[], pool={})
        for p in room["players"]:
            p["picks"] = []
        save()
        return jsonify(ok=True)


@app.get("/api/room/<key>/export")
def export(key):
    room = get_room(key)
    if not room:
        return err("Room not found.", 404)
    if room["status"] != "done":
        return err("Draft isn't finished yet.")
    return jsonify(text=export_text(room))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
