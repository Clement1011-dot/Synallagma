"""Additive v4 integrity metadata. Dirty sets live in the same rollback journal as their rows."""
from . import authority


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS recovery_window(
        tenant TEXT,order_id TEXT,start INTEGER NOT NULL,anchor TEXT NOT NULL,
        cursor INTEGER NOT NULL,hits TEXT NOT NULL DEFAULT '[]',hint TEXT,response INTEGER,
        span INTEGER NOT NULL DEFAULT 1000 CHECK(span BETWEEN 1 AND 1000),
        PRIMARY KEY(tenant,order_id),FOREIGN KEY(tenant,order_id) REFERENCES bindings) STRICT""")
    if not any(col[1]=="span" for col in db.execute("PRAGMA table_info(recovery_window)")):
        db.execute("ALTER TABLE recovery_window ADD COLUMN span INTEGER NOT NULL DEFAULT 1000 CHECK(span BETWEEN 1 AND 1000)")
    db.execute("""CREATE TABLE IF NOT EXISTS captures(
        tenant TEXT,order_id TEXT,digest TEXT NOT NULL REFERENCES bindings(digest),
        origin TEXT NOT NULL,event TEXT NOT NULL UNIQUE,auth TEXT NOT NULL UNIQUE,
        proof TEXT NOT NULL,checksum TEXT NOT NULL,PRIMARY KEY(tenant,order_id),
        FOREIGN KEY(tenant,order_id) REFERENCES dispatches) STRICT""")
    db.execute("""CREATE TABLE IF NOT EXISTS audit_log(
        tenant TEXT,budget_id TEXT,checked INTEGER,seq INTEGER,result TEXT,reason TEXT,
        PRIMARY KEY(tenant,budget_id)) STRICT""")
    db.execute("CREATE TABLE IF NOT EXISTS stop_reason(id INTEGER PRIMARY KEY,reason TEXT) STRICT")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='audit_state'").fetchone():
        return
    db.execute("CREATE TABLE audit_state(id INTEGER PRIMARY KEY CHECK(id=1), fence TEXT, invalid INTEGER, blocked INTEGER)")
    db.execute("INSERT INTO audit_state VALUES(1,'initial',0,0)")
    db.execute("CREATE TABLE affected(tenant TEXT,order_id TEXT, PRIMARY KEY(tenant,order_id)) WITHOUT ROWID")
    db.execute("CREATE TABLE movement(tenant TEXT,budget_id TEXT,h INTEGER,s INTEGER) STRICT")
    db.execute("CREATE TABLE signer_tip(seq INTEGER PRIMARY KEY,request TEXT,digest TEXT)")
    db.execute("CREATE TABLE unlicensed(request TEXT PRIMARY KEY)")
    db.execute("CREATE INDEX event_budget ON ledger_events(tenant,budget_id,seq)")
    db.execute("CREATE INDEX order_budget ON orders(tenant,budget_id)")
    for table in ('orders','plans','bindings','dispatches','ledger_events','budgets','operations'):
        for op in ('INSERT','UPDATE','DELETE'):
            sql="UPDATE audit_state SET invalid=1;"
            if op!='DELETE':
                if table=='budgets':
                    delta="NEW.held_units,NEW.spent_units" if op=='INSERT' else "NEW.held_units-OLD.held_units,NEW.spent_units-OLD.spent_units"
                    sql=f"INSERT INTO movement VALUES(NEW.tenant,NEW.budget_id,{delta});"
                elif table=='operations':
                    if op=='INSERT':
                        sql="INSERT INTO movement VALUES(NEW.tenant,NEW.budget_id,0,0);"
                else:
                    sql="INSERT OR IGNORE INTO affected VALUES(NEW.tenant,NEW.order_id);"
                    if table=='ledger_events':
                        sql+="INSERT INTO movement VALUES(NEW.tenant,NEW.budget_id,-NEW.delta_held,-NEW.delta_spent);"
                    if table=='bindings' and op=='INSERT':
                        sql+="INSERT INTO unlicensed VALUES(NEW.request);"
            db.execute(f"CREATE TRIGGER track_{table}_{op} AFTER {op} ON {table} BEGIN {sql} END")


def clean(db,attached=False):
    schema="buyer" if attached else "main"
    return db.execute(f"""SELECT 1 FROM audit_state WHERE id=1 AND invalid=0
        AND NOT EXISTS(SELECT 1 FROM affected) AND NOT EXISTS(SELECT 1 FROM movement)
        AND (SELECT count(*) FROM {schema}.sqlite_master WHERE type='trigger' AND name GLOB 'track_*')=21
        AND EXISTS(SELECT 1 FROM control WHERE id=1)""").fetchone() is not None


def clear(db):
    db.execute("DELETE FROM affected")
    db.execute("DELETE FROM movement")


def verify(db):
    if not db.execute("SELECT 1 FROM audit_state WHERE invalid=0").fetchone():
        return False
    for t,b,h,s in db.execute("SELECT tenant,budget_id,sum(h),sum(s) FROM movement GROUP BY tenant,budget_id"):
        if h or s or not db.execute("""SELECT 1 FROM budgets JOIN operations USING(tenant,budget_id)
                WHERE tenant=? AND budget_id=? AND initial_limit=limit_units""",(t,b)).fetchone():
            return False
    for pair in db.execute("SELECT * FROM affected"):
        if not authority.valid_plans(db,tuple(pair)):
            return False
        row=db.execute("""SELECT payment,quoted_units,nonce,proof FROM orders LEFT JOIN plans USING(tenant,order_id)
            WHERE tenant=? AND order_id=? AND (delivery='DELIVERED')=(result_ref IS NOT NULL)
            AND (nonce IS NULL OR (amount=quoted_units AND intent=intent_digest))""",tuple(pair)).fetchone()
        if not row:
            return False
        state,q,nonce,proof=row
        if (state in ('RESERVED','REJECTED','CANCELLED')) != (nonce is None):
            return False
        expected=[] if state=='REJECTED' else [('RESERVE',q)]
        if state in ('CANCELLED','PROVEN_UNPAID'):
            expected.append(('RELEASE',-q))
        if state=='SETTLED':
            expected.append(('CAPTURE',-q))
        prefix={'SETTLED':'PAID-', 'PROVEN_UNPAID':'VOID-'}.get(state)
        if proof!=(prefix+nonce if prefix else None):
            return False
        if expected!=[tuple(r) for r in db.execute("""SELECT kind,delta_held FROM ledger_events
                WHERE tenant=? AND order_id=? ORDER BY seq""",tuple(pair))]:
            return False
    return True


def evidence_ok(db):
    """Full replay only. No adapter imports or network access."""
    import json
    try:
        for r in db.execute("""SELECT o.tenant,o.order_id,o.payment,o.route,c.*,b.digest AS bound,
                b.body,d.attempted,d.digest AS dispatched,w.start,w.anchor
                FROM orders o LEFT JOIN captures c USING(tenant,order_id)
                LEFT JOIN bindings b USING(tenant,order_id)
                LEFT JOIN dispatches d USING(tenant,order_id)
                LEFT JOIN recovery_window w USING(tenant,order_id)
                WHERE c.digest IS NOT NULL OR json_extract(o.route,'$.evidence_required')=1"""):
            route=json.loads(r["route"])
            if not route.get("evidence_required") or (r["payment"]=="SETTLED")!=(r["digest"] is not None):
                return False
            if r["attempted"] and (r["start"] is None or not r["anchor"]):
                return False
            if not r["digest"]:
                continue
            record=[r[k] for k in ("tenant","order_id","digest","origin","event","auth","proof")]
            if (authority.digest(record)!=r["checksum"] or r["bound"]!=r["digest"]
                    or r["dispatched"]!=r["digest"] or r["attempted"]!=1
                    or route["channel"]!=r["origin"]):
                return False
            proof=json.loads(r["proof"])
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='testnet_observations'").fetchone():
                return False
            obs=db.execute("""SELECT chain,token,payer,nonce,tx,idx,height,block,level,digest
                  FROM testnet_observations WHERE tenant=? AND order_id=?""",record[:2]).fetchone()
            if (not obs or obs[8]!=2 or obs[9]!=r["digest"] or obs[6]!=proof["height"]
                    or obs[7]!=proof["block"] or r["event"]!=f"{obs[0]}/{obs[4]}/{obs[5]}"
                    or r["auth"]!=f"{obs[0]}/{obs[1]}/{obs[2]}/{obs[3]}"):
                return False
            if (proof["level"]!="FINALIZED" or proof["height"]<r["start"]
                    or proof["message"]!=json.loads(r["body"])["message"]
                    or proof["event"]!=r["event"] or proof["auth"]!=r["auth"]):
                return False
        return True
    except (ValueError,KeyError,TypeError,AttributeError):
        return False
