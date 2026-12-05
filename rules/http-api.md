# Rule pack: HTTP API

For services exposing an HTTP API.

- Strict request validation per the contract: required fields, types, `null`, unknown fields
  (policy decided in `arch`), size limits (body size, number of items, string lengths).
- Errors map centrally to status codes and a stable error body. Responses never contain
  tracebacks, exception text, SQL or driver messages.
- Required configuration (DB URL, credentials) is read without fallback defaults and fails fast
  when missing; no hardcoded credentials outside clearly marked local-dev files.
- Database access only with bound parameters; no SQL built from input with string formatting.


## Required tests

- Every endpoint's status codes and bodies match the contract, including error bodies.
- Malformed JSON, wrong types, `null`, missing and unknown fields, size limits.
