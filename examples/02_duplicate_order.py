from pathlib import Path
from tempfile import TemporaryDirectory
from synallagma import Engine
from synallagma.adapters.x402 import OfflineX402

with TemporaryDirectory() as root:
    engine = Engine(Path(root) / "buyer.db")
    engine.create_budget("team", 10000)
    shop = OfflineX402(engine, price_units=1000)
    for _ in range(10):
        shop.purchase("report", "team", 1000)
    order = shop.recover("report")
    counts = shop.services.counts()
    assert counts["calls"] == counts["authorizations"] == counts["charges"] == counts["sends"] == 1
    assert order["payment"] == "SETTLED" and engine.snapshot("team")["spent_units"] == 1000
    print("10 calls, 1 simulated authorization, 1 charge")
