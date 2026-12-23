# Security policy

Synallagma is an experimental offline example. Use synthetic data in a private local directory. Never supply wallet credentials, real payment headers or live databases. There is no supported production payment path.

Keep the ledger and authorization stores at stable paths on one trusted host. SQLite locking and local file integrity are part of the trust model. Restoring only some files can block recovery. Rolling back every store can defeat duplicate protection. Preserve unresolved holds and stop new work if records disagree.

## Reporting a vulnerability

If the repository's **Security → Advisories** page offers **Report a vulnerability**, use that private form. Availability depends on the repository settings. If the form is absent, do not post sensitive details in issues, pull requests or discussions. If you already have a private channel to the maintainer, use it to request a secure reporting route.

Provide a minimal synthetic reproducer, package and Python versions, platform, expected behavior and impact. Omit credentials, signatures, payment headers, private paths, databases and raw logs. Public issues are for non-sensitive offline examples only.
