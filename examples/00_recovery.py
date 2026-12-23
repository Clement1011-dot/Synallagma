"""A separate worker loses the receipt. A new worker checks the same order."""
import multiprocessing as mp
from pathlib import Path
from tempfile import TemporaryDirectory
from synallagma import Engine
from synallagma.simulator import Clock, Observer, Signer, Store, Transport

ORDER = "weather"

class CountingObserver(Observer):
    reads = 0

    def read(self, plan):
        self.reads += 1
        return super().read(plan)

def worker(root, restart):
    ledger = Engine(root / "buyer.db")
    service = Store(root / "service.db")
    if not restart:
        ledger.create_budget("team", 1000)
        print("Budget:", ledger.snapshot("team")["available"], flush=True)
    else:
        print("Agent restarted. Resubmitting the original order.", flush=True)
    before = service.counts()
    ledger.prepare(ORDER, "team", 400)
    order = ledger.execute_once(ORDER, Signer(service), Transport(service, "lost"), Clock(service))
    counts = service.counts()
    assert order["payment"] == "UNKNOWN" and counts["charges"] == 1
    if not restart:
        print("Charged, then disconnected:", order["payment"], "held:", order["reserved_units"])
        return
    assert counts == before
    print("Duplicate blocked. New sends:", counts["sends"] - before["sends"])
    observer = CountingObserver(service)
    order = ledger.reconcile(ORDER, observer)
    report = ledger.audit("team")
    assert report["ok"] and report["events"] == 2 and report["spent"] == 400
    assert order["payment"] == "SETTLED" and order["recoveries"] == observer.reads == 1
    assert service.counts() == before and all(counts[k] == 1 for k in ("authorizations","sends","charges","jobs"))
    print("Recovered:", order["payment"], "| delivery:", order["delivery"])
    print("Authorizations:", counts["authorizations"], "| sends:", counts["sends"],
          "| charges:", counts["charges"], "| tasks:", counts["jobs"], "| recovery reads:", observer.reads)
    print("Budget:", report["limit"], "| spent:", report["spent"],
          "| held:", report["held"], "| available:", report["available"])

if __name__ == "__main__":
    ctx = mp.get_context("spawn")
    with TemporaryDirectory() as folder:
        for restart in (False, True):
            process = ctx.Process(target=worker, args=(Path(folder), restart))
            process.start()
            process.join(20)
            if process.is_alive():
                process.kill()
                process.join(5)
                raise TimeoutError("Demo worker did not exit")
            if process.exitcode:
                raise RuntimeError("Demo failed")
