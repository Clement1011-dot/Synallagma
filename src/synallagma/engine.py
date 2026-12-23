import json
import re
import sqlite3
from threading import local
from contextlib import contextmanager
from pathlib import Path

from . import authority, integrity
from .payment import Payments, OPEN, view, Error


_OMITTED = object()


def parse_major(text, *, asset, decimals):
    """Convert positive decimal text using explicit asset precision."""
    if (type(asset) is not str or not asset.strip() or type(decimals) is not int
            or not 0 <= decimals <= 255 or (asset.upper().strip() == "USDC" and decimals != 6)
            or type(text) is not str or len(text) > 275
            or not re.fullmatch(r"(0|[1-9][0-9]{0,18})([.][0-9]+)?", text)):
        raise ValueError("INVALID_AMOUNT")
    whole, _, fraction = text.partition(".")
    if len(fraction) > decimals:
        raise ValueError("INVALID_AMOUNT")
    return units(int(whole + fraction.ljust(decimals, "0")))


def decode_atomic(text):
    if type(text) is not str or not re.fullmatch(r"[1-9][0-9]{0,18}", text):
        raise ValueError("INVALID_AMOUNT")
    return units(int(text))


def units(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError("INVALID_AMOUNT")
    return value


def identifiers(*values):
    if any(type(v) is not str or not v.strip() for v in values):
        raise ValueError("INVALID_ID")


def replay(db, tenant, budget):
    key = tenant, budget
    row = db.execute("SELECT * FROM budgets WHERE tenant=? AND budget_id=?", key).fetchone()
    if not row:
        raise Error("BUDGET_NOT_FOUND")
    limit = row["limit_units"]
    config = db.execute("SELECT initial_limit FROM operations WHERE tenant=? AND budget_id=?", key).fetchone()
    ok = config is not None and config[0] == limit
    orders = {o: (q, state) for o,q,state in db.execute(
        "SELECT order_id,quoted_units,payment FROM orders WHERE tenant=? AND budget_id=?", key)}
    history = {}
    held = spent = count = 0
    for order, kind, delta, cost in db.execute(
            "SELECT order_id,kind,delta_held,delta_spent FROM ledger_events WHERE tenant=? AND budget_id=? ORDER BY seq", key):
        history.setdefault(order, []).append((kind,delta))
        held += delta
        spent += cost
        count += 1
        ok &= 0 <= held <= limit-spent and spent >= 0 and order in orders
    for order, (amount,state) in orders.items():
        reserve = [("RESERVE",amount)]
        if state == "REJECTED":
            reserve = []
        elif state in ("CANCELLED","PROVEN_UNPAID"):
            reserve.append(("RELEASE",-amount))
        elif state == "SETTLED":
            reserve.append(("CAPTURE",-amount))
        elif state != "RESERVED" and state not in OPEN:
            ok = False
        ok &= history.get(order,[]) == reserve
    ok &= held == row["held_units"] and row["spent_units"] == spent
    return dict(ok=ok, limit=limit, held=held, spent=spent, available=limit-held-spent,
                events=count, orders=len(orders), snapshot_held=row["held_units"],
                snapshot_spent=row["spent_units"])


def consistent(db):
    if not integrity.evidence_ok(db):
        return False
    if not db.execute("SELECT 1 FROM control WHERE id=1").fetchone() or not authority.valid_plans(db):
        return False
    if db.execute("PRAGMA foreign_key_check").fetchone():
        return False
    if db.execute("""SELECT 1 FROM orders o LEFT JOIN plans p USING(tenant,order_id)
        WHERE (payment IN ('RESERVED','REJECTED','CANCELLED')) != (nonce IS NULL)
        OR (payment IN ('SETTLED','PROVEN_UNPAID')) != (proof IS NOT NULL)
        OR (payment='SETTLED' AND proof!='PAID-'||nonce)
        OR (payment='PROVEN_UNPAID' AND proof!='VOID-'||nonce)
        OR amount!=quoted_units OR intent!=intent_digest OR (delivery='DELIVERED')!=(result_ref IS NOT NULL)
        LIMIT 1""").fetchone():
        return False
    return all(replay(db,t,b)["ok"] for t,b in db.execute("SELECT tenant,budget_id FROM budgets"))


class Engine(Payments):
    def __init__(self, path, tenant="local", *, recovery=False, fault=lambda point: None, checkpoint=lambda: None):
        self.fault, self.checkpoint = fault, checkpoint
        identifiers(tenant)
        self.path, self.tenant = Path(path).resolve(), tenant
        self.guard = Path(str(self.path)+".authority.sqlite")
        self.recovery = recovery
        self._session = local()
        self.fresh = False
        with self._transaction(initialize=True) as db:
            integrity.install(db)
            self.startup_ok = consistent(db)
            if not self.startup_ok:
                db.execute("UPDATE audit_state SET blocked=1,invalid=1")
            elif not integrity.clean(db):
                # An out-of-band edit must not silently rebase signed history.
                if db.execute("SELECT 1 FROM plans LIMIT 1").fetchone():
                    db.execute("UPDATE audit_state SET blocked=1")
                integrity.clear(db)
            self.instance = db.execute("SELECT instance FROM identity").fetchone()[0]
        if recovery:
            with self._transaction(True) as db:
                db.execute("UPDATE identity SET quarantined=1")
        if self.fresh and not recovery and not self.guard.exists():
            authority.provision(self)

    @contextmanager
    def session(self):
        """Reuse statement compilation for one synchronous call, never a transaction."""
        previous = getattr(self._session,"connection",None)
        db = sqlite3.connect(self.path,isolation_level=None,timeout=2.0)
        self._session.connection = db
        try:
            yield
        finally:
            self._session.connection = previous
            db.close()

    @contextmanager
    def _transaction(self, write=False, initialize=False):
        shared = getattr(self._session,"connection",None)
        db = shared if shared is not None and not shared.in_transaction else sqlite3.connect(
            self.path, isolation_level=None, timeout=2.0)
        baseline = db.total_changes
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise Error("JOURNAL_MODE")
            if initialize and db.execute("PRAGMA user_version").fetchone()[0] < 4:
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                self.fresh = version == 0
                for target in range(version+1, 5):
                    statement = ""
                    for line in Path(__file__).with_name(f"{target:03}.sql").read_text().splitlines(True):
                        if line.strip() in ("BEGIN IMMEDIATE;", "COMMIT;"):
                            continue
                        statement += line
                        if sqlite3.complete_statement(statement):
                            db.execute(statement)
                            if target == 4 and statement.strip().startswith("ALTER TABLE orders"):
                                self.fault("migration_v4")
                            statement = ""
                    if statement.strip() or db.execute("PRAGMA user_version").fetchone()[0] != target:
                        raise Error("MIGRATION_FAILED")
                db.commit()
            db.execute("BEGIN IMMEDIATE" if write or initialize else "BEGIN")
            if db.execute("PRAGMA user_version").fetchone()[0] != 4:
                raise Error("SCHEMA_VERSION")
            if write and not integrity.clean(db):
                raise Error("AUDIT_FAILED")
            yield db
            changed = write and db.total_changes>baseline
            if changed:
                if not integrity.verify(db):
                    raise Error("AUDIT_FAILED")
                integrity.clear(db)
                self.fault("incremental_checkpoint")
            db.commit()
            if changed:
                self.checkpoint()
        except sqlite3.OperationalError as exc:
            if getattr(exc,"sqlite_errorcode",0) & 255 in (5,6):
                raise Error("DB_BUSY") from exc
            raise
        finally:
            if db is shared:
                db.rollback()
            else:
                db.close()

    def create_budget(self,budget_id,limit_units):
        identifiers(budget_id)
        args = self.tenant,budget_id,units(limit_units)
        with self._transaction(True) as db:
            try:
                db.execute("INSERT INTO budgets(tenant,budget_id,limit_units) VALUES(?,?,?)",args)
                db.execute("INSERT INTO operations(tenant,budget_id,initial_limit) VALUES(?,?,?)",args)
            except sqlite3.IntegrityError as exc:
                raise Error("BUDGET_EXISTS") from exc
            return replay(db,self.tenant,budget_id)

    def block_payments(self):
        with self._transaction() as db:
            db.execute("UPDATE audit_state SET blocked=1 WHERE id=1")

    def _snapshot_audit(self,db,budget_id):
        report = replay(db,self.tenant,budget_id)
        internal = consistent(db) and integrity.clean(db)
        unresolved = [k for k, in db.execute("""SELECT order_id FROM orders WHERE tenant=? AND budget_id=?
            AND (payment IN ('AUTH_INTENT','SUBMITTING','UNKNOWN','PENDING') OR review=1
            OR (payment='SETTLED' AND delivery!='DELIVERED')) ORDER BY order_id""",(self.tenant,budget_id))]
        return report,internal,unresolved

    def audit(self,budget_id):
        with self._transaction() as db:
            report,internal,unresolved=self._snapshot_audit(db,budget_id)
        if not internal:
            self.block_payments()
        allowed = authority.permitted(self,full=True)
        return dict(report, ok=internal, internal_ledger_consistent=internal,
                    budget_consistent=bool(report["ok"]), external_reconciliation_status="UNAVAILABLE",
                    unmatched_charges=None, unmatched_amount_units=None, unresolved_orders=unresolved,
                    requires_review=True, reason_code=None if allowed else "RECOVERY_BLOCKED")

    def exposure(self, budget_id, now):
        """Read pending principal using the same time base as the executing adapter."""
        identifiers(budget_id)
        if type(now) is not int or now < 0:
            raise ValueError("INVALID_TIME")
        with self._transaction() as db:
            balance = db.execute("""SELECT held_units,spent_units,limit_units-held_units-spent_units
                FROM budgets WHERE tenant=? AND budget_id=?""",(self.tenant,budget_id)).fetchone()
            if not balance:
                raise Error("BUDGET_NOT_FOUND")
            rows = db.execute("""SELECT order_id,payment,delivery,quoted_units,started,review,reason
                FROM orders JOIN plans USING(tenant,order_id) WHERE tenant=? AND budget_id=?
                AND payment IN ('AUTH_INTENT','SUBMITTING','PENDING','UNKNOWN')
                ORDER BY started,order_id""",(self.tenant,budget_id))
            pending = [dict(row,age_seconds=max(0,now-row["started"])) for row in rows]
        return dict(held=balance[0],spent=balance[1],available=balance[2],pending=pending,
                    pending_units=sum(r["quoted_units"] for r in pending),
                    oldest_seconds=pending[0]["age_seconds"] if pending else None,
                    manual_count=sum(bool(r["review"]) for r in pending))

    def snapshot(self,budget_id):
        with self._transaction() as db:
            row = db.execute("""SELECT *,limit_units-held_units-spent_units AS available
                                FROM budgets WHERE tenant=? AND budget_id=?""",
                             (self.tenant,budget_id)).fetchone()
            if not row:
                raise Error("BUDGET_NOT_FOUND")
            return dict(row)

    def _lookup(self,db,key):
        identifiers(key)
        return db.execute("SELECT * FROM orders WHERE tenant=? AND order_id=?",
                          (self.tenant,key)).fetchone()

    def _result(self,db,key):
        row = self._lookup(db,key)
        if not row:
            raise Error("ORDER_NOT_FOUND")
        plan = self._plan(db,key)
        return view(dict(row), plan)

    def order(self,order_id):
        with self._transaction() as db:
            return self._result(db,order_id)

    def _event(self,db,key,budget,kind,delta):
        db.execute("""INSERT INTO ledger_events(tenant,order_id,budget_id,kind,delta_held)
                      VALUES(?,?,?,?,?)""",(self.tenant,key,budget,kind,delta))

    def prepare(self, *args, **kwargs):
        result = self._prepare(*args, **kwargs)
        if result["payment"] == "RESERVED":
            self.fault("reserved")
        return result

    def _prepare(self,order_id,budget_id,max_units,*,quoted_units=_OMITTED,payee="demo",
                request_digest="demo",service_id="video", route=None, reject_only=False):
        identifiers(order_id,budget_id,payee,request_digest,service_id)
        cap = units(max_units)
        amount = cap if quoted_units is _OMITTED else units(quoted_units)
        fields = [self.tenant,budget_id,"offline","mock-USDC",service_id,payee,request_digest,cap,amount]
        if route is not None:
            route = json.dumps(route,sort_keys=True)
            fields.append(route)
        digest = authority.digest(fields)
        with self._transaction(True) as db:
            old = self._lookup(db,order_id)
            if old:
                if old["intent_digest"] != digest:
                    raise Error("ORDER_CONFLICT")
                return self._result(db,order_id)
            if amount > cap:
                raise Error("OVER_CAP")
            if not db.execute("SELECT 1 FROM budgets WHERE tenant=? AND budget_id=?",
                              (self.tenant,budget_id)).fetchone():
                raise Error("BUDGET_NOT_FOUND")
            if reject_only and db.execute("""SELECT 1 FROM budgets WHERE tenant=? AND budget_id=?
                    AND limit_units-spent_units-held_units>=?""",(self.tenant,budget_id,amount)).fetchone():
                return None
            db.execute("""INSERT INTO orders(tenant,order_id,budget_id,intent_digest,max_units,quoted_units,payment,payee,service,request_hash,route)
                          VALUES(?,?,?,?,?,?,'NEW',?,?,?,?)""",
                       (self.tenant,order_id,budget_id,digest,cap,amount,payee,service_id,request_digest,route))
            won = db.execute("""UPDATE budgets SET held_units=held_units+?
                                WHERE tenant=? AND budget_id=? AND ?<=limit_units-spent_units-held_units""",
                             (amount,self.tenant,budget_id,amount)).rowcount
            state = "RESERVED" if won else "REJECTED"
            if db.execute("UPDATE orders SET payment=? WHERE tenant=? AND order_id=? AND payment='NEW'",
                          (state,self.tenant,order_id)).rowcount != 1:
                raise Error("INVALID_STATE")
            if won:
                self._event(db,order_id,budget_id,"RESERVE",amount)
            return self._result(db,order_id)

    def cancel(self,order_id):
        with self._transaction(True) as db:
            row = self._result(db,order_id)
            if db.execute("""UPDATE orders SET payment='CANCELLED'
                             WHERE tenant=? AND order_id=? AND payment='RESERVED'""",
                          (self.tenant,order_id)).rowcount:
                amount, budget = row["reserved_units"], row["budget_id"]
                if db.execute("""UPDATE budgets SET held_units=held_units-?
                                 WHERE tenant=? AND budget_id=? AND held_units>=?""",
                              (amount,self.tenant,budget,amount)).rowcount != 1:
                    raise Error("AUDIT_FAILED")
                self._event(db,order_id,budget,"RELEASE",-amount)
            return self._result(db,order_id)
