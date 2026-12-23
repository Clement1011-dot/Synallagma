ALTER TABLE orders ADD COLUMN route TEXT CHECK(route IS NULL OR json_valid(route));
CREATE TABLE bindings(
 tenant TEXT, order_id TEXT, request TEXT UNIQUE NOT NULL, wire_nonce TEXT UNIQUE NOT NULL,
 body TEXT NOT NULL CHECK(json_valid(body)), digest TEXT UNIQUE NOT NULL,
 PRIMARY KEY(tenant,order_id), FOREIGN KEY(tenant,order_id) REFERENCES plans
) STRICT;
CREATE TABLE dispatches(
 tenant TEXT, order_id TEXT, digest TEXT NOT NULL UNIQUE REFERENCES bindings(digest),
 attempted INTEGER NOT NULL DEFAULT 0 CHECK(attempted IN (0,1)), receipt TEXT, PRIMARY KEY(tenant,order_id), FOREIGN KEY(tenant,order_id) REFERENCES bindings
) STRICT;
CREATE TRIGGER immutable_binding BEFORE UPDATE ON bindings
BEGIN SELECT RAISE(ABORT,'IMMUTABLE_BINDING'); END;
CREATE TRIGGER retain_binding BEFORE DELETE ON bindings
BEGIN SELECT RAISE(ABORT,'IMMUTABLE_BINDING'); END;
PRAGMA user_version=4;
