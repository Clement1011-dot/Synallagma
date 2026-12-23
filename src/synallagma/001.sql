BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS budgets(
 tenant TEXT NOT NULL, budget_id TEXT NOT NULL, limit_units INTEGER NOT NULL CHECK(limit_units>0),
 held_units INTEGER NOT NULL DEFAULT 0 CHECK(held_units>=0),
 spent_units INTEGER NOT NULL DEFAULT 0 CHECK(spent_units>=0),
 created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(tenant,budget_id), CHECK(held_units<=limit_units-spent_units)
) STRICT;
CREATE TABLE IF NOT EXISTS operations(
 tenant TEXT NOT NULL,budget_id TEXT NOT NULL,initial_limit INTEGER NOT NULL,
 created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(tenant,budget_id),
 FOREIGN KEY(tenant,budget_id) REFERENCES budgets
) STRICT;
CREATE TABLE IF NOT EXISTS orders(
 tenant TEXT NOT NULL,order_id TEXT NOT NULL,budget_id TEXT NOT NULL,
 intent_digest TEXT NOT NULL, max_units INTEGER NOT NULL CHECK(max_units>0),
 quoted_units INTEGER NOT NULL CHECK(quoted_units BETWEEN 1 AND max_units),
 payment TEXT NOT NULL CHECK(payment IN ('NEW','RESERVED','REJECTED','CANCELLED')),
 created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(tenant,order_id), UNIQUE(tenant,order_id,budget_id),
 FOREIGN KEY(tenant,budget_id) REFERENCES budgets
) STRICT;
CREATE TABLE IF NOT EXISTS ledger_events(
 seq INTEGER PRIMARY KEY,tenant TEXT NOT NULL,order_id TEXT NOT NULL,budget_id TEXT NOT NULL,
 kind TEXT NOT NULL,delta_held INTEGER NOT NULL,
 created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 CHECK((kind='RESERVE' AND delta_held>0) OR (kind='RELEASE' AND delta_held<0)),
 UNIQUE(tenant,order_id,kind),
 FOREIGN KEY(tenant,order_id,budget_id) REFERENCES orders(tenant,order_id,budget_id)
) STRICT;
CREATE TRIGGER IF NOT EXISTS immutable_update BEFORE UPDATE ON ledger_events
BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TRIGGER IF NOT EXISTS immutable_delete BEFORE DELETE ON ledger_events
BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
PRAGMA user_version=1;
COMMIT;
