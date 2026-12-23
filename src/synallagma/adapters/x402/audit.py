"""Consistent local audit. Never contact a remote observer under these locks."""
from contextlib import closing
import json
import sqlite3
import time

from ... import authority
from .offline import PAYER,PAYEE,ASSET,ROUTE


def _history(db,e):
    if db.execute("SELECT * FROM owner").fetchall()!=[(str(e.path),e.instance)]:
        return 'AUTHORITY_OWNER'
    epoch=db.execute("SELECT fence FROM buyer.audit_state").fetchone()
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='seal'").fetchone():
        if db.execute("SELECT epoch FROM seal WHERE dirty=0").fetchall()!=[epoch]:
            return 'AUTHORITY_EPOCH'
    elif epoch!=('initial',):
        return 'AUTHORITY_EPOCH'
    if not authority._matches(db) or db.execute("SELECT 1 FROM buyer.unlicensed LIMIT 1").fetchone():
        return 'AUTHORITY_HISTORY'
    if db.execute("""SELECT 1 FROM buyer.bindings b LEFT JOIN claims c ON c.request=b.request
        LEFT JOIN claims f ON f.request='final:'||b.request
        WHERE c.digest IS NULL OR f.digest IS NOT b.digest LIMIT 1""").fetchone():
        return 'AUTHORITY_HISTORY'
    if db.execute("SELECT 1 FROM signer.sqlite_master WHERE name='signer_status'").fetchone():
        if db.execute("SELECT dirty FROM signer.signer_status").fetchall()!=[(0,)]:
            return 'SIGNER_HISTORY'
    if db.execute("""SELECT 1 FROM signer.calls c LEFT JOIN buyer.bindings b ON b.request=c.request
        WHERE b.wire_nonce IS NOT c.nonce OR b.request IS NULL LIMIT 1""").fetchone():
        return 'SIGNER_HISTORY'
    if db.execute("SELECT 1 FROM signer.calls GROUP BY request HAVING count(*)>1 LIMIT 1").fetchone():
        return 'SIGNER_HISTORY'
    if db.execute("""SELECT 1 FROM signer.signed s LEFT JOIN buyer.bindings b ON b.request=s.request
        LEFT JOIN signer.calls c ON c.request=s.request
        WHERE c.nonce IS NOT s.nonce OR b.digest IS NOT s.digest OR b.request IS NULL LIMIT 1""").fetchone():
        return 'SIGNER_HISTORY'
    if db.execute("""SELECT 1 FROM buyer.dispatches JOIN buyer.bindings USING(tenant,order_id)
        LEFT JOIN signer.signed USING(request) WHERE signed.request IS NULL LIMIT 1""").fetchone():
        return 'SIGNER_HISTORY'


def _payments(db,e,budget,report):
    facts=db.execute("""SELECT c.*,b.order_id,o.quoted_units,o.payment,d.attempted
        FROM proof.charges c LEFT JOIN buyer.bindings b ON b.wire_nonce=c.nonce
        LEFT JOIN buyer.orders o USING(tenant,order_id)
        LEFT JOIN buyer.dispatches d USING(tenant,order_id)""")
    mismatch=False
    amounts=[]
    for nonce,payer,to,amount,asset,network,key,q,state,attempted in facts:
        bad=key is None or not attempted or (payer,to,amount,asset,network)!=(PAYER,PAYEE,q,ASSET,ROUTE['network'])
        mismatch |= bad
        if bad or state!='SETTLED':
            amounts.append(amount)
    missing=db.execute("""SELECT 1 FROM buyer.bindings b JOIN buyer.orders USING(tenant,order_id)
        LEFT JOIN proof.charges c ON c.nonce=b.wire_nonce WHERE payment='SETTLED' AND c.nonce IS NULL LIMIT 1""").fetchone()
    duplicate=db.execute("SELECT 1 FROM proof.charges GROUP BY nonce HAVING count(*)>1 LIMIT 1").fetchone()
    report.update(unmatched_charges=len(amounts),unmatched_amount_units=sum(amounts))
    if mismatch or missing or duplicate:
        return 'CONFLICT','PAYMENT_CONFLICT'
    if db.execute("""SELECT 1 FROM buyer.orders WHERE tenant=? AND budget_id=? AND
        (route IS NULL OR route!=?)""",(e.tenant,budget,json.dumps(ROUTE,sort_keys=True))).fetchone():
        report.update(unmatched_charges=None,unmatched_amount_units=None)
        return 'INCONCLUSIVE','CHANNEL_SCOPE'
    if db.execute("""SELECT 1 FROM buyer.orders WHERE payment IN ('RESERVED','AUTH_INTENT','SUBMITTING','PENDING')
                      LIMIT 1""").fetchone():
        return 'IN_FLIGHT','EXECUTION_UNRESOLVED'
    if amounts or report['unresolved_orders']:
        return 'INCONCLUSIVE','UNRESOLVED'
    return 'CONSISTENT',None


def audit(adapter,budget):
    e=adapter.engine
    report=dict(ok=False,audit_passed=False,internal_ledger_consistent=None,budget_consistent=None,
                audit_status='INCONCLUSIVE',external_reconciliation_status='UNAVAILABLE',
                reason_code='EXTERNAL_UNAVAILABLE',requires_review=True,unmatched_charges=None,
                unmatched_amount_units=None,unresolved_orders=None,covered_seq=None)
    try:
        with closing(sqlite3.connect(e.guard.as_uri()+'?mode=rw',uri=True,timeout=2)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            for name,path,mode in [('buyer',e.path,'rw'),('signer',adapter.services.path('signer'),'ro'),
                                   ('proof',adapter.services.path('proof'),'ro')]:
                db.execute(f"ATTACH DATABASE ? AS {name}",(path.as_uri()+'?mode='+mode,))
            for name in ('main','buyer','signer','proof'):
                db.execute(f'PRAGMA {name}.synchronous=FULL')
                if db.execute(f'PRAGMA {name}.journal_mode').fetchone()[0]!='delete':
                    return report
            db.execute('BEGIN IMMEDIATE')
            # All local files are pinned. Do not use external service callbacks here.
            db.execute('SELECT 1 FROM signer.calls LIMIT 1').fetchone()
            db.execute('SELECT 1 FROM proof.charges LIMIT 1').fetchone()
            e.fault('audit_snapshot')
            with e._transaction() as buyer:
                try:
                    ledger,internal,unresolved=e._snapshot_audit(buyer,budget)
                except (ValueError,TypeError,AttributeError,KeyError):
                    # Invalid historical JSON or malformed typed data is not a transient outage.
                    ledger,internal,unresolved={'ok':False},False,None
            report.update(ledger,ok=internal,internal_ledger_consistent=internal,
                          budget_consistent=ledger['ok'],unresolved_orders=unresolved)
            seq=db.execute("""SELECT coalesce(max(seq),0) FROM buyer.ledger_events
                              WHERE tenant=? AND budget_id=?""",(e.tenant,budget)).fetchone()[0]
            reason=_history(db,e) if internal else 'AUDIT_FAILED'
            if not internal:
                status,reason='CORRUPTED','AUDIT_FAILED'
            elif reason:
                status='CONFLICT'
            else:
                status,reason=_payments(db,e,budget,report)
            if status in ('CORRUPTED','CONFLICT'):
                db.execute("UPDATE buyer.audit_state SET blocked=1")
                db.execute("INSERT OR IGNORE INTO buyer.stop_reason VALUES(1,?)",(reason,))
            stopped=db.execute("""SELECT blocked OR frozen OR quarantined FROM buyer.audit_state,
                               buyer.control,buyer.identity""").fetchone()
            if status=='CONSISTENT' and (not stopped or stopped[0] or e.recovery):
                status,reason='INCONCLUSIVE','RECOVERY_BLOCKED'
            external=('CONFLICT' if status in ('CORRUPTED','CONFLICT') else
                      'UNAVAILABLE' if reason=='CHANNEL_SCOPE' else
                      'COMPLETE' if status=='CONSISTENT' else 'INCOMPLETE')
            db.execute('INSERT OR REPLACE INTO buyer.audit_log VALUES(?,?,?,?,?,?)',
                       (e.tenant,budget,int(time.time()),seq,status,reason))
            db.commit()
            report.update(audit_passed=status=="CONSISTENT",audit_status=status,covered_seq=seq,reason_code=reason,
                          requires_review=status!='CONSISTENT',external_reconciliation_status=external)
    except sqlite3.Error as exc:
        report.update(ok=False,reason_code='AUDIT_BUSY' if getattr(exc,'sqlite_errorcode',0)&255 in (5,6)
                      else 'EXTERNAL_UNAVAILABLE',audit_status='INCONCLUSIVE')
    return report
