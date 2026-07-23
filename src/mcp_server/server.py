"""The governed MCP server: five tools, health endpoint, HTTP + stdio entrypoints.

Transport model (PRD §4.5): streamable HTTP is primary — the bearer JWT rides
every request through :class:`AuthMiddleware`, so one server serves many
concurrently authenticated identities. stdio is the secondary, weaker mode:
``MCP_DEV_TOKEN`` is verified once at startup and pins a single principal for
the process lifetime.

``create_server`` is a factory because a ``StreamableHTTPSessionManager`` can
only be run once per instance; each ``build_http_app()`` call therefore gets
a fresh, independently bootable ASGI app. The module-level ``mcp`` instance
serves stdio and in-memory test sessions.
"""

import sys
from typing import Any

from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from core.config import get_settings
from core.tokens.issuer import TokenInvalidError, verify
from mcp_server.middleware.auth import AuthMiddleware, set_principal
from mcp_server.tools import compensation, expenses, headcount, variance


def create_server() -> FastMCP:
    """Build a FastMCP server with the five governed tools and ``/healthz``."""
    mcp = FastMCP("hcm-financials", stateless_http=True)

    @mcp.tool()
    async def get_employee_compensation(employee_id: str) -> dict[str, Any]:
        """Fetch one worker's compensation profile (salary, bonus, equity, band).

        The response is a ToolResponse envelope; fields are redacted per the
        caller's role and relationship to the target worker. Employees may
        only read their own record.

        Args:
            employee_id: Worker id in ``EMP-####`` form.
        """
        return await compensation.get_employee_compensation(employee_id=employee_id)

    @mcp.tool()
    async def get_compensation_grade(job_profile: str, management_level: str) -> dict[str, Any]:
        """Look up the salary band for a job profile at a management level.

        Aggregate (band-only) data for pricing new positions; requires the
        ``comp.read.aggregate`` scope.

        Args:
            job_profile: Job profile name, e.g. ``Staff Software Engineer``.
            management_level: Level code, e.g. ``IC5`` or ``M4``.
        """
        return await compensation.get_compensation_grade(
            job_profile=job_profile, management_level=management_level
        )

    @mcp.tool()
    async def submit_expense_report(
        employee_id: str, line_items: list[dict[str, Any]], total_amount: float
    ) -> dict[str, Any]:
        """Submit an expense report for validation against expense policy.

        Callers may only submit their own expenses. Policy violations name
        the violated rule id (e.g. ``travel.per_item_limit``).

        Args:
            employee_id: Worker id of the submitter (must equal the caller).
            line_items: Items shaped ``{category, amount, description}``.
            total_amount: Report total; must equal the sum of line items.
        """
        return await expenses.submit_expense_report(
            employee_id=employee_id, line_items=line_items, total_amount=total_amount
        )

    @mcp.tool()
    async def query_financial_variance(department_id: str, fiscal_quarter: str) -> dict[str, Any]:
        """Report budget vs actuals vs committed for a cost center and quarter.

        Requires the ``variance.read.all`` scope (finance_analyst / cxo).

        Args:
            department_id: Cost center id in ``CC-####`` form.
            fiscal_quarter: Quarter in ``FY##-Q#`` form, e.g. ``FY26-Q3``.
        """
        return await variance.query_financial_variance(
            department_id=department_id, fiscal_quarter=fiscal_quarter
        )

    @mcp.tool()
    async def commit_headcount_request(request: dict[str, Any]) -> dict[str, Any]:
        """Commit an approved headcount request to the run-local ledger.

        The HITL-gated write: requires the ``headcount.commit`` scope (cxo
        only), band-checks target compensation, and is idempotent on
        ``position_request_id``.

        Args:
            request: ``{position_request_id, job_profile, management_level,
                cost_center_id, fiscal_quarter, target_comp, justification,
                approved_by}``.
        """
        return await headcount.commit_headcount_request(request=request)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    return mcp


mcp = create_server()


def build_http_app(server: FastMCP | None = None) -> ASGIApp:
    """Streamable-HTTP ASGI app wrapped in bearer-JWT auth middleware.

    A fresh server instance is built by default so every returned app owns a
    session manager that has never been run.
    """
    target = server if server is not None else create_server()
    return AuthMiddleware(target.streamable_http_app())


def run_stdio() -> None:
    """Run over stdio with one principal pinned from ``MCP_DEV_TOKEN``."""
    token = get_settings().mcp_dev_token
    if not token:
        print(
            "MCP_DEV_TOKEN is not set; mint one with `suite mint-token` and export it",
            file=sys.stderr,
        )
        raise SystemExit(1)
    try:
        principal = verify(token, transport="stdio")
    except TokenInvalidError as exc:
        print(f"MCP_DEV_TOKEN failed verification ({exc.reason})", file=sys.stderr)
        raise SystemExit(1) from exc
    set_principal(principal)
    mcp.run()
