"""Local signing fence. Never provision on reopen, migration or recovery."""
import hashlib
from functools import lru_cache
import json
import sqlite3
from contextlib import closing
from uuid import uuid4


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def authorization(row, now, nonce=None, owner=None):
    plan = dict(tenant_id=row["tenant"], order_id=row["order_id"], budget_id=row["budget_id"],
                network="offline", asset="mock-USDC", payer=row["tenant"], payee=row["payee"],
                amount_units=row["quoted_units"], authorization_nonce=nonce or uuid4().hex,
                valid_after=now, valid_before=now+3600, intent_digest=row["intent_digest"],
                signer_request_id=digest([row["tenant"],row["order_id"]]))
    if row["route"]:
        route = json.loads(row["route"])
        plan["owner_digest"] = owner
        plan["execution_id"] = plan.pop("authorization_nonce")
        plan.pop("valid_after")
        plan.pop("valid_before")
        plan.update(route=route,network=route["network"],asset=route["asset"],payer=route["payer"],
                    service_id=row["service"],request_digest=row["request_hash"],
                    maximum_amount=row["max_units"],started=now)
    return dict(plan, authorization_digest=digest(plan))


_intent_digest = lru_cache(maxsize=256)(digest)


def valid_plans(db, pair=()):
    orders=" WHERE o.tenant=? AND o.order_id=?" if pair else ""
    bindings=" WHERE b.tenant=? AND b.order_id=?" if pair else ""
    for row in db.execute("""SELECT o.tenant,o.budget_id,o.service,o.payee,o.request_hash,o.max_units,
                            o.quoted_units,o.route,o.intent_digest,o.order_id,p.nonce,p.started,p.authorization FROM orders o
                            LEFT JOIN plans p USING(tenant,order_id)"""+orders,pair):
        if row["payee"] is None:  # migrated snapshots have no signing permission
            if row["authorization"] is not None:
                return False
            continue
        fields = [row[k] for k in ("tenant","budget_id")] + ["offline","mock-USDC"]
        fields.extend(row[k] for k in ("service","payee","request_hash","max_units","quoted_units"))
        if row["route"]:
            fields.append(row["route"])
        if _intent_digest(tuple(fields)) != row["intent_digest"]:
            return False
        if row["nonce"]:
            owner = None
            if row["route"]:
                try:
                    owner = json.loads(row["authorization"])["owner_digest"]
                except (TypeError,KeyError,ValueError):
                    return False
            if row["authorization"] != json.dumps(authorization(row,row["started"],row["nonce"],owner)):
                return False
    for row in db.execute("""SELECT b.*,p.authorization FROM bindings b JOIN plans p USING(tenant,order_id)"""+bindings,pair):
        body = json.loads(row["body"])
        plan = json.loads(row["authorization"])
        if (digest(body)!=row["digest"] or body.get("intent")!=plan["authorization_digest"]
                or body.get("nonce")!=row["wire_nonce"] or row["request"]!=plan["signer_request_id"]):
            return False
    return not db.execute("""SELECT 1 FROM orders o LEFT JOIN bindings b USING(tenant,order_id)
        LEFT JOIN dispatches d USING(tenant,order_id)
        WHERE ((o.route IS NOT NULL AND payment IN ('SUBMITTING','PENDING','SETTLED') AND d.digest IS NULL)
        OR (d.attempted=0 AND (d.receipt IS NOT NULL OR payment IN ('PENDING','SETTLED')))
        OR (d.digest IS NOT NULL AND payment IN ('NEW','RESERVED','AUTH_INTENT','CANCELLED','REJECTED'))
        OR d.digest!=b.digest OR (o.route IS NULL AND b.digest IS NOT NULL))"""+(" AND o.tenant=? AND o.order_id=?" if pair else "")+" LIMIT 1",pair).fetchone()


def provision(engine):
    path = engine.guard
    path.touch(exist_ok=False)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE owner(path TEXT, instance TEXT)")
        db.execute("INSERT INTO owner VALUES(?,?)",(str(engine.path),engine.instance))
        db.execute("CREATE TABLE claims(request TEXT PRIMARY KEY, digest TEXT NOT NULL)")


def _matches(db):
    known=dict(db.execute("""SELECT json_extract(authorization,'$.signer_request_id'),
          json_extract(authorization,'$.authorization_digest') FROM buyer.plans"""))
    known.update(db.execute("SELECT 'final:'||request,digest FROM buyer.bindings"))
    return all(known.get(k)==v for k,v in db.execute("SELECT * FROM claims"))


def permitted(engine, claim=None, *, final=None, verify=None, full=False, bind=None, post=None):
    """Two local DELETE-journal files. A claim and its shared epoch commit together."""
    if engine.recovery:
        return False
    write=bool(claim or final or post)
    try:
        with closing(sqlite3.connect(engine.guard.as_uri()+"?mode=rw",uri=True)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("ATTACH DATABASE ? AS buyer",(engine.path.as_uri()+"?mode=rw",))
            for schema in ("main","buyer"):
                db.execute(f"PRAGMA {schema}.synchronous=FULL")
                if db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0]!="delete":
                    return False
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if db.execute("SELECT * FROM owner").fetchall()!=[(str(engine.path),engine.instance)]:
                return False
            if db.execute("SELECT instance FROM buyer.identity WHERE quarantined=0").fetchone()!=(engine.instance,):
                return False
            epoch=db.execute("""SELECT fence FROM buyer.audit_state WHERE blocked=0 AND invalid=0
                AND NOT EXISTS(SELECT 1 FROM buyer.affected) AND NOT EXISTS(SELECT 1 FROM buyer.movement)""").fetchone()
            if not epoch:
                return False
            exists=db.execute("SELECT 1 FROM main.sqlite_master WHERE name='seal'").fetchone()
            if exists:
                if db.execute("SELECT epoch FROM seal WHERE dirty=0").fetchall()!=[epoch]:
                    return False
            elif epoch!=('initial',):
                return False
            if (full or not exists) and not _matches(db):
                return False
            if not write and not verify:
                return True
            if not exists:
                if not write:
                    return False
                db.execute("CREATE TABLE seal(epoch TEXT,dirty INTEGER)")
                db.execute("INSERT INTO seal VALUES('initial',0)")
                for op in ('INSERT','DELETE','UPDATE'):
                    db.execute(f"CREATE TRIGGER changed_{op} AFTER {op} ON claims BEGIN UPDATE seal SET dirty=1; END")
            if final or verify:
                request,intent,value=final or verify
                key="final:"+request
                if final:
                    if bind is None:
                        return False
                    from . import integrity
                    db.row_factory=sqlite3.Row
                    if not integrity.clean(db,attached=True):
                        return False
                    bind(db)
                    engine.fault("binding_uncommitted")
                    if not integrity.verify(db):
                        return False
                    integrity.clear(db)
                    db.row_factory=None
                if db.execute("SELECT digest FROM buyer.bindings WHERE request=?",(request,)).fetchone()!=(value,):
                    return False
                if db.execute("SELECT digest FROM claims WHERE request=?",(request,)).fetchone()!=(intent,):
                    return False
                if verify:
                    if db.execute("SELECT digest FROM claims WHERE request=?",(key,)).fetchone()!=(value,):
                        return False
                    if post:
                        from . import integrity
                        db.row_factory=sqlite3.Row
                        if not integrity.clean(db,attached=True):
                            return False
                        before=db.total_changes
                        post(db)
                        if not integrity.verify(db):
                            return False
                        integrity.clear(db)
                        if db.total_changes!=before:
                            token=uuid4().hex
                            db.execute("UPDATE seal SET epoch=?",(token,))
                            db.execute("UPDATE buyer.audit_state SET fence=?",(token,))
                        db.commit()
                    return True
                if db.execute("DELETE FROM buyer.unlicensed WHERE request=?",(request,)).rowcount!=1:
                    return False
            else:
                key,value=claim["signer_request_id"],claim["authorization_digest"]
                if db.execute("""SELECT json_extract(authorization,'$.authorization_digest') FROM buyer.plans
                     WHERE json_extract(authorization,'$.signer_request_id')=?""",(key,)).fetchone()!=(value,):
                    return False
            db.execute("INSERT INTO claims VALUES(?,?)",(key,value))
            token=uuid4().hex
            db.execute("UPDATE seal SET epoch=?,dirty=0",(token,))
            db.execute("UPDATE buyer.audit_state SET fence=?",(token,))
            engine.fault("final_checkpoint" if final else "claim_checkpoint")
            db.commit()
            return True
    except sqlite3.Error:
        return False


def recorded(engine, bindings):
    """Read-only cross-check. No signing permission, including on quarantined buyers."""
    if not bindings:
        return True
    try:
        with closing(sqlite3.connect(engine.guard.as_uri()+"?mode=ro",uri=True)) as db:
            db.execute("BEGIN")
            if db.execute("SELECT instance FROM owner").fetchall()!=[(engine.instance,)]:
                return False
            if len(bindings)==1:
                key,intent,final=bindings[0]
                return (db.execute("SELECT digest FROM claims WHERE request=?",(key,)).fetchone()==(intent,)
                        and db.execute("SELECT digest FROM claims WHERE request=?",("final:"+key,)).fetchone()==(final,))
            claims=dict(db.execute("SELECT request,digest FROM claims"))
            return all(claims.get(key)==intent and claims.get("final:"+key)==final
                       for key,intent,final in bindings)
    except sqlite3.Error:
        return False
