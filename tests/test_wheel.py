"""Run with python -I after installing the wheel. Only temporary fixtures."""
import importlib.util
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing

import synallagma
from synallagma import Engine, Error
from synallagma.simulator import Clock, Merchant, Observer, Signer, Store, Transport

CTX = mp.get_context("spawn")

def purchase(engine, service, key="A", mode="normal", amount=600):
    engine.prepare(key, "team", amount)
    return engine.execute_once(key, Signer(service), Transport(service, mode), Clock(service))

def compete(root, key, gate):
    engine, service = Engine(root / "buyer.db"), Store(root / "shop.db")
    gate.wait(timeout=20)
    purchase(engine, service, key)

def crash(root):
    def stop(point):
        if point == "charged":
            os.kill(os.getpid(), signal.SIGKILL)
    purchase(Engine(root / "buyer.db"), Store(root / "shop.db", fault=stop))

class Wheel(unittest.TestCase):
    def setUp(self):
        self.assertTrue(Path(synallagma.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="agent demo 中文 ")))
        self.path = self.root / "buyer.db"
        self.engine = Engine(self.path)
        self.engine.create_budget("team", 1000)
        self.service = Store(self.root / "shop.db")

    def test_amounts(self):
        import json, configparser
        from unittest.mock import patch
        from synallagma import parse_major, decode_atomic
        def major(x):
            return parse_major(x, asset="USDC", decimals=6)
        self.assertEqual(major("0.001"), 1000)
        self.assertEqual(major("9223372036854.775807"), 2**63-1)
        self.assertEqual(decode_atomic("1000"), json.loads(json.dumps(1000)))
        cfg = configparser.ConfigParser()
        cfg.read_string("[demo]\nlimit=1000")
        with patch.dict(os.environ, DEMO_LIMIT="1000"):
            bad = [True, False, 1.0, None, 0, -1, 2**63, "1e3", "0.001",
                   cfg["demo"]["limit"], os.environ["DEMO_LIMIT"], json.loads('"1000"')]
        for x in bad:
            with self.assertRaises(ValueError):
                self.engine.create_budget("extra", x)
            with self.assertRaises(ValueError):
                self.engine.prepare("invalid", "team", x)
            with self.assertRaises(ValueError):
                self.engine.prepare("invalid", "team", 1, quoted_units=x)
        for x in ["01", "0", "1e2", "0.0000001", "9223372036854.775808", None, True]:
            with self.assertRaises(ValueError):
                major(x)
            with self.assertRaises(ValueError):
                decode_atomic(x)
        self.verify(0, 0, 0, 0)
        for path, table in [(self.path,"orders"),(self.path,"ledger_events"),(self.engine.guard,"claims")]:
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def verify(self, count=1, held=0, spent=600, captures=1):
        counters = self.service.counts()
        for name in ("calls", "authorizations", "sends", "charges"):
            self.assertEqual(counters[name], count)
        report = self.engine.audit("team")
        self.assertTrue(report["ok"])
        self.assertEqual((report["held"], report["spent"], report["available"]),
                         (held, spent, 1000-held-spent))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM ledger_events WHERE kind='CAPTURE'").fetchone()[0], captures)

    def recover(self, key="A", hidden=False):
        return self.engine.reconcile(key, Observer(self.service, hidden))

    def race(self, keys):
        gate = CTX.Barrier(len(keys))
        workers = [CTX.Process(target=compete, args=(self.root, key, gate)) for key in keys]
        try:
            for p in workers:
                p.start()
            for p in workers:
                p.join(30)
                self.assertEqual(p.exitcode, 0)
        finally:
            for p in workers:
                if p.is_alive():
                    p.kill()
                    p.join(5)

    def test_01_normal(self):
        purchase(self.engine, self.service)
        self.assertEqual(self.recover()["payment"], "SETTLED")
        self.verify()
        self.assertEqual(self.service.counts()["jobs"], 1)

    def test_02_repeat(self):
        for _ in range(100):
            purchase(self.engine, self.service)
        self.recover()
        self.verify()

    def test_03_same_order(self):
        self.race(["A"]*4)
        self.recover()
        self.verify()

    def test_04_shared(self):
        for key in ("A", "B"):
            purchase(self.engine, self.service, key, amount=500)
            self.recover(key)
        self.verify(2, 0, 1000, 2)

    def test_05_last_slot(self):
        self.race(["A", "B", "C", "D"])
        states = [self.recover(k)["payment"] for k in "ABCD"]
        self.assertEqual(sorted(states), ["REJECTED"]*3+["SETTLED"])
        self.verify()

    def test_06_limit(self):
        self.assertEqual(purchase(self.engine, self.service, amount=1001)["payment"], "REJECTED")
        self.verify(0, 0, 0, 0)

    def test_07_changed_intent(self):
        purchase(self.engine, self.service)
        for args in (dict(quoted_units=500), dict(service_id="other")):
            with self.assertRaisesRegex(Error, "ORDER_CONFLICT"):
                self.engine.prepare("A", "team", 600, **args)
        self.recover()
        self.verify()

    def test_08_disconnect(self):
        self.assertEqual(purchase(self.engine, self.service, mode="lost")["payment"], "UNKNOWN")
        self.verify(1,600,0,0)
        self.recover()
        self.verify()

    def test_09_unknown(self):
        purchase(self.engine,self.service,mode="lost")
        for _ in range(10):
            self.assertEqual(purchase(self.engine,self.service)["payment"],"UNKNOWN")
        self.verify(1,600,0,0)

    @unittest.skipUnless(hasattr(signal,"SIGKILL"), "POSIX")
    def test_10_kill(self):
        p = CTX.Process(target=crash, args=(self.root,))
        p.start()
        p.join(25)
        if p.is_alive():
            p.kill()
            p.join(5)
            self.fail("child timeout")
        self.assertEqual(p.exitcode, -signal.SIGKILL)
        self.engine = Engine(self.path)
        self.engine.confirm_executor_lost("A")
        self.assertEqual(self.recover()["payment"], "SETTLED")
        self.verify()

    def test_11_recovery_loop(self):
        purchase(self.engine, self.service, mode="lost")
        for _ in range(100):
            self.assertEqual(self.recover()["payment"], "SETTLED")
        self.verify()

    def test_12_undelivered(self):
        purchase(self.engine,self.service)
        row = self.recover()
        self.assertEqual((row["payment"],row["delivery"],row["action"]),("SETTLED","ACCEPTED","QUERY_JOB"))
        self.assertIn("A",self.engine.audit("team")["unresolved_orders"])
        self.verify()

    def test_13_delayed_proof(self):
        purchase(self.engine,self.service,mode="lost")
        self.assertEqual(self.recover(hidden=True)["payment"],"UNKNOWN")
        self.verify(1,600,0,0)
        self.recover()
        self.verify()

    def test_14_audit(self):
        self.test_01_normal()
        self.assertEqual(self.engine.audit("team")["external_reconciliation_status"],"UNAVAILABLE")

    def test_15_damage(self):
        self.test_01_normal()
        for operation in ("DELETE FROM ledger_events WHERE kind='CAPTURE'",
                          "UPDATE budgets SET spent_units=0"):
            with tempfile.TemporaryDirectory() as damaged:
                copy = Path(damaged)/"copy.db"
                shutil.copyfile(self.path,copy)
                with closing(sqlite3.connect(copy)) as db:
                    if operation.startswith("DELETE"):
                        with self.assertRaises(sqlite3.IntegrityError):
                            db.execute(operation)
                        db.rollback()
                        definition=db.execute("SELECT sql FROM sqlite_master WHERE name='immutable_delete'").fetchone()[0]
                        db.execute("DROP TRIGGER immutable_delete")
                    db.execute(operation)
                    if operation.startswith("DELETE"):
                        db.execute(definition)
                    db.commit()
                self.assertFalse(Engine(copy).audit("team")["ok"])
        self.verify()

    def test_16_restore(self):
        self.engine.prepare("A","team",600)
        backup = self.root/"before.db"
        shutil.copyfile(self.path, backup)
        self.test_01_normal()
        shutil.copyfile(backup,self.path)
        self.engine = Engine(self.path)
        with self.assertRaisesRegex(Error,"RECOVERY_BLOCKED"):
            purchase(self.engine,self.service)
        self.assertEqual(self.engine.audit("team")["reason_code"],"RECOVERY_BLOCKED")
        self.verify(1,600,0,0)

    def test_17_lock(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            t=time.monotonic()
            with self.assertRaisesRegex(Error,"DB_BUSY"):
                purchase(self.engine,self.service)
            self.assertLess(time.monotonic()-t,10)
        self.verify(0,0,0,0)
        self.test_01_normal()

if __name__=="__main__":
    unittest.main(verbosity=2)
