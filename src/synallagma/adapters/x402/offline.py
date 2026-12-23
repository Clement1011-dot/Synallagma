"""Isolated offline fixtures. No sockets, private keys, facilitator or RPC."""
import base64
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import time


from ... import Error

URL = "https://merchant.invalid/task"
ASSET = "0x"+"33"*20
PAYER, PAYEE = "0x"+"11"*20, "0x"+"22"*20
ROUTE = dict(channel="offline-x402-v2",network="eip155:84532",asset=ASSET,payer=PAYER,
             scheme="exact",method="eip3009",ttl=60,url=URL)
OFFER = dict(network=ROUTE["network"], asset=ASSET, payTo=PAYEE, amount="600000", scheme="exact",
             maxTimeoutSeconds=60, extra=dict(name="USDC",version="2",assetTransferMethod="eip3009"))


def encode(data):
    return base64.b64encode(json.dumps(data).encode()).decode()


def decode_payment_signature_header(header):
    """Preserve the benchmark import without loading the SDK for read-only commands."""
    from x402.http.utils import decode_payment_signature_header as decode
    return decode(header)


class Services:
    price = 600000

    def __init__(self, prefix):
        self.prefix = str(prefix)
        # Never silently recreate missing history on reopen.
        initialized = self.path("services").exists()
        for name, schema in {
            "signer": """CREATE TABLE IF NOT EXISTS calls(request TEXT,nonce TEXT);
                         CREATE TABLE IF NOT EXISTS signed(request TEXT PRIMARY KEY,nonce TEXT UNIQUE,digest TEXT);
                         CREATE INDEX IF NOT EXISTS call_req ON calls(request);
                         CREATE INDEX IF NOT EXISTS call_nonce ON calls(nonce);
                         CREATE TABLE IF NOT EXISTS pending_checks(request TEXT PRIMARY KEY);
                         CREATE TABLE IF NOT EXISTS signer_status(dirty INTEGER);
                         INSERT INTO signer_status SELECT 0 WHERE NOT EXISTS(SELECT 1 FROM signer_status);""",
            "merchant": """CREATE TABLE IF NOT EXISTS requests(kind TEXT,nonce TEXT);
                           CREATE TABLE IF NOT EXISTS jobs(nonce TEXT PRIMARY KEY,status TEXT);""",
            "proof": """CREATE TABLE IF NOT EXISTS charges(nonce TEXT PRIMARY KEY,payer TEXT,
                        recipient TEXT,amount INTEGER,asset TEXT,network TEXT) STRICT;"""
        }.items():
            if initialized:
                continue
            with closing(sqlite3.connect(self.path(name))) as db:
                db.executescript(schema)
                if name=="signer":
                    for table in ("calls","signed"):
                        for op in ("INSERT","DELETE","UPDATE"):
                            db.execute(f"""CREATE TRIGGER IF NOT EXISTS mark_{table}_{op} AFTER {op} ON {table}
                                       BEGIN UPDATE signer_status SET dirty=1; END""")
        if not initialized:
            self.path("services").touch()

    def path(self,name):
        return Path(self.prefix+"."+name+".sqlite").resolve()

    @contextmanager
    def db(self,name,write=False):
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(self.path(name).as_uri()+"?mode="+mode,uri=True)) as db, db:
            if write:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
            yield db

    def fake_sign(self, request, nonce, fingerprint, fault=lambda point: None):
        with self.db("signer",True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='pending_checks'").fetchone():
                db.execute("INSERT INTO pending_checks VALUES(?)",(request,))
            self._append(db,"INSERT INTO calls VALUES(?,?)",(request,nonce))
        fault("called")
        with self.db("signer",True) as db:
            self._append(db,"INSERT INTO signed VALUES(?,?,?)",(request,nonce,fingerprint))
        return bytes(65)

    @staticmethod
    def _append(db,sql,values):
        tracked=db.execute("SELECT 1 FROM sqlite_master WHERE name='signer_status'").fetchone()
        if tracked and db.execute("SELECT dirty FROM signer_status").fetchall()!=[(0,)]:
            raise Error("SIGNER_HISTORY")
        db.execute(sql,values)
        if tracked:
            db.execute("UPDATE signer_status SET dirty=0")

    def counts(self):
        with self.db("signer") as db:
            calls, nonces = db.execute("SELECT count(*),count(distinct nonce) FROM calls").fetchone()
            signed = db.execute("SELECT count(*) FROM signed").fetchone()[0]
        with self.db("merchant") as db:
            requests = dict(db.execute("SELECT kind,count(*) FROM requests GROUP BY kind"))
            jobs = db.execute("SELECT count(*) FROM jobs").fetchone()[0]
        with self.db("proof") as db:
            charges = db.execute("SELECT count(*) FROM charges").fetchone()[0]
        return dict(calls=calls,nonces=nonces,authorizations=signed,quotes=requests.get("quote",0),
                    sends=requests.get("paid",0),charges=charges,jobs=jobs)

    def handle(self, req, mode="ok", fault=lambda point: None):
        import httpx
        if str(req.url)!=URL or req.method!="POST":
            raise Error("ORIGIN")
        header = req.headers.get("PAYMENT-SIGNATURE")
        auth = decode_payment_signature_header(header).payload["authorization"] if header else None
        nonce = auth["nonce"] if auth else None
        with self.db("merchant",True) as db:
            db.execute("INSERT INTO requests VALUES(?,?)",("paid" if header else "quote",nonce))
        if not header or mode in ("402","changed","recover_hook"):
            offer = dict(OFFER,amount=str(self.price))
            if mode=="changed" and header:
                offer["amount"]="700000"
            if mode=="recipient":
                offer["payTo"]=PAYER
            if mode=="permit":
                offer["extra"]={"assetTransferMethod":"permit2"}
            body = dict(x402Version=2,resource=dict(url=URL,description="task",mimeType="application/json"),
                        accepts=[offer])
            return httpx.Response(402,headers={"PAYMENT-REQUIRED":encode(body)})
        if mode in ("307","308"):
            return httpx.Response(int(mode),headers={"location":"https://other.invalid/"})
        fault("received")
        with self.db("proof",True) as db:
            db.execute("INSERT OR IGNORE INTO charges VALUES(?,?,?,?,?,?)",
                       (nonce,auth["from"],auth["to"],int(auth["value"]),ASSET,ROUTE["network"]))
        fault("charged")
        with self.db("merchant",True) as db:
            db.execute("INSERT OR IGNORE INTO jobs VALUES(?,?)",
                       (nonce,"ACCEPTED" if mode=="delayed" else "DELIVERED"))
        fault("sent")
        if mode=="disconnect":
            raise httpx.ReadError("lost")
        receipt = dict(success=True,network=ROUTE["network"],transaction="0x"+"ab"*32,
                       amount=auth["value"],payer=auth["from"])
        return httpx.Response(200,headers={"PAYMENT-RESPONSE":encode(receipt)})


class Observer:
    route = ROUTE

    def __init__(self, engine, services, hidden):
        self.buyer, self.hidden = engine.path, hidden
        self.proof = services.path("proof")
        self.jobs = services.path("merchant")

    def read(self, plan):
        with closing(sqlite3.connect(self.buyer.as_uri()+"?mode=ro",uri=True)) as db:
            binding = db.execute("""SELECT wire_nonce FROM bindings JOIN dispatches USING(tenant,order_id)
                WHERE tenant=? AND order_id=? AND attempted=1""",(plan["tenant"],plan["order_id"])).fetchone()
        proof, job = None, ("UNKNOWN",None)
        if binding:
            nonce = binding[0]
            if not self.hidden:
                try:
                    with closing(sqlite3.connect(self.proof.as_uri()+"?mode=ro",uri=True)) as db:
                        row = db.execute("SELECT * FROM charges WHERE nonce=?",(nonce,)).fetchone()
                except sqlite3.Error:
                    row = None
                if row:
                    if row!=(nonce,PAYER,PAYEE,plan["amount"],ASSET,ROUTE["network"]):
                        raise Error("EVIDENCE_CONFLICT")
                    proof = ("PAID",plan["nonce"],plan["amount"],plan["intent"])
            try:
                with closing(sqlite3.connect(self.jobs.as_uri()+"?mode=ro",uri=True)) as db:
                    status = db.execute("SELECT status FROM jobs WHERE nonce=?",(nonce,)).fetchone()
            except sqlite3.Error:
                status = None
            if status:
                job = (status[0],"job-"+nonce if status[0]=="DELIVERED" else None)
        return proof,job,int(time.time())
