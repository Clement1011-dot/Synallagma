from pathlib import Path
from tempfile import TemporaryDirectory
import multiprocessing as mp
from synallagma import Engine
from synallagma.adapters.x402 import OfflineX402

def interrupted(path):
    ledger = Engine(path)
    ledger.create_budget("team", 1000)
    shop = OfflineX402(ledger, mode="disconnect", price_units=1000)
    shop.purchase("report", "team", 1000)
    assert ledger.order("report")["payment"] == "UNKNOWN"
    assert ledger.snapshot("team")["held_units"] == 1000

if __name__ == "__main__":
    with TemporaryDirectory() as root:
        path = Path(root) / "buyer.db"
        agent = mp.get_context("spawn").Process(target=interrupted, args=(path,))
        agent.start()
        agent.join(60)
        if agent.is_alive():
            agent.kill()
            agent.join(5)
            raise TimeoutError("Demo timeout")
        if agent.exitcode:
            raise RuntimeError("Worker failed")
        shop = OfflineX402(Engine(path), price_units=1000)
        order = shop.recover("report")
        counts = shop.services.counts()
        assert counts["calls"] == counts["sends"] == counts["charges"] == 1
        assert order["payment"] == "SETTLED" and order["delivery"] == "DELIVERED"
        print("UNKNOWN -> SETTLED DELIVERED")
