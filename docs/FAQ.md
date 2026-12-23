# First use FAQ

**What should I try first?** Run example 00 to see a lost receipt. Start with 01 if you only want a normal purchase. Use 02 and 04 for the optional protocol simulation.

**Which name do I import?** The distribution name is synallagma-preview. In Python use synallagma. Install the local checkout. Do not install a similarly named package from an index.

**Why did the command fail before starting?** Check that your Python executable exists and includes venv and SQLite 3.37 or later. Run the README commands from the checkout root. Use the virtual environment's interpreter. An error mentioning x402 or httpx usually means the extra is missing. The core examples work without it.

**How do I get the optional extra?** Follow the optional protocol section in the README. Offline installation needs a wheel cache containing the extra and its dependencies. The dependencies include native packages. A cache for a different Python or CPU can fail. The examples themselves need no network.

**What is one unit?** Use positive integers in the smallest unit of your simulated asset. In this demo 400 means 400 units. Strings are rejected. Convert decimal text explicitly with parse_major. Omit quoted_units to use the cap. Explicit None is invalid.

**May I retry UNKNOWN?** Do not submit a fresh order. Reopen the same paths and query the same business key. If evidence cannot be verified, leave the amount held. Example 00 deliberately exercises a repeated call in a simulation. A new ID describes a different purchase.

**How do I verify a single charge?** Compare the service's calls, authorizations, sends, charges and jobs before and after recovery. Check spent, held and available against the ledger. The installed tests also count CAPTURE rows. An internal audit alone cannot prove what happened outside the process.

**Why is a settled order unresolved?** Payment and fulfillment progress independently. Example 05 leaves the paid task ACCEPTED. QUERY_JOB means check the job without another purchase. FAILED delivery needs service follow-up, not another charge.

**What does DB_BUSY mean?** Another writer held a lock. Inspect the original order after the writer finishes. Never assume a timeout means no payment. ORDER_CONFLICT means the same ID has different terms. RECOVERY_BLOCKED means stop execution and preserve the ledger and authorization store for investigation.

**Can I copy a database to get another budget?** A separate deployment cannot enforce a global cap. Share the same path, tenant and budget. Never reset the authorization store or restore a partial snapshot to resume purchasing.

**Does this require an SDK account?** No. The core uses Python and SQLite. The optional SDK simulation sends no live request. Neither path is a production wallet, payment service or full external reconciliation system.
