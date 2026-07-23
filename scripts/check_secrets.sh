#!/usr/bin/env bash
# Lightweight secrets scan for a public repo. Uses gitleaks when available,
# otherwise falls back to targeted grep patterns. Exits non-zero on findings.
set -euo pipefail

cd "$(dirname "$0")/.."

if command -v gitleaks >/dev/null 2>&1; then
    gitleaks detect --no-banner --source .
    echo "check-secrets: gitleaks clean"
    exit 0
fi

# Fallback: grep for high-signal secret shapes. Excludes dirs that never ship
# and this script itself (it must name the patterns it hunts).
PATTERNS=(
    'sk-ant-[A-Za-z0-9_-]{10,}'          # Anthropic API keys
    'AKIA[0-9A-Z]{16}'                   # AWS access key ids (long-lived)
    'ASIA[0-9A-Z]{16}'                   # AWS access key ids (temporary)
    'ghp_[A-Za-z0-9]{20,}'               # GitHub personal access tokens
    'gho_[A-Za-z0-9]{20,}'               # GitHub OAuth tokens
    'gh[sur]_[A-Za-z0-9]{20,}'           # GitHub server/user/refresh tokens
    'github_pat_[A-Za-z0-9_]{20,}'       # GitHub fine-grained PATs
    'eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}'  # serialized JWTs
    'BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY'
    '[0-9]{3}-[0-9]{2}-[0-9]{4}'         # SSN-shaped strings (synthetic ones must use 000-XX-XXXX)
)

FOUND=0
for pattern in "${PATTERNS[@]}"; do
    if matches=$(grep -rInE "$pattern" . \
        --exclude-dir=.git --exclude-dir=.venv --exclude-dir=node_modules \
        --exclude-dir=.pytest_cache --exclude-dir=.ruff_cache --exclude-dir=runs \
        --exclude="check_secrets.sh" 2>/dev/null); then
        # SSN pattern: allow only the SSA-invalid 000-XX-XXXX synthetic range.
        if [[ "$pattern" == '[0-9]{3}-[0-9]{2}-[0-9]{4}' ]]; then
            matches=$(echo "$matches" | grep -vE '000-[0-9]{2}-[0-9]{4}' || true)
            [[ -z "$matches" ]] && continue
        fi
        echo "check-secrets: potential secret matched pattern: $pattern"
        echo "$matches"
        FOUND=1
    fi
done

if [[ "$FOUND" -ne 0 ]]; then
    echo "check-secrets: FAILED"
    exit 1
fi
echo "check-secrets: clean (grep fallback)"
