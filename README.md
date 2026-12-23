# Synallagma

An experimental Python engine for reliable AI agent transactions, spending control, and crash recovery.

What if a merchant charges an agent and the receipt never arrives? Retrying with a new order can pay twice. Synallagma keeps the money on hold and lets a restarted agent check the original order against an independent simulated merchant.

**Offline example only.** No wallet, API key or live payment service is required. This alpha has no production payment endpoint or cross-machine spending guarantee.

## Try the lost-receipt demo

From the checkout root, use a POSIX shell, Python 3.12 and SQLite 3.37 or later. Installation may download build tools.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python -I examples/00_recovery.py
```

The first process loses the receipt. The second reopens the same databases and deliberately resubmits the same order to test duplicate protection.

| Stage | Held | Spent | Available |
|---|---:|---:|---:|
| Budget created | 0 | 0 | 1,000 |
| Receipt lost, payment UNKNOWN | 400 | 0 | 600 |
| Same order resubmitted | 400 | 0 | 600 |
| Evidence recovered, payment SETTLED | 0 | 400 | 600 |

**Check the independent counters.** The demo asserts one simulated authorization, one paid send, one merchant charge and one task across both processes. The restart adds zero sends. The buyer's ledger records 400 spent and 600 available. Delivery is still ACCEPTED, so follow the existing task.

## Run the checks

The distribution is `synallagma-preview` 0.1.0a3. Import `synallagma`. The core uses only the Python standard library. For offline installation, set `PIP_NO_INDEX=1` and point `PIP_FIND_LINKS` at a local directory of compatible build wheels.

```sh
.venv/bin/python -I examples/01_quickstart.py
.venv/bin/python -I examples/03_shared_budget.py
.venv/bin/python -I examples/05_audit.py
.venv/bin/python -I tests/test_preview.py
.venv/bin/python -I tests/test_wheel.py
```

The tests use disposable data. On POSIX the second suite kills a temporary child process to test crash recovery.

## Optional x402 examples

The extra installs the x402 SDK and native dependencies. Both examples use an in-process HTTP mock. Neither contacts a facilitator.

```sh
.venv/bin/python -m pip install '.[x402]'
.venv/bin/python -I examples/02_duplicate_order.py
.venv/bin/python -I examples/04_payment_recovery.py
```

## Using the ledger

Keep the tenant, budget and order key stable for each purchase. UNKNOWN means preserve the hold and investigate the original order. Never treat a timeout as permission to buy again.

Amounts in `*_units` fields must be positive integers up to 2**63 − 1. Convert decimal text explicitly. The atomic decoder accepts canonical positive integer strings.

```python
from synallagma import parse_major, decode_atomic
assert parse_major("0.001", asset="USDC", decimals=6) == 1000
assert decode_atomic("1000") == 1000
```

## Limits and evidence

Use one trusted host and keep related SQLite files together. Rolling back all independent stores can defeat duplicate protection. A local audit cannot prove that every external charge was recorded.

The [testnet incidents](docs/incidents.md) came from a separate research build. The [comparison](docs/comparison.md) explains which faults a few ordinary pytest assertions could also detect. Neither establishes production safety.

See the [order guide](docs/guide.md), [FAQ](docs/FAQ.md) and [security policy](SECURITY.md).

## Uninstall

```sh
.venv/bin/python -m pip uninstall -y synallagma-preview
```

This leaves optional dependencies and any persistent data in place.

## Authorship and license

Shuhan Xiao initiated and designed Synallagma and directed its development with assistance from ChatGPT and Codex.

Copyright 2026 Shuhan Xiao. Licensed under the [Apache License 2.0](LICENSE). Third-party dependencies retain their own licenses.
