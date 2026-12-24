import hashlib
import hmac
import secrets
import time

from fastapi import HTTPException, Request

SESSION_SECONDS = 12 * 3600
sessions: dict[str, tuple[str, float]] = {}
failures: dict[str, list[float]] = {}


def hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)


def create_user(con, name: str, password: str) -> None:
    name = name.strip()
    if not name or len(password) < 8:
        raise HTTPException(400, "Enter a name and a password of at least 8 characters")
    if con.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
        raise HTTPException(409, "That user name already exists")
    salt = secrets.token_bytes(16)
    con.execute("INSERT INTO users(name,salt,password_hash) VALUES(?,?,?)",
                (name, salt, hash_password(password, salt)))


def check_login(con, name: str, password: str, address: str) -> str:
    recent = [t for t in failures.get(address, []) if time.time() - t < 60]
    if len(recent) >= 5:
        raise HTTPException(429, "Too many attempts. Wait one minute.")
    row = con.execute("SELECT * FROM users WHERE name=?", (name.strip(),)).fetchone()
    if not row or not hmac.compare_digest(row["password_hash"], hash_password(password, row["salt"])):
        failures[address] = recent + [time.time()]
        raise HTTPException(401, "Wrong name or password")
    failures.pop(address, None)
    token = secrets.token_urlsafe(32)
    sessions[token] = (row["name"], time.time() + SESSION_SECONDS)
    return token


def current_user(request: Request) -> str:
    session = sessions.get(request.cookies.get("ibb_session", ""))
    if not session or session[1] < time.time():
        raise HTTPException(401, "Please sign in")
    return session[0]
