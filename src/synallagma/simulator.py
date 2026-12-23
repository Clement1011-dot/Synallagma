"""Offline services with their own durable commits. No engine imports."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path


class Store:
    def __init__(self, path, fault=lambda point: None, checkpoint=lambda: None):
        self.path = Path(path).resolve()
        self.fault = fault
        self.checkpoint = checkpoint
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS clock(id INTEGER PRIMARY KEY, now INTEGER NOT NULL) STRICT;
                INSERT OR IGNORE INTO clock VALUES(1,0);
                CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, digest TEXT NOT NULL) STRICT;
                CREATE TABLE IF NOT EXISTS calls(tenant TEXT,order_id TEXT,nonce TEXT);
                CREATE TABLE IF NOT EXISTS auth(nonce TEXT PRIMARY KEY,amount INTEGER,intent TEXT) STRICT;
                CREATE TABLE IF NOT EXISTS chain(nonce TEXT PRIMARY KEY,verdict TEXT,amount INTEGER,intent TEXT) STRICT;
                CREATE TABLE IF NOT EXISTS jobs(nonce TEXT PRIMARY KEY,status TEXT,result TEXT) STRICT;
                CREATE TABLE IF NOT EXISTS recovery_log(order_id TEXT,state TEXT);
                CREATE TABLE IF NOT EXISTS sends(nonce TEXT);
            """)

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path,isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()
        if write:
            self.checkpoint()

    def counts(self):
        with self.connection() as db:
            return {name: db.execute("SELECT count(*) FROM "+table).fetchone()[0]
                    for name,table in dict(calls="calls",authorizations="auth",sends="sends",
                        charges="chain WHERE verdict='PAID'",jobs="jobs",
                        deliveries="jobs WHERE status='DELIVERED'").items()}


class Clock:
    def __init__(self, store):
        self.store = store

    def now(self):
        with self.store.connection() as db:
            return db.execute("SELECT now FROM clock").fetchone()[0]

    def advance(self, seconds):
        if type(seconds) is not int or seconds < 0:
            raise ValueError("INVALID_TIME")
        with self.store.connection(True) as db:
            db.execute("UPDATE clock SET now=now+?",(seconds,))


class Signer:
    def __init__(self, store):
        self.store = store

    def sign(self, plan):
        with self.store.connection(True) as db:
            db.execute("INSERT INTO calls VALUES(?,?,?)",
                       (plan["tenant_id"],plan["order_id"],plan["authorization_nonce"]))
        with self.store.connection(True) as db:
            db.execute("INSERT INTO requests VALUES(?,?)",
                       (plan["signer_request_id"],plan["authorization_digest"]))
            db.execute("INSERT INTO auth VALUES(?,?,?)",
                       (plan["authorization_nonce"],plan["amount_units"],plan["intent_digest"]))
        self.store.fault("signed")
        return plan


class Blockchain:
    def __init__(self, store):
        self.store = store

    def finalize(self, nonce, verdict="PAID"):
        if verdict not in ("PAID","VOID"):
            raise ValueError("INVALID_VERDICT")
        with self.store.connection(True) as db:
            if not db.execute("""INSERT INTO chain SELECT nonce,?,amount,intent FROM auth
                              WHERE nonce=?""",(verdict,nonce)).rowcount:
                raise ValueError("NO_AUTH")
            self.store.fault("chain_write")


class Merchant:
    def __init__(self, store):
        self.store = store

    def create(self, nonce):
        with self.store.connection(True) as db:
            db.execute("INSERT OR IGNORE INTO jobs VALUES(?,'ACCEPTED',NULL)",(nonce,))

    def finish(self, nonce, status="DELIVERED"):
        if nonce is None:
            return False
        if status not in ("RUNNING","DELIVERED","FAILED"):
            raise ValueError("INVALID_JOB_STATE")
        with self.store.connection(True) as db:
            db.execute("""UPDATE jobs SET status=?,result=? WHERE nonce=?
                          AND status IN ('ACCEPTED','RUNNING')""",
                       (status,"video-"+nonce if status=="DELIVERED" else None,nonce))


class Transport:
    def __init__(self, store, mode="normal"):
        self.store, self.mode = store,mode

    def send(self, token):
        nonce = token["authorization_nonce"]
        with self.store.connection(True) as db:
            db.execute("INSERT INTO sends VALUES(?)",(nonce,))
        if self.mode in ("402","503"):
            raise ConnectionError(self.mode)
        if self.mode != "pending":
            Blockchain(self.store).finalize(nonce)
        self.store.fault("charged")
        Merchant(self.store).create(nonce)
        self.store.fault("receipt")
        if self.mode == "lost":
            raise TimeoutError()


class Observer:
    def __init__(self, store, hidden=False, supports_jobs=True):
        self.supports_jobs = supports_jobs
        self.path, self.hidden = store.path, hidden

    def read(self, plan):
        db = sqlite3.connect(self.path.as_uri()+"?mode=ro",uri=True)
        try:
            db.execute("BEGIN")
            key = (plan["nonce"],)
            try:
                evidence = None if self.hidden else db.execute(
                    "SELECT verdict,nonce,amount,intent FROM chain WHERE nonce=?",key).fetchone()
            except sqlite3.Error:
                # An independent job lookup remains useful during a payment outage.
                evidence = None
            try:
                job = (db.execute("SELECT status,result FROM jobs WHERE nonce=?",key).fetchone()
                       if self.supports_jobs else ("UNSUPPORTED",None))
            except sqlite3.Error:
                job = None
            return evidence, job or ("UNKNOWN",None), db.execute("SELECT now FROM clock").fetchone()[0]
        finally:
            db.close()
