import contextlib
import errno
import fcntl
import ipaddress
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unicodedata
from urllib.parse import urlsplit

from flask import Flask, Request, abort, g, jsonify, redirect, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException
import owner as admin


DATA = Path(os.environ.get("DROP_DATA", "/var/lib/file-drop"))
BUNDLES = DATA / "bundles"
DATABASE = DATA / "index.sqlite3"
STATIC = Path(__file__).resolve().parent / "static"
MIB = 1024 * 1024
MAX_BYTES = 2 * 1024 * MIB
MAX_FILES = 15
QUOTA = 20 * 1024 * MIB
DEFAULT_DAYS = 3
MAX_DAYS = 30
EXTENSIONS = set("pptx ppt pdf doc docx hwp hwpx xls xlsx png jpg jpeg mp4 txt zip key ppsx mov mp3 csv webp".split())
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{32}")
UPLOAD_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{16,64}")
MISSING = "파일을 찾을 수 없거나 보관 시간이 끝났습니다."


class UploadRequest(Request):
    def _get_file_stream(self, total_content_length, content_type, filename=None, content_length=None):
        # Parse the multipart data straight into the private staging directory.
        stream = tempfile.NamedTemporaryFile(dir=g.stage, prefix="file-", delete=False)
        return g.upload_streams.enter_context(stream)


app = Flask(__name__, static_folder=None)
app.request_class = UploadRequest
app.config.update(MAX_CONTENT_LENGTH=MAX_BYTES + MIB, MAX_FORM_PARTS=MAX_FILES + 1)


@contextlib.contextmanager
def database():
    with contextlib.closing(sqlite3.connect(DATABASE, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db


def initialize():
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    BUNDLES.mkdir(mode=0o700, exist_ok=True)
    with storage_lock(), database() as db:
        # An absent or truncated index looks like a new SQLite database.
        # Never bootstrap over published bundles: cleanup would erase them.
        if any(TOKEN_PATTERN.fullmatch(path.name) for path in BUNDLES.iterdir()):
            db.execute("SELECT token,blob FROM files JOIN shares USING(token) LIMIT 0")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS shares (
                token TEXT PRIMARY KEY, code TEXT NOT NULL UNIQUE, expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS files (
                token TEXT NOT NULL REFERENCES shares ON DELETE CASCADE,
                position INTEGER NOT NULL, blob TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL,
                PRIMARY KEY (token,position)
            );
            CREATE TABLE IF NOT EXISTS misses (peer TEXT NOT NULL, moment INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS uploads (
                id TEXT PRIMARY KEY, token TEXT NOT NULL REFERENCES shares ON DELETE CASCADE
            );
        """)
        admin.initialize(db)


@contextlib.contextmanager
def storage_lock():
    with (DATA / ".storage.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def prune_bundle(directory, retained):
    if not directory.exists():
        return
    if not retained:
        shutil.rmtree(directory)
        return
    for path in directory.glob("file-*"):
        if path.name not in retained:
            path.unlink()


def cleanup_locked():
    # Readers enforce expiry independently. Every published directory must have
    # a committed row. An interrupted parse, rename, or commit is recoverable.
    with database() as db:
        now = int(time.time())
        db.execute("DELETE FROM shares WHERE expires_at<=?", (now,))
        db.execute("DELETE FROM misses WHERE moment<=?", (now - 300,))
        admin.cleanup(db, now)
        live = {}
        for row in db.execute("SELECT token,blob FROM files"):
            live.setdefault(row["token"], set()).add(row["blob"])
    for directory in BUNDLES.iterdir():
        if directory.name.startswith(".incoming-") or TOKEN_PATTERN.fullmatch(directory.name):
            prune_bundle(directory, live.get(directory.name))


def cleanup():
    with storage_lock():
        cleanup_locked()


def error(message, status):
    return jsonify(error=message), status


@app.errorhandler(HTTPException)
def http_error(exc):
    messages = {
        400: "요청 내용을 확인해 주세요.", 403: "요청할 권한이 없습니다.",
        404: MISSING, 405: "이 방식으로 요청할 수 없습니다.",
        413: "한 번에 최대 2 GiB, 15개까지 올릴 수 있습니다.",
        415: "요청 형식을 확인해 주세요.",
    }
    response = exc.get_response(request.environ)
    body = jsonify(error=messages.get(exc.code, "요청을 처리하지 못했습니다."))
    response.set_data(body.get_data())
    response.content_type = body.content_type
    return response


@app.after_request
def headers(response):
    response.headers.update({
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow, noarchive",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; "
            "base-uri 'none'; object-src 'none'"
        )
    })
    return response


@app.before_request
def check_origin():
    if request.method in {"POST", "DELETE"}:
        origin = request.headers.get("Origin")
        if origin is not None:
            try:
                parts = urlsplit(origin)
                scheme = urlsplit(os.getenv("DROP_SEND_URL", "")).scheme or request.scheme
                valid = parts.netloc == request.host and parts.scheme == scheme
            except ValueError:
                valid = False
            if not valid:
                return error("파일 전달 화면에서 다시 시도해 주세요.", 403)


@app.get("/f")
@app.get("/f/")
@app.get("/f/s/<token>")
def index(token=None):
    return send_from_directory(STATIC, "index.html")


def is_owner(request):
    return admin.authenticated(request, database)


@app.get("/f/send", strict_slashes=False)
def send_page():
    if not admin.sender_host(request) or request.path.endswith("/"):
        return redirect(os.getenv("DROP_SEND_URL") or "/f/send")
    return send_from_directory(STATIC, "index.html" if is_owner(request) else "login.html")


@app.post("/f/api/login")
def login():
    return admin.login(request, database)


@app.post("/f/api/logout")
def logout():
    return admin.logout(request, database)


@app.get("/f/static/<name>")
def asset(name):
    if name not in {"app.js", "login.js", "style.css"}:
        abort(404)
    return send_from_directory(STATIC, name)


@app.get("/f/api/owner")
def owner():
    result = {
        "authorized": is_owner(request),
        "receive_base": os.getenv("DROP_RECEIVE_BASE", ""),
        "receive_entry": os.getenv("DROP_RECEIVE_ENTRY", "/f"),
        "send_url": os.getenv("DROP_SEND_URL", ""),
        "login_url": os.getenv("DROP_SEND_URL") or "/f/send",
    }
    recent = request.args.get("recent")
    if result["authorized"] and recent in {"1", "all"}:
        with database() as db:
            rows = db.execute("""
                WITH recent AS (
                    SELECT rowid AS sequence,token,code,expires_at FROM shares
                    WHERE expires_at>? ORDER BY rowid DESC LIMIT ?
                )
                SELECT token,code,expires_at,position,name FROM recent JOIN files USING(token)
                ORDER BY sequence DESC,position
            """, (int(time.time()), 10 if recent == "1" else -1))
            bundles = {}
            for row in rows:
                token = row["token"]
                if token not in bundles:
                    bundles[token] = {"token": token, "code": row["code"], "url": f"/f/s/{token}",
                                      "expires_at": row["expires_at"], "names": [], "files": []}
                bundles[token]["names"].append(row["name"])
                bundles[token]["files"].append({"position": row["position"], "name": row["name"]})
            result["recent"] = list(bundles.values())
    return jsonify(result)


@app.delete("/f/api/owner/shares/<token>")
@app.delete("/f/api/owner/shares/<token>/files/<int:position>")
def delete_stored(token, position=None):
    if not is_owner(request):
        abort(403)
    if not TOKEN_PATTERN.fullmatch(token):
        abort(404)
    if position is not None and position >= MAX_FILES:
        # Deleting a file that cannot exist is idempotent.
        return jsonify(ok=True)
    with storage_lock():
        with database() as db:
            if position is None:
                db.execute("DELETE FROM shares WHERE token=?", (token,))
            else:
                db.execute("DELETE FROM files WHERE token=? AND position=?", (token, position))
            retained = {row["blob"] for row in db.execute("SELECT blob FROM files WHERE token=?", (token,))}
            if position is not None and not retained:
                db.execute("DELETE FROM shares WHERE token=?", (token,))
        # Commit access revocation first. Cleanup retries physical removal after an interruption.
        prune_bundle(BUNDLES / token, retained)
    return jsonify(ok=True)


def filename_for(storage):
    name = (storage.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    # macOS often sends Hangul as separate jamo. The name is display metadata;
    # the file on the server already has an independent generated name.
    name = unicodedata.normalize("NFC", name)
    if not name or name.startswith("."):
        raise ValueError("점으로 시작하지 않는 파일 이름을 사용해 주세요.")
    if len(name) > 255:
        raise ValueError("파일 이름이 너무 깁니다. 확장자를 포함해 255자 이내로 줄여 주세요.")
    if any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} and char not in "\u200c\u200d"
           for char in name):
        raise ValueError("파일 이름에 사용할 수 없는 제어 문자가 포함되어 있습니다.")
    if Path(name).suffix.lower()[1:] not in EXTENSIONS:
        raise ValueError("지원하지 않는 확장자가 있습니다. 파일 종류를 확인해 주세요.")
    return name


@app.post("/f/api/upload")
def upload():
    if not is_owner(request):
        return error("관리자 PIN을 입력해 주세요.", 403)
    if request.mimetype != "multipart/form-data":
        return error("보낼 파일을 선택해 주세요.", 400)
    length = request.content_length
    if length is None:
        return error("파일 크기를 확인할 수 없습니다. 브라우저에서 다시 보내 주세요.", 411)
    if length > app.config["MAX_CONTENT_LENGTH"]:
        abort(413)

    try:
        return store_upload(length)
    except OSError as exc:
        if exc.errno not in {errno.ENOSPC, errno.EDQUOT}:
            raise
    except sqlite3.OperationalError as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        if code is None:
            full = exc.args == ("database or disk is full",)
        else:
            full = code == getattr(sqlite3, "SQLITE_FULL", 13)
        if not full:
            raise
    return error("서버의 저장 공간이 부족합니다.", 507)


def store_upload(length):
    upload_id = request.headers.get("X-Upload-Id")
    if upload_id is not None and not UPLOAD_ID_PATTERN.fullmatch(upload_id):
        return error("업로드를 처음부터 다시 시도해 주세요.", 400)
    with storage_lock():
        cleanup_locked()
        with database() as db:
            if upload_id is not None:
                # A resend after a lost response returns the receipt that was already published.
                sent = db.execute("""
                    SELECT token,code,expires_at FROM uploads JOIN shares USING(token)
                    WHERE id=?
                """, (upload_id,)).fetchone()
                if sent and sent["expires_at"] <= int(time.time()):
                    # Expiry crossed during cleanup. Release the old ID before reusing it.
                    cleanup_locked()
                elif sent:
                    # Read the resent body so the browser receives the receipt instead of a reset.
                    while request.stream.read(MIB):
                        pass
                    return jsonify(code=sent["code"], url=f"/f/s/{sent['token']}", expires_at=sent["expires_at"]), 200
            used = db.execute("SELECT COALESCE(SUM(size),0) FROM files").fetchone()[0]
            active = db.execute("SELECT COUNT(*) FROM shares").fetchone()[0]
        quota_error = "보관 공간이 부족합니다. 보관 중인 파일을 삭제해 주세요."
        if active >= 1000 or used + length > QUOTA + MIB:
            return error(quota_error, 507)
        stage = Path(tempfile.mkdtemp(prefix=".incoming-", dir=BUNDLES))
        g.stage = stage
        published = None
        try:
            # The multipart parser does not return partially parsed files on error.
            # Close every spool before removing its staging directory.
            with contextlib.ExitStack() as g.upload_streams:
                parts = request.files.getlist("files")
            if not 1 <= len(parts) <= MAX_FILES or set(request.files) != {"files"}:
                return error("보낼 파일을 1~15개 선택해 주세요.", 400)
            if set(request.form) - {"retention_days"}:
                abort(400)
            days = DEFAULT_DAYS
            if "retention_days" in request.form:
                values = request.form.getlist("retention_days")
                if len(values) != 1 or not re.fullmatch(r"[0-9]{1,2}", values[0]) or not 1 <= int(values[0]) <= MAX_DAYS:
                    return error("보관 기간은 1~30일 중 선택해 주세요.", 400)
                days = int(values[0])
            details = []
            for position, part in enumerate(parts):
                name = filename_for(part)
                spool = Path(part.stream.name)
                details.append((position, spool.name, name, spool.stat().st_size))
            size = sum(item[3] for item in details)
            if size > MAX_BYTES:
                abort(413)
            if used + size > QUOTA:
                return error(quota_error, 507)
            token = secrets.token_urlsafe(24)
            expiry = int(time.time()) + days * 86400
            with database() as db:
                while True:
                    code = f"{secrets.randbelow(10_000):04d}"
                    if db.execute("SELECT 1 FROM shares WHERE code=?", (code,)).fetchone() is None:
                        break
                db.execute("INSERT INTO shares VALUES(?,?,?)", (token, code, expiry))
                db.executemany("INSERT INTO files VALUES(?,?,?,?,?)",
                               [(token, *detail) for detail in details])
                if upload_id is not None:
                    db.execute("INSERT INTO uploads VALUES(?,?)", (upload_id, token))
                published = stage.rename(BUNDLES / token)
            return jsonify(code=code, url=f"/f/s/{token}", expires_at=expiry), 201
        except sqlite3.Error:
            if published is not None:
                # After a commit error, confirm rollback before unlinking data.
                # If the database is unavailable, the housekeeper retries later.
                try:
                    with database() as db:
                        registered = db.execute("SELECT 1 FROM shares WHERE token=?", (token,)).fetchone()
                    if registered is None:
                        shutil.rmtree(published)
                except (OSError, sqlite3.Error):
                    app.logger.error("Could not reconcile an interrupted upload. Will retry.")
            raise
        except ValueError as exc:
            return error(str(exc), 400)
        finally:
            if stage.exists():
                shutil.rmtree(stage)


def peer_address():
    peer = request.remote_addr or ""
    if peer in {"127.0.0.1", "::1"} and os.getenv("DROP_TRUST_PROXY") == "1":
        forwarded = request.headers.get("X-Forwarded-For", "").rsplit(",", 1)[-1].strip()
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            pass
    return peer


@app.post("/f/api/lookup")
def lookup():
    if request.content_length is None or request.content_length > 1024:
        return error("수령 코드 4자리를 입력해 주세요.", 400)
    body = request.get_json(silent=True)
    code = body.get("code") if isinstance(body, dict) else None
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{4}(?:[0-9]{4})?", code):
        return error("수령 코드 4자리를 입력해 주세요.", 400)
    peer = peer_address()
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        db.execute("DELETE FROM misses WHERE moment<=?", (now - 300,))
        counts = db.execute("SELECT COUNT(*),COUNT(CASE WHEN peer=? THEN 1 END) FROM misses",
                            (peer,)).fetchone()
        if counts[0] >= 100 or counts[1] >= 10:
            return error("시도 횟수가 많습니다. 5분 후 다시 입력해 주세요.", 429)
        row = db.execute("SELECT token FROM shares WHERE code=? AND expires_at>?", (code, now)).fetchone()
        if not row:
            db.execute("INSERT INTO misses VALUES(?,?)", (peer, now))
            return error("코드를 확인해 주세요.", 404)
    return jsonify(url=f"/f/s/{row['token']}")


@app.get("/f/api/share/<token>")
def listing(token):
    with database() as db:
        db.execute("BEGIN")
        share = db.execute("SELECT expires_at FROM shares WHERE token=? AND expires_at>?",
                           (token, int(time.time()))).fetchone()
        if not share:
            abort(404)
        rows = db.execute("SELECT position,name,size FROM files WHERE token=? ORDER BY position",
                          (token,)).fetchall()
    return jsonify(expires_at=share["expires_at"], files=[
        {"name": row["name"], "size": row["size"], "url": f"/f/download/{token}/{row['position']}"}
        for row in rows
    ])


@app.get("/f/download/<token>/<int:position>")
def download(token, position):
    if position >= MAX_FILES:
        abort(404)
    with database() as db:
        row = db.execute("""
            SELECT files.name,files.blob,files.size FROM files JOIN shares USING(token)
            WHERE token=? AND position=? AND expires_at>?
        """, (token, position, int(time.time()))).fetchone()
    if not row:
        abort(404)
    try:
        path = BUNDLES / token / row["blob"]
        if path.stat().st_size != row["size"]:
            abort(404)
        return send_file(path, download_name=row["name"], as_attachment=True,
                         mimetype="application/octet-stream", conditional=True, etag=False)
    except FileNotFoundError:
        abort(404)


def housekeeper():
    while True:
        time.sleep(60)
        try:
            cleanup()
        except (OSError, sqlite3.Error):
            app.logger.error("Could not clean expired transfers. Will retry.")


initialize()
cleanup()
if __name__ == "__main__":
    if sys.argv[1:] != ["--cleanup"]:
        sys.exit("Run with a WSGI server, or pass --cleanup.")
else:
    threading.Thread(target=housekeeper, name="file-cleanup", daemon=True).start()
