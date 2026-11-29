# Credential handling

Each installation supplies its own OPENAI_API_KEY when opting into OpenAI. Never commit real credentials, include them in published HTML, or share raw secret scan reports. Static Pages visitors do not trigger inference. Feature CI does not require OpenAI credentials.

Audit a full local clone with Gitleaks: `gitleaks git --redact --log-opts="--all" .`. Revoke any exposed credential at its provider before considering history cleanup. A clean scan cannot prove absence of every secret or cover deleted or inaccessible refs.

## Reviewed historical false positive

The generic-api-key finding in commit 544e236fd63f2353d4e323b6516d1b737f2f7081, tests/test_acquisition_observability.py line 24, is a synthetic redaction test URL using a reserved example domain and an API-key query parameter. Its use is limited to mocked payloads and exceptions; network access is prohibited by the test fixture. The ignore entry is scoped to the exact historical fingerprint, not a path-wide or rule-wide exception. New findings must still fail CI.
