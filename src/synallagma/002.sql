ALTER TABLE ledger_events RENAME TO old_events;
ALTER TABLE orders RENAME TO old_orders;
DROP TRIGGER immutable_update;
DROP TRIGGER immutable_delete;
CREATE TABLE IF NOT EXISTS orders(
 tenant TEXT NOT NULL,order_id TEXT NOT NULL,budget_id TEXT NOT NULL,
 intent_digest TEXT NOT NULL, max_units INTEGER NOT NULL CHECK(max_units>0),
 quoted_units INTEGER NOT NULL CHECK(quoted_units BETWEEN 1 AND max_units),
 payment TEXT NOT NULL CHECK(payment IN ('NEW','RESERVED','REJECTED','CANCELLED','AUTH_INTENT','SUBMITTING','PENDING','UNKNOWN','SETTLED','PROVEN_UNPAID')),
 created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 delivery TEXT NOT NULL DEFAULT 'NOT_STARTED' CHECK(delivery IN ('NOT_STARTED','ACCEPTED','RUNNING','DELIVERED','FAILED','UNKNOWN')),
 result_ref TEXT, review INTEGER NOT NULL DEFAULT 0, recoveries INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(tenant,order_id), UNIQUE(tenant,order_id,budget_id),
 FOREIGN KEY(tenant,budget_id) REFERENCES budgets
) STRICT;
CREATE TABLE IF NOT EXISTS ledger_events(
 seq INTEGER PRIMARY KEY,tenant TEXT NOT NULL,order_id TEXT NOT NULL,budget_id TEXT NOT NULL,
 kind TEXT NOT NULL,delta_held INTEGER NOT NULL,
 created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 delta_spent INTEGER NOT NULL DEFAULT 0,
 CHECK(delta_spent=CASE WHEN kind='CAPTURE' THEN -delta_held ELSE 0 END),
 CHECK((kind='RESERVE' AND delta_held>0) OR (kind IN ('RELEASE','CAPTURE') AND delta_held<0)),
 UNIQUE(tenant,order_id,kind),
 FOREIGN KEY(tenant,order_id,budget_id) REFERENCES orders(tenant,order_id,budget_id)
) STRICT;
CREATE TRIGGER IF NOT EXISTS immutable_update BEFORE UPDATE ON ledger_events
BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TRIGGER IF NOT EXISTS immutable_delete BEFORE DELETE ON ledger_events
BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;

INSERT INTO orders(tenant,order_id,budget_id,intent_digest,max_units,quoted_units,payment,created) SELECT * FROM old_orders;
INSERT INTO ledger_events(seq,tenant,order_id,budget_id,kind,delta_held,created) SELECT * FROM old_events;
DROP TABLE old_events;
DROP TABLE old_orders;
CREATE UNIQUE INDEX terminal ON ledger_events(tenant,order_id) WHERE kind!='RESERVE';
CREATE TABLE plans(
 tenant TEXT, order_id TEXT, nonce TEXT NOT NULL UNIQUE, started INTEGER NOT NULL,
 amount INTEGER NOT NULL CHECK(amount>0), intent TEXT NOT NULL, proof TEXT UNIQUE,
 PRIMARY KEY(tenant,order_id), FOREIGN KEY(tenant,order_id) REFERENCES orders
) STRICT;
CREATE TABLE control(id INTEGER PRIMARY KEY CHECK(id=1), frozen INTEGER NOT NULL CHECK(frozen IN (0,1))) STRICT;
INSERT INTO control VALUES(1,0);
CREATE TRIGGER payment_guard BEFORE UPDATE OF payment ON orders WHEN NOT (
 OLD.payment=NEW.payment OR
 (OLD.payment='NEW' AND NEW.payment IN ('RESERVED','REJECTED')) OR
 (OLD.payment='RESERVED' AND NEW.payment IN ('AUTH_INTENT','CANCELLED')) OR
 (OLD.payment='AUTH_INTENT' AND NEW.payment IN ('SUBMITTING','UNKNOWN')) OR
 (OLD.payment IN ('SUBMITTING','UNKNOWN','PENDING') AND NEW.payment IN ('PENDING','UNKNOWN','SETTLED','PROVEN_UNPAID'))
) BEGIN SELECT RAISE(ABORT,'INVALID_TRANSITION'); END;
PRAGMA user_version=2;
