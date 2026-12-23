CREATE TABLE identity(id INTEGER PRIMARY KEY CHECK(id=1), instance TEXT NOT NULL, quarantined INTEGER NOT NULL DEFAULT 0 CHECK(quarantined IN (0,1))) STRICT;
INSERT INTO identity(id,instance) VALUES(1,lower(hex(randomblob(16))));
ALTER TABLE orders ADD COLUMN payee TEXT;
ALTER TABLE orders ADD COLUMN service TEXT;
ALTER TABLE orders ADD COLUMN request_hash TEXT;
ALTER TABLE orders ADD COLUMN reason TEXT;
ALTER TABLE orders ADD COLUMN successful_recoveries INTEGER NOT NULL DEFAULT 0;
ALTER TABLE orders ADD COLUMN payment_recoveries INTEGER NOT NULL DEFAULT 0;
ALTER TABLE orders ADD COLUMN delivery_recoveries INTEGER NOT NULL DEFAULT 0;
ALTER TABLE orders ADD COLUMN recovery_queries INTEGER NOT NULL DEFAULT 0;
UPDATE orders SET recovery_queries=recoveries;
ALTER TABLE plans ADD COLUMN authorization TEXT;
CREATE UNIQUE INDEX signer_key ON plans(json_extract(authorization,'$.signer_request_id'));
CREATE TRIGGER no_auto_release BEFORE UPDATE OF payment ON orders
WHEN NEW.payment='PROVEN_UNPAID' AND OLD.payment!=NEW.payment
BEGIN SELECT RAISE(ABORT,'UNVERIFIED_RELEASE'); END;
PRAGMA user_version=3;
