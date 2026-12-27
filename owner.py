"""PIN authentication for the personal file sender."""

import hashlib
import ipaddress
import os
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlsplit

from flask import jsonify
from werkzeug.security import check_password_hash


COOKIE = "__Host-classdrop_admin"
SESSION_SECONDS = 8 * 3600
PEER_WINDOW = 15 * 60
GLOBAL_WINDOW = 24 * 3600
PEER_LIMIT = 5
GLOBAL_LIMIT = 25


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS admin_sessions (
            digest TEXT PRIMARY KEY, credential TEXT NOT NULL, expires_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS admin_failures (peer TEXT NOT NULL, moment INTEGER NOT NULL);
    """)


def cleanup(db, now):
    db.execute("DELETE FROM admin_sessions WHERE expires_at<=?", (now,))
    db.execute("DELETE FROM admin_failures WHERE moment<=?", (now - GLOBAL_WINDOW,))


def sender_host(request):
    configured = urlsplit(os.getenv("DROP_SEND_URL", "")).netloc
    return not configured or request.host == configured


def login_peer(request):
    peer = request.remote_addr or ""
    if (peer in {"::1", "127.0.0.1"} and os.getenv("DROP_TRUST_PROXY") == "1"
            and os.getenv("DROP_SEND_URL") and sender_host(request)):
        try:
            return str(ipaddress.ip_address(request.headers.get("X-Classdrop-Client-IP", "")))
        except ValueError:
            pass
    return peer


def credential_hash():
    directory = os.getenv("CREDENTIALS_DIRECTORY")
    if directory:
        try:
            value = (Path(directory) / "admin-pin.hash").read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return None
        if value.startswith("scrypt:"):
            return value
    return None


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def session_digest(request):
    token = request.cookies.get(COOKIE, "")
    return digest(token) if re.fullmatch(r"[A-Za-z0-9_-]{43}", token) else None


def authenticated(request, database):
    session = session_digest(request)
    if not session or not sender_host(request):
        return False
    credential = credential_hash()
    if not credential:
        return False
    with database() as db:
        row = db.execute(
            "SELECT 1 FROM admin_sessions WHERE digest=? AND credential=? AND expires_at>?",
            (session, digest(credential), int(time.time())),
        ).fetchone()
    return row is not None


def login(request, database):
    if not sender_host(request):
        return jsonify(error="보내기 화면에서 다시 시도해 주세요."), 403
    credential = credential_hash()
    if not credential:
        return jsonify(error="관리자 인증을 사용할 수 없습니다."), 503
    body = request.get_json(silent=True) if 0 < (request.content_length or 0) <= 256 else None
    pin = body.get("pin") if isinstance(body, dict) else None
    peer = login_peer(request)
    with database() as db:
        # Serialize the limit check and update across threads and workers.
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        db.execute("DELETE FROM admin_failures WHERE moment<=?", (now - GLOBAL_WINDOW,))
        total, first, local, local_first = db.execute("""
            SELECT COUNT(*), MIN(moment),
                   COUNT(CASE WHEN peer=?1 AND moment>?2 THEN 1 END),
                   MIN(CASE WHEN peer=?1 AND moment>?2 THEN moment END)
            FROM admin_failures
        """, (peer, now - PEER_WINDOW)).fetchone()
        if total >= GLOBAL_LIMIT or local >= PEER_LIMIT:
            global_retry = first + GLOBAL_WINDOW - now if total >= GLOBAL_LIMIT else 0
            local_retry = local_first + PEER_WINDOW - now if local >= PEER_LIMIT else 0
            retry = max(global_retry, local_retry)
            return jsonify(error="로그인 시도가 많습니다. 잠시 후 다시 시도해 주세요."), 429, {"Retry-After": str(retry)}
        valid = isinstance(pin, str) and re.fullmatch(r"[0-9]{4}", pin)
        try:
            valid = valid and check_password_hash(credential, pin)
        except ValueError:
            return jsonify(error="관리자 인증을 사용할 수 없습니다."), 503
        if not valid:
            db.execute("INSERT INTO admin_failures VALUES(?,?)", (peer, now))
            return jsonify(error="PIN을 확인해 주세요."), 401

        db.execute("DELETE FROM admin_sessions WHERE digest=?", (session_digest(request),))
        token = secrets.token_urlsafe(32)
        db.execute("INSERT INTO admin_sessions VALUES(?,?,?)", (digest(token), digest(credential), now + SESSION_SECONDS))
    response = jsonify(ok=True)
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, secure=True, httponly=True, samesite="Strict", path="/")
    return response


def logout(request, database):
    if not sender_host(request):
        return jsonify(error="보내기 화면에서 다시 시도해 주세요."), 403
    session = session_digest(request)
    if session:
        with database() as db:
            db.execute("DELETE FROM admin_sessions WHERE digest=?", (session,))
    response = jsonify(ok=True)
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="Strict", path="/")
    return response
