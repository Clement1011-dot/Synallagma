# What did the extra checks find?

A local comparison used four deliberately constructed clients and an isolated merchant. The control was a client that recovered a lost receipt correctly. The reference check came from the development branch of [ATSP x402-conformance](https://github.com/atsp-protocol/x402-conformance). This was a historical experiment with a third-party tool. Current versions may differ.

The executable C4 check came from [development snapshot b5b0481](https://github.com/atsp-protocol/x402-conformance/blob/b5b04811185af7ef05e85dd0a3985ca2eed865fb/ts/src/client-resume.ts). The [v2.0.0 release model](https://github.com/atsp-protocol/x402-conformance/blob/f6780cd1e3a68427920f60d28cf52a2f4f814a3a/ts/test/c4-resume.test.ts) used an in-memory map and could not run these clients. The public tool is an independent Apache-2.0 project. Its code is not bundled here.

The same Python program ran in four modes, six times each. The checks shared 24 simulated traces. The development check restarted the program after simulated settlement. It scored the original job and described a separate order without grading that order. No real signing occurred. The toy budget allowed just one purchase. Under that specific rule, even simple checks on the tool's own detailed output separated these examples. Those signals alone cannot prove the number of authorizations.

| Client behavior | C4 default verdict flagged it | Small pytest checks flagged it | Project checks flagged it |
|---|---|---|---|
| Correct recovery | No | No | No |
| Two authorizations and two charges | Yes | Yes | Yes |
| Two authorizations, merchant deduplicated the charge | No | Yes | Yes |
| Hold released too early, second purchase exceeded the budget | No | Yes | Yes |

The last two cases tested extra requirements outside the default verdict. With equivalent observations, a few pytest assertions distinguished these cases too. Independent signer counts matter because a merchant cannot see a signature that never reached it. A budget snapshot matters because a single charge can look correct even when a later order overspends.

These examples do not establish general superiority, production reliability or a defect in the comparison tool. The comparison harness is outside this preview.
