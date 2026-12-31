"""Accounts: one admin, who is created on the sign-up page and adds all other users."""
import getpass
import json
import os
import re
import secrets
import threading
import time
from datetime import timedelta
from pathlib import Path

from flask import Blueprint, g, jsonify, redirect, request, send_from_directory, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

ROOT = Path(__file__).resolve().parent
STORE = Path(os.environ.get("TDS_ACCOUNTS", ROOT / "accounts")).resolve()
USERS = STORE / "users.json"
KEY = STORE / "secret.key"
OPEN = {"auth.signup_page", "auth.login_page", "auth.signup", "auth.login", "auth.nav", "fonts", "logo"}
FIRST = OPEN | {"auth.password_page", "auth.set_password", "auth.logout", "auth.me"}  # before choosing a password
DUMMY = generate_password_hash(secrets.token_hex(8))

bp = Blueprint("auth", __name__)
lock = threading.RLock()
fails = {}  # username -> [count, time of last failure]


def load():
    return json.loads(USERS.read_text("utf-8")) if USERS.exists() else {}


def save(users):
    STORE.mkdir(parents=True, exist_ok=True)
    tmp = USERS.with_suffix(".tmp")
    tmp.write_text(json.dumps(users, indent=1, ensure_ascii=False), "utf-8")
    os.replace(tmp, USERS)


def tidy(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def move_to_usernames():
    """The admin signs in as "admin" and everyone else with their name. Converts older accounts."""
    users, out = load(), {}
    for key, u in users.items():
        if u["role"] == "admin":
            out["admin"] = u
    for key, u in users.items():
        if u["role"] == "admin":
            continue
        base = tidy(u["name"])[:40] or "User"
        name, n = base, 2
        while name.lower() in out or name.lower() == "admin":
            name, n = f"{base} {n}", n + 1
        out[name.lower()] = dict(u, name=name)
    if out != users:
        save(out)
        print("Usernames for signing in: " + ", ".join(out), flush=True)


def admin_exists(users):
    return any(u["role"] == "admin" for u in users.values())


def error(text, code=400):
    return jsonify(error=text), code


def body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def clean_person(b):
    name = tidy(b.get("name"))
    if not name:
        raise ValueError("Enter a name.")
    if len(name) > 40:
        raise ValueError("Use 40 letters or fewer for the name.")
    return name, name.lower()


def check_new(password):
    if len(password) < 10:
        raise ValueError("Use at least 10 characters for the password.")
    if len(password) > 200:
        raise ValueError("That password is too long.")
    return generate_password_hash(password)


def sign_in(username, user):
    session.clear()
    session.permanent = True
    session["username"], session["stamp"] = username, user["stamp"]


def init(app):
    STORE.mkdir(parents=True, exist_ok=True)
    if not KEY.exists():
        KEY.write_text(secrets.token_hex(32), "utf-8")
    move_to_usernames()
    app.secret_key = KEY.read_text("utf-8").strip()
    app.config.update(SESSION_COOKIE_NAME="tds_session", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=os.environ.get("TDS_HTTPS") == "1",
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=12))
    app.register_blueprint(bp)
    app.before_request(guard)
    app.after_request(headers)


def guard():
    """Every page and file needs a signed-in user, apart from the ones in OPEN."""
    users = load()
    username = session.get("username")
    user = users.get(username)
    if user and secrets.compare_digest(user["stamp"], str(session.get("stamp", ""))):
        g.user = dict(user, username=username)
    else:
        g.user = None
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("Origin")
        if origin and origin.split("://")[-1] != request.host:
            return error("This request came from another site.", 403)
    end = request.endpoint
    api = request.path.startswith("/api/")
    if not g.user:
        if end in OPEN:
            return None
        if api:
            return error("You are signed out. Open the tool in a new tab, sign in, then try again here.", 401)
        return redirect(url_for("auth.login_page" if admin_exists(users) else "auth.signup_page"))
    if g.user["temporary"] and end not in FIRST:
        return error("Choose your own password first.", 403) if api else redirect(url_for("auth.password_page"))
    return None


def headers(resp):
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    if resp.mimetype == "text/html":
        resp.headers["Cache-Control"] = "no-store"
    return resp


def page(name):
    return send_from_directory(ROOT / "static", name)


@bp.get("/signup")
def signup_page():
    return redirect("/login") if admin_exists(load()) else page("account.html")


@bp.get("/login")
def login_page():
    if g.user:
        return redirect("/")
    return page("account.html") if admin_exists(load()) else redirect("/signup")


@bp.get("/password")
def password_page():
    return page("account.html")


@bp.get("/users")
def users_page():
    return page("users.html") if g.user["role"] == "admin" else redirect("/")


@bp.get("/nav.js")
def nav():
    return page("nav.js")


@bp.post("/api/auth/signup")
def signup():
    """Creates the only admin. Closed for good once an admin exists."""
    b = body()
    with lock:
        users = load()
        if admin_exists(users):
            return error("The admin account already exists. Ask the admin to add you.", 403)
        try:
            hashed = check_new(str(b.get("password", "")))
        except ValueError as e:
            return error(str(e))
        username = "admin"
        users[username] = dict(name="Admin", role="admin", password=hashed, temporary=False,
                            stamp=secrets.token_hex(16), added=int(time.time()))
        save(users)
    sign_in(username, users[username])
    return jsonify(ok=True)


@bp.post("/api/auth/login")
def login():
    b = body()
    username, password = tidy(b.get("username")).lower()[:200], str(b.get("password", ""))[:200]
    with lock:
        count, last = fails.get(username, (0, 0))
        if count >= 5 and time.time() - last < 300:
            return error("Too many tries. Wait 5 minutes and try again.", 429)
    user = load().get(username)
    good = check_password_hash(user["password"] if user else DUMMY, password)
    if not user or not good:
        with lock:
            if len(fails) > 5000:
                fails.clear()
            count = fails.get(username, (0, 0))[0]
            fails[username] = (1 if count >= 5 else count + 1, time.time())
        return error("The username or password is wrong.", 401)
    with lock:
        fails.pop(username, None)
    sign_in(username, user)
    return jsonify(temporary=user["temporary"])


@bp.post("/api/auth/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@bp.get("/api/auth/me")
def me():
    return jsonify(name=g.user["name"], username=g.user["username"], role=g.user["role"], temporary=g.user["temporary"])


@bp.post("/api/auth/password")
def set_password():
    b = body()
    with lock:
        users = load()
        user = users.get(g.user["username"])
        if not user or not check_password_hash(user["password"], str(b.get("current", ""))[:200]):
            return error("Your current password is wrong.")
        if b.get("password") == b.get("current"):
            return error("Choose a password that is different from the current one.")
        try:
            user["password"] = check_new(str(b.get("password", "")))
        except ValueError as e:
            return error(str(e))
        user["temporary"], user["stamp"] = False, secrets.token_hex(16)
        save(users)
    sign_in(g.user["username"], user)
    return jsonify(ok=True)


# ---------- admin only ----------

def admin_only():
    return None if g.user["role"] == "admin" else error("Only the admin can do this.", 403)


def temp_password():
    letters = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(letters) for _ in range(4)) for _ in range(3))


@bp.get("/api/users")
def list_users():
    return admin_only() or jsonify([dict(username=e, name=u["name"], role=u["role"], temporary=u["temporary"], added=u["added"])
                                    for e, u in sorted(load().items(), key=lambda x: (x[1]["role"] != "admin", x[1]["name"].lower()))])


@bp.post("/api/users")
def add_user():
    if no := admin_only():
        return no
    try:
        name, username = clean_person(body())
    except ValueError as e:
        return error(str(e))
    password = temp_password()
    with lock:
        users = load()
        if username in users or username == "admin":
            return error("That name is already used. Add a surname or initial.")
        users[username] = dict(name=name, role="user", password=generate_password_hash(password), temporary=True,
                            stamp=secrets.token_hex(16), added=int(time.time()))
        save(users)
    return jsonify(name=name, username=username, password=password)


@bp.post("/api/users/reset")
def reset_user():
    if no := admin_only():
        return no
    username, password = str(body().get("username", "")), temp_password()
    with lock:
        users = load()
        if users.get(username, {}).get("role") != "user":
            return error("That user was not found.", 404)
        users[username].update(password=generate_password_hash(password), temporary=True, stamp=secrets.token_hex(16))
        save(users)
        fails.pop(username, None)
    return jsonify(name=users[username]["name"], username=username, password=password)


@bp.post("/api/users/remove")
def remove_user():
    if no := admin_only():
        return no
    username = str(body().get("username", ""))
    with lock:
        users = load()
        if users.get(username, {}).get("role") != "user":
            return error("That user was not found.", 404)
        del users[username]
        save(users)
    return jsonify(ok=True)


def reset_admin():
    """Run from reset-admin.bat on the computer that hosts the tool."""
    move_to_usernames()
    users = load()
    username = next((e for e, u in users.items() if u["role"] == "admin"), None)
    if not username:
        print("There is no admin yet. Start the tool and use the sign-up page.")
        return
    print(f"Setting a new password for the admin, {username}. Nothing shows while you type.")
    password = getpass.getpass("New password: ")
    if password != getpass.getpass("Type it again: "):
        print("The two passwords do not match. Nothing was changed.")
        return
    try:
        users[username].update(password=check_new(password), temporary=False, stamp=secrets.token_hex(16))
    except ValueError as e:
        print(e)
        return
    save(users)
    print("Done. Sign in with the new password.")
