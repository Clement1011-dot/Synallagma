"""Explicit, synchronous v2 exact adapter for offline execution only."""
from contextlib import ExitStack
from threading import BoundedSemaphore
from dataclasses import asdict
from importlib.metadata import version
import json
try:
    import fcntl
except ImportError:
    fcntl = None
import sqlite3
import time

import httpx
from x402 import x402ClientSync
from x402.http.utils import (decode_payment_required_header, encode_payment_signature_header,
                             decode_payment_response_header)
from x402.mechanisms.evm.exact import ExactEvmScheme

from ... import Error, authority, units, decode_atomic
from .offline import ASSET, OFFER, PAYEE, PAYER, ROUTE, URL, Observer, Services


class FakeBackend:
    def __init__(self,services,fault):
        self.services,self.fault=services,fault

    def sign_bound(self,request,fingerprint,body):
        return self.services.fake_sign(request,body["nonce"],fingerprint,self.fault)


class ControlledSigner:
    address = PAYER
    recipient = PAYEE

    def __init__(self, engine, services, plan, owner):
        self.backend = FakeBackend(services,engine.fault)
        self.owner = owner
        self.engine, self.services, self.plan = engine, services, plan

    def _policy(self):
        return ROUTE,PAYER,ASSET,"USDC",84532,int(time.time())

    def sign_typed_data(self, domain, types, primary_type, message):
        e, p = self.engine, self.plan
        if authority.digest(self.owner)!=p["owner_digest"]:
            raise Error("NO_EXECUTION_RIGHT")
        e.fault("nonce")
        fields = [(f.name,f.type) for f in types[primary_type]]
        expected = [("from","address"),("to","address"),("value","uint256"),
                    ("validAfter","uint256"),("validBefore","uint256"),("nonce","bytes32")]
        route,payer,asset,name,chain,now = self._policy()
        if (primary_type!="TransferWithAuthorization" or list(types)!=[primary_type] or fields!=expected
                or asdict(domain)!=dict(name=name,version="2",chain_id=chain,verifying_contract=asset)
                or p["route"]!=route or p["payer"]!=message["from"] or message["from"]!=payer
                or p["payee"]!=message["to"] or message["to"]!=self.recipient
                or set(message)!={k for k,_ in fields} or type(message["value"]) is not int
                or message["value"]!=p["amount_units"] or type(message["validAfter"]) is not int or message["validAfter"]!=0
                or type(message["validBefore"]) is not int
                or not p["started"]<=now<message["validBefore"]<=now+route["ttl"]
                or type(message["nonce"]) is not bytes or len(message["nonce"])!=32):
            raise Error("INVALID_TYPED_DATA")
        nonce = "0x"+message["nonce"].hex()
        if hasattr(self,"claim"):
            raise Error("AUTHORIZATION_ALREADY_BOUND")
        self.message = message | {"nonce":nonce}
        body = dict(intent=p["authorization_digest"],domain=asdict(domain),fields=fields,
                    primaryType=primary_type,message=self.message,nonce=nonce)
        request, fingerprint = p["signer_request_id"], authority.digest(body)
        pair = e.tenant,p["order_id"]
        def bind(db):
            order = e._result(db,p["order_id"])
            if (order["payment"]!="AUTH_INTENT" or order["reserved_units"]!=p["amount_units"]
                    or json.loads(e._plan(db,p["order_id"])["authorization"])!=p
                    or db.execute("SELECT frozen FROM control").fetchone()[0]):
                raise Error("NO_EXECUTION_RIGHT")
            db.execute("INSERT INTO bindings VALUES(?,?,?,?,?,?)",
                       (*pair,request,nonce,json.dumps(body,sort_keys=True),fingerprint))
        self.claim = request,p["authorization_digest"],fingerprint
        if not authority.permitted(e,final=self.claim,bind=bind):
            raise Error("RECOVERY_BLOCKED")
        e.fault("bound")
        e.fault("licensed")
        with self.services.db("signer") as db:
            if db.execute("SELECT 1 FROM calls WHERE request=? OR nonce=?",(request,nonce)).fetchone():
                raise Error("SIGNER_HISTORY")
        if not authority.permitted(e,verify=self.claim):
            raise Error("RECOVERY_BLOCKED")
        with e._transaction() as db:
            row=db.execute("""SELECT body,digest,authorization,payment,held_units FROM bindings
                JOIN plans USING(tenant,order_id) JOIN orders USING(tenant,order_id)
                JOIN budgets USING(tenant,budget_id) WHERE bindings.tenant=? AND bindings.order_id=?""",pair).fetchone()
            if (not row or row[1]!=fingerprint or authority.digest(json.loads(row[0]))!=fingerprint
                    or json.loads(row[2])!=p or row[3]!="AUTH_INTENT" or row[4]<p["amount_units"]
                    or db.execute("SELECT frozen OR blocked OR quarantined FROM control,audit_state,identity").fetchone()[0]):
                raise Error("NO_EXECUTION_RIGHT")
        signature = self.backend.sign_bound(request,fingerprint,json.loads(row[0]))
        e.fault("signed")
        with self.services.db("signer") as db:
            seq = db.execute("SELECT rowid FROM signed WHERE request=? AND digest=?",(request,fingerprint)).fetchone()[0]
        with e._transaction(True) as db:
            db.execute("INSERT INTO signer_tip VALUES(?,?,?)",(seq,request,fingerprint))
        with self.services.db("signer",True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='pending_checks'").fetchone():
                db.execute("DELETE FROM pending_checks WHERE request=?",(request,))
        return signature


class _Attempt:
    route = ROUTE

    def __init__(self, adapter, required):
        self.adapter, self.required = adapter, required

    def sign(self, plan, owner):
        a = self.adapter
        self.signer = ControlledSigner(a.engine,a.services,plan,owner)
        sdk = x402ClientSync()
        sdk.set_spend_controls({"allowed_assets":[{"network":ROUTE["network"],"asset":ASSET,
                                 "max_amount_per_payment":str(plan["amount_units"])}]})
        sdk.register(ROUTE["network"],ExactEvmScheme(self.signer))
        payload = sdk.create_payment_payload(self.required)
        if payload.payload["authorization"]!={k:str(v) for k,v in self.signer.message.items()}:
            raise Error("MISMATCH")
        self.header = encode_payment_signature_header(payload)
        a.engine.fault("returned")
        return plan

    def send(self, token):
        a, e = self.adapter, self.adapter.engine
        pair = e.tenant,token["order_id"]
        request, _, fingerprint = self.signer.claim
        if not authority.permitted(e,verify=self.signer.claim):
            raise Error("RECOVERY_BLOCKED")
        with a.services.db("signer") as db:
            if db.execute("SELECT digest FROM signed WHERE request=?",(request,)).fetchone()!=(fingerprint,):
                raise Error("SIGNER_HISTORY")
        with e._transaction(True) as db:
            if (e._result(db,token["order_id"])["payment"]!="SUBMITTING"
                    or db.execute("SELECT frozen OR blocked OR quarantined FROM control,audit_state,identity").fetchone()[0]
                    or db.execute("""UPDATE dispatches SET attempted=1 WHERE tenant=? AND order_id=?
                                  AND digest=? AND attempted=0""",(*pair,fingerprint)).rowcount!=1):
                raise Error("SEND_BLOCKED")
        e.fault("attempt")
        response = a._post(token["order_id"],self.header)
        e.fault("response")
        if response.status_code!=200:
            raise Error("NO_RECEIPT")
        receipt = decode_payment_response_header(response.headers["PAYMENT-RESPONSE"])
        if (not receipt.success or not receipt.transaction or receipt.network!=ROUTE["network"]
                or receipt.payer!=PAYER or decode_atomic(receipt.amount)!=token["amount_units"]):
            raise Error("INVALID_RECEIPT")
        with e._transaction(True) as db:
            db.execute("UPDATE dispatches SET receipt=? WHERE tenant=? AND order_id=?",
                       (authority.digest(receipt.model_dump()),*pair))
        e.fault("receipt_saved")


class OfflineX402:
    """Register by binding one engine. No URL, wallet or transport injection."""
    def __init__(self, engine, *, mode="ok", price_units=600000):
        if version("x402")!="2.31.0":
            raise Error("SDK_VERSION")
        self.engine, self.mode = engine, mode
        # Limit contention in the offline adapter. Other adapters and processes
        # still compete through SQLite; this gate grants no execution rights.
        self._admission = BoundedSemaphore(2)
        if type(price_units) is not int:
            raise ValueError("INVALID_AMOUNT")
        self._price = units(price_units)
        self.services = Services(engine.path)
        self.services.price = self._price

    @staticmethod
    def now():
        return int(time.time())

    def _post(self,key,header=None):
        transport = httpx.MockTransport(lambda req:self.services.handle(req,self.mode,self.engine.fault))
        with httpx.Client(transport=transport,trust_env=False,follow_redirects=False) as client:
            return client.post(URL,json={"order":key},headers={"PAYMENT-SIGNATURE":header} if header else {})

    def _gate(self, stack, kind, key):
        # Performance only. Contention or unsupported platforms fall back to DB arbitration.
        if fcntl is None:
            return
        stripe = authority.digest([self.engine.tenant,key])[:2]
        deadline = time.monotonic()+1
        try:
            gate = stack.enter_context(open(f"{self.engine.path}.quote-{kind}{stripe}.lock","ab"))
            while True:
                try:
                    fcntl.flock(gate,fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    if time.monotonic()>=deadline:
                        return
                    time.sleep(.002)
        except OSError:
            return

    def purchase(self, order_id, budget_id, max_units=600000):
        units(max_units)
        with self._admission, self.engine.session(), ExitStack() as order:
            self._gate(order,"o",order_id)
            with ExitStack() as budget:
                current, required = self._quote(order_id,budget_id,max_units,budget)
            if current["payment"]!="RESERVED":
                return current
            return self._execute(order_id,required)

    def _quote(self, order_id, budget_id, max_units, budget):
        e = self.engine
        # The demo's fixed catalog price allows validating retries without contacting the seller.
        params = dict(quoted_units=self._price,service_id="task",payee=PAYEE,route=ROUTE,
                      request_digest=authority.digest({"order":order_id}))
        with e._transaction() as db:
            old = e._lookup(db,order_id)
        if old:
            current = e.prepare(order_id,budget_id,max_units,**params)
            if current["payment"]!="RESERVED":
                return current,None
        elif e.snapshot(budget_id)["available"] < 2*self._price:
            # Contend only for the last affordable unit. Never share a quote.
            self._gate(budget,"b",budget_id)
            rejected = e._prepare(order_id,budget_id,max_units,reject_only=True,**params)
            if rejected and rejected["payment"]!="RESERVED":
                return rejected,None
        quote = self._post(order_id)
        required = decode_payment_required_header(quote.headers["PAYMENT-REQUIRED"])
        if (quote.status_code!=402 or required.x402_version!=2 or required.resource.url!=URL
                or required.extensions or len(required.accepts)!=1
                or decode_atomic(required.accepts[0].amount)!=self._price
                or required.accepts[0].model_dump(by_alias=True,exclude_none=True)!=dict(OFFER,amount=str(self._price))):
            raise Error("INVALID_QUOTE")
        current = e.prepare(order_id,budget_id,max_units,**params)
        return current,required

    def _execute(self, order_id, required):
        e = self.engine
        if not authority.permitted(e):
            raise Error("RECOVERY_BLOCKED")
        try:
            self._preflight(order_id)
        except Error:
            # A winner may be between binding and permission commits.
            current = e.order(order_id)
            if current["payment"]!="RESERVED":
                return current
            raise
        attempt = _Attempt(self,required)
        return e.execute_once(order_id,attempt,attempt,self)

    def _preflight(self,key):
        with self.engine._transaction() as db:
            if db.execute("SELECT 1 FROM unlicensed LIMIT 1").fetchone():
                raise Error("AUTHORITY_HISTORY")  # legacy split commit, never auto-complete
            tip=db.execute("SELECT * FROM signer_tip ORDER BY seq DESC LIMIT 1").fetchone()
        with self.services.db("signer") as db:
            db.execute("BEGIN")
            tracked=db.execute("SELECT 1 FROM sqlite_master WHERE name='signer_status'").fetchone()
            if tracked and db.execute("SELECT 1 FROM pending_checks LIMIT 1").fetchone():
                tracked=False  # cross-check interrupted or foreign calls against buyer history
            if tracked:
                if db.execute("SELECT dirty FROM signer_status").fetchall()!=[(0,)]:
                    raise Error("SIGNER_HISTORY")
                if tip and not db.execute("SELECT 1 FROM signed WHERE rowid=? AND request=? AND digest=?",tuple(tip)).fetchone():
                    raise Error("SIGNER_HISTORY")
        self._check_history(key if tracked else None)

    def _check_history(self, key=None):
        e = self.engine
        args = () if key is None else (authority.digest([e.tenant,key]),)
        scope = " WHERE request=?" if args else ""
        with e._transaction() as db:
            local = {r:(n,d) for r,n,d in db.execute("SELECT request,wire_nonce,digest FROM bindings"+scope,args)}
            sent = set(r[0] for r in db.execute("SELECT request FROM bindings JOIN dispatches USING(tenant,order_id)"+scope,args))
            claims = [tuple(r) for r in db.execute("""
                SELECT request,json_extract(authorization,'$.authorization_digest'),digest
                FROM bindings JOIN plans USING(tenant,order_id)"""+scope,args)]
        if not authority.recorded(e,claims):
            raise Error("AUTHORITY_HISTORY")
        with self.services.db("signer") as db:
            db.execute("BEGIN")
            signed = {r:(n,d) for r,n,d in db.execute("SELECT request,nonce,digest FROM signed"+scope,args)}
            calls = db.execute("SELECT request,nonce FROM calls"+scope,args).fetchall()
        # A concurrent winner may have bound since the first snapshot.
        if {r for r,n in calls}-local.keys():
            with e._transaction() as db:
                local = {r:(n,d) for r,n,d in db.execute("SELECT request,wire_nonce,digest FROM bindings")}
        if (any(r not in local or local[r][0]!=n for r,n in calls)
                or len(set(r for r,n in calls))!=len(calls)
                or not {(r,n) for r,(n,d) in signed.items()}<=set(calls)
                or not signed.items()<=local.items() or not sent<=signed.keys()):
            raise Error("SIGNER_HISTORY")

    def recover(self, order_id, *, hidden=False):
        with self.engine.session():
            self._check_history(order_id)
            return self.engine.reconcile(order_id,Observer(self.engine,self.services,hidden))

    def audit(self,budget_id):
        from .audit import audit
        return audit(self,budget_id)
