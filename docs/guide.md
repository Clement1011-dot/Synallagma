# Reading an order

Choose one budget identifier for agents sharing a spending limit. Use an integer number of units and a stable identifier per business intent. Keep the quoted amount, recipient and intent unchanged on repeated calls.

1. Create a budget once. Prepare the order before execution.
2. Inspect the payment state. A reservation reduces available units. A settled payment moves units from held to spent.
3. After a lost response, reopen the original paths. Query evidence without calling the purchase endpoint again.
4. Check delivery separately. Missing delivery can require follow-up even after settlement.
5. Compare held and spent with the event replay. Review unresolved orders individually.

Examples use disposable directories. The migration smoke test runs with `python tests/test_preview.py` after installation.
