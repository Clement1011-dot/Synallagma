import sqlite3
import unittest
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from synallagma import Engine

class Preview(unittest.TestCase):
    def test_migrate(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "buyer.db"
            db = sqlite3.connect(path)
            try:
                db.executescript(files("synallagma").joinpath("001.sql").read_text())
                db.executescript("""
                    INSERT INTO budgets VALUES('local','team',100,40,0,'old');
                    INSERT INTO operations VALUES('local','team',100,'old');
                    INSERT INTO orders VALUES('local','A','team','digest',40,40,'RESERVED','old');
                    INSERT INTO ledger_events(seq,tenant,order_id,budget_id,kind,delta_held,created)
                        VALUES(9,'local','A','team','RESERVE',40,'old');
                """)
            finally:
                db.close()
            ledger = Engine(path)
            self.assertEqual(ledger.order("A")["reserved_units"], 40)
            self.assertTrue(ledger.audit("team")["ok"])
            with ledger._transaction() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)

if __name__ == "__main__":
    unittest.main()
