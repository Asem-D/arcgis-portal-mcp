# Security Review Checklist

Use this checklist for changes that add or modify authentication, network requests, URL handling, file access, permissions, or administrative operations. Complete it before merging or releasing.

## Review

- [ ] Identify untrusted inputs and trace each one to its final effect, including tool arguments, Portal/item data, configuration, and metadata.
- [ ] Trace every affected network path. Keep requests behind shared guarded methods; review any direct HTTP call added or changed.
- [ ] Check destination trust, URL parsing/normalization, redirects, credentials/tokens, and error/log output. Consider DNS/IP behavior where user-controlled destinations are involved.
- [ ] Check authorization and scope: credentials must stay bound to their intended Portal, and callers must not gain broader access through the change.
- [ ] Review the change against the original report/advisory or threat scenario. Record any issue that is not addressed and why.

## Regression tests and verification

- [ ] Add a regression test for each reported or newly discovered issue.
- [ ] Add negative tests for hostile inputs and assert rejection happens before the network or sensitive operation is reached.
- [ ] Cover relevant boundary cases, such as lookalike hosts/paths, encoded or malformed input, redirects, and unexpected metadata. Avoid live services in unit tests.
- [ ] Run the full test suite, lint the changed files, compile the package, and run `git diff --check`.
- [ ] If behavior depends on a real Portal/Server configuration, validate read-only workflows against staging and state clearly what remains unverified. Do not use destructive production operations as a security test.
- [ ] Review the final diff and confirm every finding maps to a fix and test. Do not treat passing tests alone as proof that the threat model is complete.

## Completion note

Before release, summarize the threat scenarios reviewed, tests/checks run, staging validation performed (if any), and known limitations. Keep confidential reports private and do not publish details without authorization.
