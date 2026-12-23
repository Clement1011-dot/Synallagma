from pathlib import Path
from tempfile import TemporaryDirectory
from synallagma import Engine
from synallagma.simulator import Store, Signer, Transport, Clock, Observer

with TemporaryDirectory() as root:
    engine = Engine(Path(root) / "buyer.db")
    shop = Store(Path(root) / "shop.db")
    engine.create_budget("team", 1000)
    for key, mode in [("paid", "normal"), ("pending", "pending")]:
        engine.prepare(key, "team", 400)
        engine.execute_once(key, Signer(shop), Transport(shop, mode), Clock(shop))
        engine.reconcile(key, Observer(shop))
        order = engine.order(key)
        print(key, order["payment"], order["delivery"], order["action"])
    report = engine.audit("team")
    assert report["ok"] and (report["spent"], report["held"]) == (400, 400)
    assert "pending" in report["unresolved_orders"]
    print({k: report[k] for k in ("ok", "spent", "held", "available", "unresolved_orders")})
