# Cursor posting response compatibility

Scope: `PostingFbsList` and `PostingFboList` through `seller_read` only.

- Existing root-level `postings`, `has_next`, and `cursor` responses remain supported.
- A wrapper must contain only `result`, whose value is one object containing the same required business fields. Mixed root/wrapped fields and nested `result` are rejected; there is no fallback between layers.
- The selected object is checked for structured Seller errors and explicit failed `ok` / `isError` signals before the existing schema validation and positive-field privacy projection. Structured errors retain sanitized categories; no server text is returned.
- Operation allowlists, metadata approval, request validation, one-call/no-retry behavior, and output shape are unchanged.

Synthetic regressions added to `test_cursor_reads.py` cover both operations, empty and nonempty pages, projection parity, native line identity, malformed/incomplete/mixed/nested wrappers, error categories, request count, and the original four-operation whitelist.

Tests have not been executed in this worker (no shell). The supervisor must run the regression suite under Python 3.12. No real credentials, network requests, or platform validation were used.
