"""``suite mint-token`` — dev-only JWT issuer for local demos (PRD §3.2).

Mints HS256 tokens with the shared dev secret so a human can exercise the
governed MCP server per role. Demo-only; not a production token service.
"""

from datetime import UTC, datetime
from typing import Annotated

import jwt
import typer
from rich.console import Console
from rich.table import Table

from core.identity import Role
from core.tokens.issuer import mint


def register(app: typer.Typer) -> None:
    """Mount the ``mint-token`` command on the root CLI."""

    @app.command("mint-token")
    def mint_token(
        role: Annotated[Role, typer.Option(case_sensitive=False, help="Role claim for the token.")],
        sub: Annotated[str, typer.Option(help="Worker id used as the sub claim.")] = "EMP-1002",
        ttl: Annotated[int, typer.Option(help="Token lifetime in seconds.")] = 3600,
    ) -> None:
        """Mint a dev JWT and print it followed by its decoded claims."""
        token = mint(role=role, sub=sub, ttl_seconds=ttl)
        typer.echo(token)

        # Display-only decode of the token we just minted; no verification needed.
        claims = jwt.decode(token, options={"verify_signature": False})
        expires = datetime.fromtimestamp(claims["exp"], tz=UTC)
        table = Table(title="Decoded claims")
        table.add_column("claim", style="bold")
        table.add_column("value")
        table.add_row("role", str(claims["role"]))
        table.add_row("sub", str(claims["sub"]))
        table.add_row("scopes", ", ".join(claims["scopes"]))
        table.add_row("exp", expires.isoformat())
        Console().print(table)
