"""Render the GSI Partner Blueprint (Markdown) and machine-readable forecast JSON.

The template renders with ``StrictUndefined`` so a schema drift fails loudly
instead of leaving silent gaps in an executive document. Money is quantized
to cents here — at presentation — never inside the math.
"""

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from forecast.engine import ForecastResult

_TEMPLATE_NAME = "partner_blueprint.md.j2"


def money(value: Decimal | float | int, places: int = 2) -> str:
    """Format a dollar amount: thousands separators, ``places`` decimals (default cents)."""
    amount = value if isinstance(value, Decimal) else Decimal(str(value))
    quantized = amount.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    sign = "-" if quantized < 0 else ""
    return f"{sign}${abs(quantized):,}"


def pct(fraction: float, digits: int = 1) -> str:
    """Format a 0..1 fraction as a percentage."""
    return f"{fraction * 100:.{digits}f}%"


def big(value: float | int) -> str:
    """Format a large count with thousands separators, no decimals."""
    return f"{value:,.0f}"


def render_blueprint(result: ForecastResult, template_dir: Path = Path("templates")) -> str:
    """Render the blueprint Markdown from ``templates/partner_blueprint.md.j2``."""
    env = Environment(
        loader=FileSystemLoader(template_dir),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template(_TEMPLATE_NAME)
    return template.render(result=result, money=money, pct=pct, big=big)


def write_outputs(
    result: ForecastResult, out_dir: Path, template_dir: Path = Path("templates")
) -> tuple[Path, Path]:
    """Write ``blueprint.md`` + ``forecast.json`` into ``out_dir``; return their paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    blueprint_path = out_dir / "blueprint.md"
    json_path = out_dir / "forecast.json"
    blueprint_path.write_text(render_blueprint(result, template_dir), encoding="utf-8")
    json_path.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return blueprint_path, json_path
