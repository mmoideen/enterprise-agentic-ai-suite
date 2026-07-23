"""Field-level redaction policy (PRD §3.3).

Data-driven rules per ``(resource, role, relationship)``. ``apply`` works
on a deep copy — the caller's payload is never mutated — and records every
acted-on dotted path (including removals) so audit events can carry
``redacted_fields``.

Rule precedence — most-specific match wins:

1. exact ``(role, relationship)`` — e.g. ``(manager, report)``
2. ``(any-role, relationship)`` — the universal self-view row
3. ``(role, any-relationship)`` — e.g. hr_partner's blanket row
4. fail-safe default: the most restrictive treatment

The fail-safe default means a combination with no explicit rule (e.g.
``employee -> other``, which is additionally a row-level denial upstream
in the tool pipeline) can never leak PII through the redaction layer.
"""

import copy
import hmac
from enum import StrEnum
from hashlib import sha256
from typing import Any, Final

from pydantic import BaseModel

from core.identity import Role


class FieldAction(StrEnum):
    """What the redaction layer does to a single sensitive field."""

    allow = "allow"
    mask_last4 = "mask_last4"
    band_only = "band_only"
    tokenize = "tokenize"
    remove = "remove"


class RedactionResult(BaseModel):
    """Redacted payload plus the sorted dotted paths that were acted on."""

    payload: dict[str, Any]
    redacted_fields: list[str]


_ANY: Final = "any"

_SENSITIVE_PATHS: Final[tuple[str, ...]] = (
    "ssn",
    "home_address",
    "compensation.base_salary",
    "compensation.bonus_target_pct",
    "compensation.equity_annual",
)

_SELF_VIEW: Final[dict[str, FieldAction]] = {
    "ssn": FieldAction.mask_last4,
    "home_address": FieldAction.allow,
    "compensation.base_salary": FieldAction.allow,
    "compensation.bonus_target_pct": FieldAction.allow,
    "compensation.equity_annual": FieldAction.allow,
}

_MANAGER_REPORT_VIEW: Final[dict[str, FieldAction]] = {
    "ssn": FieldAction.remove,
    "home_address": FieldAction.remove,
    "compensation.base_salary": FieldAction.allow,
    "compensation.bonus_target_pct": FieldAction.allow,
    "compensation.equity_annual": FieldAction.allow,
}

_HR_PARTNER_VIEW: Final[dict[str, FieldAction]] = {
    "ssn": FieldAction.tokenize,
    "home_address": FieldAction.allow,
    "compensation.base_salary": FieldAction.allow,
    "compensation.bonus_target_pct": FieldAction.allow,
    "compensation.equity_annual": FieldAction.allow,
}

_MOST_RESTRICTIVE: Final[dict[str, FieldAction]] = {
    "ssn": FieldAction.remove,
    "home_address": FieldAction.remove,
    "compensation.base_salary": FieldAction.band_only,
    "compensation.bonus_target_pct": FieldAction.remove,
    "compensation.equity_annual": FieldAction.remove,
}

type _RuleKey = tuple[Role | str, str]

_COMPENSATION_PROFILE_RULES: Final[dict[_RuleKey, dict[str, FieldAction]]] = {
    (_ANY, "self"): _SELF_VIEW,
    (Role.manager, "report"): _MANAGER_REPORT_VIEW,
    (Role.manager, "other"): _MOST_RESTRICTIVE,
    (Role.hr_partner, _ANY): _HR_PARTNER_VIEW,
    (Role.finance_analyst, _ANY): _MOST_RESTRICTIVE,
    (Role.cxo, _ANY): _MOST_RESTRICTIVE,
}

_POLICIES: Final[dict[str, dict[_RuleKey, dict[str, FieldAction]]]] = {
    "compensation_profile": _COMPENSATION_PROFILE_RULES,
}


def _match_rules(
    rules: dict[_RuleKey, dict[str, FieldAction]], role: Role, relationship: str
) -> dict[str, FieldAction]:
    """Most-specific match wins; no match at all falls back to fail-safe."""
    for key in ((role, relationship), (_ANY, relationship), (role, _ANY)):
        found = rules.get(key)
        if found is not None:
            return found
    return _MOST_RESTRICTIVE


def _locate(payload: dict[str, Any], path: str) -> tuple[dict[str, Any], str] | None:
    """Return ``(parent_dict, leaf_key)`` for a dotted path, or None if absent.

    Missing keys are silently absent (return ``None``); an intermediate node
    that *exists* but is not a dict (e.g. a list of profiles) is an
    unsupported payload shape and raises ``ValueError`` — redaction must fail
    loudly rather than silently skip a sensitive field.
    """
    parts = path.split(".")
    node: dict[str, Any] = payload
    for index, part in enumerate(parts[:-1]):
        if part not in node:
            return None
        child = node[part]
        if not isinstance(child, dict):
            traversed = ".".join(parts[: index + 1])
            raise ValueError(
                f"redaction cannot traverse non-dict payload node at '{traversed}' "
                "— unsupported payload shape"
            )
        node = child
    leaf = parts[-1]
    if leaf in node:
        return node, leaf
    return None


def _mask_last4(value: Any) -> str:
    """``***-**-`` plus the last four of the digits-only tail."""
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return "***-**-" + digits[-4:]


def _tokenize_ssn(value: Any, secret: str) -> str:
    """Deterministic HMAC token: joinable across calls, non-reversible."""
    ssn = str(value)
    key = sha256(b"ssn-tokenization|" + secret.encode()).digest()
    digest16 = hmac.new(key, ssn.encode(), sha256).hexdigest()[:16]
    digits = "".join(ch for ch in ssn if ch.isdigit())
    return f"tok_ssn_{digest16}-{digits[-4:]}"


def apply(
    resource: str,
    payload: dict[str, Any],
    role: Role,
    relationship: str,
    *,
    secret: str,
) -> RedactionResult:
    """Apply the redaction policy for *resource* to a deep copy of *payload*.

    Missing sensitive paths are skipped silently; a sensitive path whose
    intermediate node exists but is not a dict raises ``ValueError``
    (unsupported payload shape — never silently skipped). Unknown *resource*
    raises ``ValueError``; unknown ``(role, relationship)`` combinations get
    the most restrictive treatment.
    """
    try:
        rules_table = _POLICIES[resource]
    except KeyError as exc:
        raise ValueError(f"unknown redaction resource: {resource!r}") from exc

    rules = _match_rules(rules_table, role, relationship)
    redacted_payload = copy.deepcopy(payload)
    acted_on: list[str] = []

    for path in _SENSITIVE_PATHS:
        action = rules.get(path, FieldAction.remove)
        if action is FieldAction.allow:
            continue
        located = _locate(redacted_payload, path)
        if located is None:
            continue
        parent, leaf = located
        if action is FieldAction.mask_last4:
            parent[leaf] = _mask_last4(parent[leaf])
        elif action is FieldAction.band_only:
            parent[leaf] = None
        elif action is FieldAction.tokenize:
            parent[leaf] = _tokenize_ssn(parent[leaf], secret)
        else:  # FieldAction.remove
            del parent[leaf]
        acted_on.append(path)

    return RedactionResult(payload=redacted_payload, redacted_fields=sorted(acted_on))
