from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from synallagma import Engine

with TemporaryDirectory() as root:
    path = Path(root) / "buyer.db"
    ledger = Engine(path)
    ledger.create_budget("team", 1000)
    ready = Barrier(2, timeout=10)

    def reserve(agent):
        client = Engine(path)
        ready.wait()
        return client.prepare(agent, "team", 600)["payment"]

    with ThreadPoolExecutor(2) as workers:
        states = sorted(workers.map(reserve, ["agent-a", "agent-b"]))
    assert states == ["REJECTED", "RESERVED"]
    assert ledger.snapshot("team")["available"] == 400
    print(*states, "available=400")
