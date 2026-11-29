# Credential handling

Each installation supplies its own OPENAI_API_KEY when opting into OpenAI. Never commit real credentials, include them in published HTML, or share raw secret scan reports. Static Pages visitors do not trigger inference. Feature CI does not require OpenAI credentials.

Audit a full local clone with Gitleaks: `gitleaks git --redact --log-opts="--all" .`. Revoke any exposed credential at its provider before considering history cleanup. A clean scan cannot prove absence of every secret or cover deleted or inaccessible refs.
