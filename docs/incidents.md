# Three outcomes from a testnet investigation

These are redacted historical observations from a separate Base Sepolia research build. The offline package reproduces failure patterns with simulated services. It does not reproduce public settlement. The two unresolved orders remain unresolved in this account of the experiment.

| Case | Evidence available at the time | Accounting decision |
|---|---|---|
| Signed, no recorded send | One signer completion. No committed send attempt. The original exception was lost. | Keep 1,000 units held. The exact cause remains unknown. |
| Verified, settlement uncertain | The facilitator's parsed settlement flag was false. No usable transaction identifier was retained. The local merchant returned HTTP 409. | Keep another 1,000 units held. Missing evidence cannot establish nonpayment. |
| Delivered, receipt later verified | The facilitator reported success. Independent verification was incomplete at first. Later checks matched the original authorization, transfer and finalized block. | Capture 1,000 units once. No further authorization or paid request was recorded. |

Across the three orders the allocation was 3,000 units, with 2,000 held, 1,000 spent and zero available. The third charge is already in the spent total.

## What the last case taught us

The original recovery command continued scanning after capture. A follow-up returned INCOMPLETE even though the ledger contained one capture. A later isolated regression separated the local capture result from the status of a new scan. That test did not modify the original order.

The original recovery relied on a single public RPC source. A matched order does not establish account-wide reconciliation. Public wallet addresses, raw receipts, signatures and transaction identifiers are omitted.
