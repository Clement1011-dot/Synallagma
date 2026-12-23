from tempfile import TemporaryDirectory
from pathlib import Path
from synallagma import Engine
from synallagma.simulator import Store, Signer, Transport, Clock, Observer

with TemporaryDirectory() as root:
    engine = Engine(Path(root) / "buyer.db")
    shop = Store(Path(root) / "shop.db")
    engine.create_budget("team", 1000)
    engine.prepare("weather", "team", 400)
    engine.execute_once("weather", Signer(shop), Transport(shop), Clock(shop))
    order = engine.reconcile("weather", Observer(shop))
    assert order["payment"] == "SETTLED" and shop.counts()["charges"] == 1
    print(order["payment"], engine.snapshot("team")["available"])
