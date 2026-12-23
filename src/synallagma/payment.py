"""One-shot execution. Only the winning call stack can reach the signer."""
import json
from secrets import token_hex
from . import authority

OPEN = {"AUTH_INTENT", "SUBMITTING", "PENDING", "UNKNOWN"}


class Error(Exception):
    pass


def view(row, plan):
    state = row["payment"]
    amount = row["quoted_units"]
    action = "DONE"
    if state == "RESERVED":
        action = "WAIT"
    if state in OPEN:
        action = "MANUAL_REVIEW" if row["review"] else "QUERY_PAYMENT"
    if state == "SETTLED":
        action = {"FAILED": "MANUAL_REVIEW", "DELIVERED": "DONE"}.get(row["delivery"], "QUERY_JOB")
    if row["review"]:
        action = "MANUAL_REVIEW"
    reason = row.pop("reason")
    row.pop("request_hash")
    if state == "REJECTED":
        reason = "INSUFFICIENT_BUDGET"
    elif row["delivery"] == "FAILED" and reason != "EVIDENCE_CONFLICT":
        reason = "DELIVERY_FAILED"
    elif not reason and state in ("AUTH_INTENT","SUBMITTING"):
        reason = "AUTHORIZATION_UNCERTAIN"
    elif not reason and state == "UNKNOWN":
        reason = "PAYMENT_UNKNOWN"
    return dict(row, action=action, reserved_units=amount if state in OPEN | {"RESERVED"} else 0,
                spent_units=amount if state == "SETTLED" else 0,
                evidence_refs=[plan["proof"]] if plan and plan["proof"] else [],
                reason_code=reason or ("MANUAL_REVIEW" if action=="MANUAL_REVIEW" else None))


class Payments:
    def _plan(self, db, key):
        row = db.execute("SELECT * FROM plans WHERE tenant=? AND order_id=?", (self.tenant,key)).fetchone()
        return dict(row) if row else None

    def freeze(self, enabled=True):
        with self._transaction(True) as db:
            db.execute("UPDATE control SET frozen=?", (int(enabled),))

    def exceptions(self):
        with self._transaction() as db:
            return [self._result(db, k) for k, in db.execute(
                """SELECT order_id FROM orders WHERE tenant=? AND
                (payment IN ('AUTH_INTENT','SUBMITTING','UNKNOWN','PENDING') OR delivery='FAILED' OR review=1
                 OR (payment='SETTLED' AND delivery!='DELIVERED'))""",
                (self.tenant,))]

    def execute_once(self, key, signer, transport, clock):
        pair = self.tenant, key
        current = self.order(key)
        if current["payment"] != "RESERVED":
            return current
        if not authority.permitted(self):
            with self._transaction() as db:
                if not db.execute("SELECT 1 FROM control WHERE id=1").fetchone():
                    raise Error("AUDIT_FAILED")
            raise Error("RECOVERY_BLOCKED")
        now = clock.now()
        with self._transaction(True) as db:
            row = self._result(db,key)
            if row["payment"] != "RESERVED":
                return row
            if db.execute("SELECT frozen FROM control").fetchone()[0]:
                raise Error("FROZEN")
            if db.execute("""UPDATE orders SET payment='AUTH_INTENT'
                          WHERE tenant=? AND order_id=? AND payment='RESERVED'""",pair).rowcount != 1:
                raise Error("INVALID_STATE")
            raw = self._lookup(db,key)
            if raw["route"] and (signer is not transport or getattr(signer,"route",None)!=json.loads(raw["route"])):
                raise Error("ADAPTER_REQUIRED")
            owner = token_hex(32) if raw["route"] else None
            plan = authority.authorization(raw,now,owner=authority.digest(owner) if owner else None)
            db.execute("INSERT INTO plans VALUES(?,?,?,?,?,?,NULL,?)",
                       (*pair,plan.get("execution_id",plan.get("authorization_nonce")),now,row["quoted_units"],row["intent_digest"],json.dumps(plan)))
        self.fault("business")
        if not authority.permitted(self, plan):
            raise Error("RECOVERY_BLOCKED")
        self.fault("intent")
        failure = "AUTHORIZATION_UNCERTAIN"
        try:
            token = signer.sign(plan.copy(),owner) if owner else signer.sign(plan.copy())
            if authority.digest(token) != authority.digest(plan):
                raise Error("SIGNATURE_MISMATCH")
            with self._transaction(True) as db:
                if db.execute("""UPDATE orders SET payment='SUBMITTING'
                              WHERE tenant=? AND order_id=? AND payment='AUTH_INTENT'""",pair).rowcount != 1:
                    return self._result(db,key)
                if "route" in plan:
                    db.execute("""INSERT INTO dispatches(tenant,order_id,digest)
                        SELECT tenant,order_id,digest FROM bindings WHERE tenant=? AND order_id=?""",pair)
            self.fault("submitting")
            failure = "PAYMENT_UNKNOWN"
            transport.send(token)
            state = "PENDING"
        except AssertionError:
            raise
        except Exception:
            state = "UNKNOWN"
        with self._transaction(True) as db:
            db.execute("""UPDATE orders SET payment=?,reason=? WHERE tenant=? AND order_id=?
                          AND payment IN ('AUTH_INTENT','SUBMITTING')""",
                       (state,failure if state=="UNKNOWN" else None,*pair))
            return self._result(db,key)

    def confirm_executor_lost(self, key):
        """Only after the supervisor has confirmed exit. Never grants execution."""
        with self._transaction(True) as db:
            db.execute("""UPDATE orders SET payment='UNKNOWN',reason='EXECUTOR_LOST',review=1
                WHERE tenant=? AND order_id=? AND payment IN ('AUTH_INTENT','SUBMITTING')""",
                       (self.tenant,key))
            return self._result(db,key)

    def reconcile(self, key, observer):
        pair = self.tenant,key
        with self._transaction() as db:
            row = self._result(db,key)
            plan = self._plan(db,key)
        if row["route"] and getattr(observer,"route",None)!=json.loads(row["route"]):
            raise Error("ADAPTER_REQUIRED")
        if row["route"] and json.loads(row["route"]).get("evidence_required"):
            raise Error("DEDICATED_RECOVERY_REQUIRED")
        if not plan or row["payment"] == "PROVEN_UNPAID":
            return row
        with self._transaction(True) as db:
            db.execute("UPDATE orders SET recovery_queries=recovery_queries+1 WHERE tenant=? AND order_id=?",pair)
        try:
            evidence, job, now = observer.read(plan.copy())
        except AssertionError:
            raise
        except Exception as exc:
            if isinstance(exc,Error) and str(exc)=="EVIDENCE_CONFLICT":
                with self._transaction(True) as db:
                    db.execute("UPDATE control SET frozen=1")
                    db.execute("UPDATE orders SET review=1,reason='EVIDENCE_CONFLICT' WHERE tenant=? AND order_id=?",pair)
                raise
            with self._transaction(True) as db:
                db.execute("""UPDATE orders SET reason='PAYMENT_EVIDENCE_MISSING',review=1,
                            payment=CASE WHEN payment='AUTH_INTENT' OR
                        (payment='SUBMITTING' AND EXISTS(SELECT 1 FROM dispatches d
                         WHERE d.tenant=orders.tenant AND d.order_id=orders.order_id AND d.attempted=0)) THEN payment ELSE 'UNKNOWN' END
                            WHERE tenant=? AND order_id=? AND review=0
                            AND payment IN ('AUTH_INTENT','SUBMITTING','PENDING','UNKNOWN')""",pair)
            raise Error("QUERY_FAILED") from None
        with self._transaction(True) as db:
            row = self._result(db,key)
            state = row["payment"]
            paid = delivered = False
            if state in OPEN:
                if evidence:
                    verdict, nonce, amount, intent = evidence
                    if (type(amount) is not int or (nonce,amount,intent) !=
                            (plan["nonce"],plan["amount"],plan["intent"]) or verdict not in ("PAID","VOID")):
                        raise Error("BAD_EVIDENCE")
                    if verdict == "PAID" and state != "AUTH_INTENT":
                        self._finish(db,row,nonce)
                        paid = True
                if not paid:
                    # Observation cannot revoke an in-flight signer's continuation.
                    review = bool(evidence) or now-plan["started"] >= 86400
                    reason = ("AUTHORIZATION_UNCERTAIN" if evidence or state=="AUTH_INTENT"
                              else "PAYMENT_EVIDENCE_MISSING")
                    db.execute("""UPDATE orders SET payment=CASE WHEN payment='AUTH_INTENT' OR
                        (payment='SUBMITTING' AND EXISTS(SELECT 1 FROM dispatches d
                         WHERE d.tenant=orders.tenant AND d.order_id=orders.order_id AND d.attempted=0))
                        THEN payment ELSE 'UNKNOWN' END,review=max(review,?),
                        reason=CASE WHEN review=1 THEN reason ELSE ? END WHERE tenant=? AND order_id=?""",
                               (int(review),reason,*pair))
            if state == "SETTLED" and evidence and evidence[0] in ("PAID","VOID"):
                if evidence != ("PAID",plan["nonce"],plan["amount"],plan["intent"]):
                    db.execute("UPDATE control SET frozen=1")
                    db.execute("""UPDATE orders SET review=1,reason='EVIDENCE_CONFLICT'
                                WHERE tenant=? AND order_id=?""",pair)
            stages = ["NOT_STARTED","UNKNOWN","ACCEPTED","RUNNING","FAILED","DELIVERED"]
            delivery, ref = job if isinstance(job,tuple) and len(job)==2 else ("UNKNOWN",None)
            if row["delivery"] not in ("FAILED","DELIVERED"):
                if delivery == "UNSUPPORTED":
                    db.execute("""UPDATE orders SET review=1,reason='DELIVERY_UNRECOVERABLE'
                        WHERE tenant=? AND order_id=? AND reason IS NOT 'EVIDENCE_CONFLICT'""",pair)
                elif delivery in stages and stages.index(delivery)>stages.index(row["delivery"]):
                    delivered = delivery == "DELIVERED"
                    if not delivered or (type(ref) is str and ref):
                        db.execute("UPDATE orders SET delivery=?,result_ref=? WHERE tenant=? AND order_id=?",
                                   (delivery,ref if delivered else None,*pair))
                    else:
                        delivered = False
            db.execute("""UPDATE orders SET recoveries=recoveries+1,
                successful_recoveries=successful_recoveries+?,payment_recoveries=payment_recoveries+?,
                delivery_recoveries=delivery_recoveries+? WHERE tenant=? AND order_id=?""",
                       (int(paid or delivered),int(paid),int(delivered),*pair))
            return self._result(db,key)

    def _finish(self,db,row,nonce):
        pair = self.tenant,row["order_id"]
        amount = row["quoted_units"]
        db.execute("UPDATE plans SET proof=? WHERE tenant=? AND order_id=?",("PAID-"+nonce,*pair))
        self.fault("proof")
        db.execute("UPDATE orders SET payment='SETTLED',review=0,reason=NULL WHERE tenant=? AND order_id=?",pair)
        self.fault("terminal")
        if db.execute("""UPDATE budgets SET held_units=held_units-?,spent_units=spent_units+?
                      WHERE tenant=? AND budget_id=? AND held_units>=?""",
                      (amount,amount,self.tenant,row["budget_id"],amount)).rowcount != 1:
            raise Error("AUDIT_FAILED")
        self.fault("budget")
        db.execute("""INSERT INTO ledger_events(tenant,order_id,budget_id,kind,delta_held,delta_spent)
                      VALUES(?,?,?,?,?,?)""",(*pair,row["budget_id"],"CAPTURE",-amount,amount))
        self.fault("event")
