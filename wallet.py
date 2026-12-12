"""A local JSON wallet API. Run with python3 wallet.py."""
import json
import re
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

MAX_PAISE = 2**63 - 1
ACCOUNT = r"[0-9a-f]{32}"


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


def balance(db, account):
    row = db.execute("SELECT balance FROM accounts WHERE id = ?", (account,)).fetchone()
    if row is None:
        raise Problem(404, "account not found")
    return row[0]


def apply(db, path, data):
    if path == "/accounts":
        if data:
            raise Problem(400, "expected an empty object")
        account = uuid4().hex
        db.execute("INSERT INTO accounts VALUES (?, 0)", (account,))
        return 201, {"id": account, "balance_paise": 0}

    deposit = re.fullmatch(f"/accounts/({ACCOUNT})/deposits", path)
    if not deposit and path != "/transfers":
        raise Problem(404, "unknown endpoint")

    fields = {"amount_paise"} if deposit else {"from", "to", "amount_paise"}
    if set(data) != fields:
        raise Problem(400, "expected fields " + ", ".join(sorted(fields)))
    amount = data["amount_paise"]
    if type(amount) is not int or not 1 <= amount <= MAX_PAISE:
        raise Problem(400, "amount_paise must be a positive signed 64-bit integer")

    if deposit:
        target = deposit[1]
    else:
        source, target = data["from"], data["to"]
        if not all(isinstance(a, str) and re.fullmatch(ACCOUNT, a) for a in (source, target)):
            raise Problem(400, "invalid account ID")
        if source == target:
            raise Problem(400, "accounts must differ")
        if balance(db, source) < amount:
            raise Problem(409, "insufficient funds")
        db.execute("UPDATE accounts SET balance = balance - ? WHERE id = ?", (amount, source))

    updated = balance(db, target) + amount
    if updated > MAX_PAISE:
        raise Problem(409, "balance limit exceeded")
    db.execute("UPDATE accounts SET balance = ? WHERE id = ?", (updated, target))
    if deposit:
        return 200, {"id": target, "balance_paise": updated}
    return 200, data


def write(db, path, data, key):
    # Reserve the writer before checking either the key or the available funds.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if key is not None:
            request = json.dumps([path, data], sort_keys=True)
            row = db.execute("SELECT request, status, body FROM receipts WHERE key = ?", (key,)).fetchone()
            if row:
                if request != row[0]:
                    raise Problem(409, "idempotency key already used")
                return row[1], json.loads(row[2])

        status, body = apply(db, path, data)
        if key is not None:
            db.execute("INSERT INTO receipts VALUES (?, ?, ?, ?)",
                       (key, request, status, json.dumps(body)))
        return status, body


class Handler(BaseHTTPRequestHandler):
    def dispatch(self, db):
        if self.command == "GET":
            match = re.fullmatch(f"/accounts/({ACCOUNT})/balance", self.path)
            if not match:
                raise Problem(404, "unknown endpoint")
            return 200, {"id": match[1], "balance_paise": balance(db, match[1])}

        keys = self.headers.get_all("Idempotency-Key", [])
        if keys and (len(keys) != 1 or not re.fullmatch(r"[!-~]{1,128}", keys[0])):
            raise Problem(400, "invalid idempotency key")
        length = self.headers.get("Content-Length", "0")
        if not re.fullmatch("[0-9]{1,5}", length) or int(length) > 8192:
            raise Problem(400, "invalid body length")
        try:
            data = json.loads(self.rfile.read(int(length)) or b"{}")
        except (ValueError, RecursionError):
            raise Problem(400, "invalid JSON")
        if not isinstance(data, dict):
            raise Problem(400, "expected a JSON object")
        return write(db, self.path, data, keys[0] if keys else None)

    def respond(self):
        try:
            with closing(sqlite3.connect(self.server.database, timeout=10)) as db:
                status, body = self.dispatch(db)
        except Problem as error:
            status, body = error.status, {"error": error.message}
        except sqlite3.OperationalError:
            status, body = 503, {"error": "database unavailable"}

        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = respond


def server(database="wallet.sqlite3", port=8000):
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY,
                balance INTEGER NOT NULL CHECK(typeof(balance) = 'integer' AND balance >= 0)
            );
            CREATE TABLE IF NOT EXISTS receipts (
                key TEXT PRIMARY KEY, request TEXT NOT NULL,
                status INTEGER NOT NULL, body TEXT NOT NULL
            );
        """)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.database = database
    return httpd


if __name__ == "__main__":
    with server() as api:
        print("Wallet listening on http://127.0.0.1:8000")
        try:
            api.serve_forever()
        except KeyboardInterrupt:
            pass
