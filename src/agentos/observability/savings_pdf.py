"""Render a :class:`~agentos.observability.savings_report.SavingsReport` as a
branded, shareable PDF.

Drawn straight onto a ReportLab canvas rather than assembled with Platypus:
the page is a fixed dashboard layout, not a flowing document, and the AgentOS
mark is vector geometry (four discs and three spokes) that has to sit exactly
in the header corner. ``reportlab`` is a base dependency, so no extra install
is needed.

The look follows the Web UI's dark theme and its Usage page
(``frontend/src/web/styles/tokens.css`` and ``page-usage.css``): a near-black
canvas, layered card surfaces with hairline borders, the lime ``#ccff00``
accent for the figures that matter, and the same categorical series colours
for the charts — a lead card with the headline figure, a paid-vs-saved donut
and mix bar, a stacked daily chart, a savings-by-model donut and the route
table.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from math import ceil, cos, floor, log10, pi, sin
from pathlib import Path
from typing import Any

from agentos.observability.savings_report import RouteRow, SavingsReport

Rgb = tuple[float, float, float]


def _hex(value: str) -> Rgb:
    value = value.lstrip("#")
    return (
        int(value[0:2], 16) / 255.0,
        int(value[2:4], 16) / 255.0,
        int(value[4:6], 16) / 255.0,
    )


def _mix(top: Rgb, bottom: Rgb, amount: float) -> Rgb:
    """``top`` laid over ``bottom`` at ``amount`` opacity, as a solid colour."""

    return (
        top[0] * amount + bottom[0] * (1 - amount),
        top[1] * amount + bottom[1] * (1 - amount),
        top[2] * amount + bottom[2] * (1 - amount),
    )


# Web UI dark tokens (tokens.css). Translucent tokens are pre-blended onto the
# surface they sit on, so the PDF needs no transparency groups.
_CANVAS = _hex("#0b0c0e")  # --surface-0
_SURFACE = _hex("#111316")  # --surface-1, cards
_SURFACE_2 = _hex("#171a1e")  # --surface-2, wells and tracks
_TEXT = _hex("#eceef1")  # --text
_MUTED = _hex("#a1a7b0")  # --text-muted
_FAINT = _hex("#5f656e")  # rows that saved nothing
_LIME = _hex("#ccff00")  # --accent
_WHITE = (1.0, 1.0, 1.0)
_BORDER = _mix(_WHITE, _SURFACE, 0.07)  # --border on a card
_HIGHLIGHT = _mix(_WHITE, _SURFACE, 0.045)  # the 1px top edge light
_GRID = _mix(_WHITE, _SURFACE, 0.06)
_DOT = _mix(_TEXT, _CANVAS, 0.09)  # --page-dot
_WASH = _mix(_LIME, _CANVAS, 0.10)  # --page-wash
_CARD_WASH = _mix(_LIME, _SURFACE, 0.07)  # .us-lead::before

#: The Usage page's categorical series, in assignment order (page-usage.css).
_SERIES: tuple[Rgb, ...] = (
    _LIME,  # s1 --accent
    _hex("#60a5fa"),  # s2 --info
    _hex("#6fd6d0"),  # s3 --hl-builtin
    _hex("#c9a6ff"),  # s4 --hl-attr
    _hex("#f2b36a"),  # s5 --hl-number
    _hex("#f47ba5"),  # s6 --hl-keyword
)
#: What was actually paid; the counterpart of the lime "saved" series.
_PAID = _SERIES[1]

_PAGE_MARGIN = 36.0
_CARD_PAD = 16.0
_CARD_RADIUS = 9.0
_CARD_GAP = 12.0
_HEADER_HEIGHT = 74.0
#: Space kept clear at the foot of every page for the method note.
_FOOTER_HEIGHT = 62.0

#: Route-table rows that fit below the charts on page 1, and on a full page.
_ROUTE_ROWS_FIRST_PAGE = 14
_ROUTE_ROWS_PER_PAGE = 36
_ROW_HEIGHT = 16.0

#: Header title, split so the two halves can carry different weights. Laid out
#: by measuring the lead rather than by a hand-tuned offset.
_TITLE_LEAD = "Pilot Router"
_TITLE_TAIL = "Cost Savings Report"
_TITLE_SIZE = 20.0

#: Stat-row type sizes. Labels must fit their share of the lead card - see
#: ``test_stat_labels_fit_inside_their_column``.
_STAT_VALUE_SIZE = 14.0
_STAT_LABEL_SIZE = 7.0

#: Slices the savings-by-model donut shows before folding the rest into "other".
_MODEL_SLICES = 5


def render_savings_pdf(
    report: SavingsReport,
    path: Path,
    *,
    generated_at: datetime | None = None,
) -> Path:
    """Write ``report`` to ``path`` as a PDF and return the path."""

    from reportlab.lib.pagesizes import A4  # type: ignore[import-untyped]
    from reportlab.pdfgen import canvas as pdfcanvas  # type: ignore[import-untyped]

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    width, height = A4
    stamp = (generated_at or datetime.now(UTC)).strftime("%Y-%m-%d %H:%M UTC")
    window = _window_label(report)

    overflow = max(0, len(report.by_route) - _ROUTE_ROWS_FIRST_PAGE)
    pages = 1 + ceil(overflow / _ROUTE_ROWS_PER_PAGE)
    peak_saved = max((row.savings_usd for row in report.by_route), default=0.0)

    c = pdfcanvas.Canvas(str(path), pagesize=A4)
    c.setTitle("AgentOS Pilot Router - Cost Savings Report")
    c.setAuthor("AgentOS")
    c.setSubject("Estimated model-routing cost savings vs the most expensive configured tier")

    _draw_page(c, width, height)
    y = _draw_header(c, width, height, subtitle=window)
    y = _draw_lead(c, width, y, report)
    y = _draw_chart_row(c, width, y, report)
    remaining = _draw_route_table(
        c,
        width,
        y,
        report.by_route,
        limit=_ROUTE_ROWS_FIRST_PAGE,
        peak=peak_saved,
        title="Where the savings came from",
    )
    _draw_footer(c, width, stamp, page=1, pages=pages)

    page = 1
    while remaining:
        page += 1
        c.showPage()
        _draw_page(c, width, height)
        y = _draw_header(c, width, height, subtitle=window)
        remaining = _draw_route_table(
            c,
            width,
            y,
            remaining,
            limit=_ROUTE_ROWS_PER_PAGE,
            peak=peak_saved,
            title="Where the savings came from (continued)",
        )
        _draw_footer(c, width, stamp, page=page, pages=pages)

    c.save()
    return path


def _window_label(report: SavingsReport) -> str:
    if report.start_date and report.end_date:
        days = len(report.by_day)
        span = f"{days} active day" + ("" if days == 1 else "s")
        return f"{report.start_date} to {report.end_date}  ·  {span}"
    return "no data in window"


# --------------------------------------------------------------------------
# Primitives
# --------------------------------------------------------------------------


def _width(text: str, font: str, size: float) -> float:
    from reportlab.pdfbase.pdfmetrics import stringWidth  # type: ignore[import-untyped]

    return float(stringWidth(text, font, size))


def _fit(text: str, font: str, size: float, max_width: float) -> str:
    """``text`` cut with an ellipsis so it fits ``max_width`` at ``font``/``size``."""

    if _width(text, font, size) <= max_width:
        return text
    while text and _width(text + "…", font, size) > max_width:
        text = text[:-1]
    return text + "…"


def _rounded(c: Any, x: float, y: float, w: float, h: float, r: float, fill: Rgb) -> None:
    """A filled rounded rectangle whose radius never exceeds half a side."""

    if w <= 0 or h <= 0:
        return
    c.setFillColorRGB(*fill)
    c.roundRect(x, y, w, h, max(0.0, min(r, w / 2, h / 2)), stroke=0, fill=1)


def _card(c: Any, x: float, top: float, w: float, h: float, *, wash: bool = False) -> None:
    """A Web UI card: surface fill, hairline border and a 1px top edge light."""

    c.setFillColorRGB(*_SURFACE)
    c.setStrokeColorRGB(*_BORDER)
    c.setLineWidth(0.8)
    c.roundRect(x, top - h, w, h, _CARD_RADIUS, stroke=1, fill=1)

    if wash:
        # The lead card's lime wash from the figure's corner.
        c.saveState()
        clip = c.beginPath()
        clip.roundRect(x, top - h, w, h, _CARD_RADIUS)
        c.clipPath(clip, stroke=0, fill=0)
        c.radialGradient(
            x, top, w * 0.55, (_CARD_WASH, _SURFACE), positions=(0.0, 1.0), extend=True
        )
        c.restoreState()
        c.setStrokeColorRGB(*_BORDER)
        c.setLineWidth(0.8)
        c.roundRect(x, top - h, w, h, _CARD_RADIUS, stroke=1, fill=0)

    c.setStrokeColorRGB(*_HIGHLIGHT)
    c.setLineWidth(0.8)
    c.line(x + _CARD_RADIUS, top - 1.2, x + w - _CARD_RADIUS, top - 1.2)


def _eyebrow(c: Any, x: float, y: float, text: str) -> None:
    c.setFillColorRGB(*_MUTED)
    c.setFont("Helvetica-Bold", 7.5)
    c.drawString(x, y, text.upper())


def _section_title(c: Any, x: float, y: float, title: str, hint: str | None = None) -> None:
    c.setFillColorRGB(*_TEXT)
    c.setFont("Helvetica-Bold", 10.5)
    c.drawString(x, y, title)
    if hint:
        c.setFillColorRGB(*_MUTED)
        c.setFont("Helvetica", 7.5)
        c.drawString(x, y - 12, hint)


def _rich(c: Any, x: float, y: float, runs: list[tuple[str, str, float, Rgb]]) -> float:
    """Draw ``(text, font, size, colour)`` runs end to end; return the end x."""

    for text, font, size, colour in runs:
        c.setFillColorRGB(*colour)
        c.setFont(font, size)
        c.drawString(x, y, text)
        x += _width(text, font, size)
    return x


def _swatch(c: Any, x: float, y: float, colour: Rgb, size: float = 6.5) -> None:
    _rounded(c, x, y, size, size, 1.6, colour)


def _legend(c: Any, right: float, y: float, items: list[tuple[str, Rgb]]) -> None:
    """A right-aligned row of colour keys."""

    c.setFont("Helvetica", 7.5)
    spans = [7.5 + 4 + _width(label, "Helvetica", 7.5) for label, _ in items]
    x = right - sum(spans) - 12 * (len(items) - 1)
    for (label, colour), span in zip(items, spans, strict=True):
        _swatch(c, x, y - 0.5, colour)
        c.setFillColorRGB(*_MUTED)
        c.setFont("Helvetica", 7.5)
        c.drawString(x + 11, y, label)
        x += span + 12


def _ring(
    c: Any,
    cx: float,
    cy: float,
    radius: float,
    thickness: float,
    shares: list[tuple[float, Rgb]],
) -> None:
    """A donut of ``(fraction, colour)`` arcs clockwise from twelve o'clock."""

    c.setLineCap(0)
    c.setLineWidth(thickness)
    c.setStrokeColorRGB(*_SURFACE_2)
    c.circle(cx, cy, radius, stroke=1, fill=0)

    visible = [(share, colour) for share, colour in shares if share > 0]
    gap = 3.0 if len(visible) > 1 else 0.0
    start = 90.0
    for share, colour in visible:
        sweep = share * 360.0
        extent = max(1.5, sweep - gap)
        c.setStrokeColorRGB(*colour)
        arc = c.beginPath()
        arc.arc(cx - radius, cy - radius, cx + radius, cy + radius, start - gap / 2, -extent)
        c.drawPath(arc, stroke=1, fill=0)
        start -= sweep


def _money(value: float) -> str:
    return f"${value:,.2f}"


def _short_money(value: float) -> str:
    """Compact axis label: ``$0``, ``$2.5``, ``$40``, ``$1.2k``."""

    if value >= 1000:
        return f"${value / 1000:,.1f}k"
    if value >= 10 or value == 0:
        return f"${value:,.0f}"
    return f"${value:,.2f}".rstrip("0").rstrip(".")


def _nice_step(peak: float, ticks: int = 3) -> float:
    """A 1/2/2.5/5 x 10^k gridline step that covers ``peak`` in about ``ticks``."""

    if peak <= 0:
        return 1.0
    raw = peak / ticks
    magnitude = 10.0 ** floor(log10(raw))
    for factor in (1.0, 2.0, 2.5, 5.0, 10.0):
        if raw <= factor * magnitude:
            return factor * magnitude
    return 10.0 * magnitude


# --------------------------------------------------------------------------
# Chrome
# --------------------------------------------------------------------------


def _draw_page(c: Any, width: float, height: float) -> None:
    """The dark canvas, a lime wash in the top corner and the header dot grid."""

    c.setFillColorRGB(*_CANVAS)
    c.rect(0, 0, width, height, stroke=0, fill=1)

    c.saveState()
    clip = c.beginPath()
    clip.rect(0, height - 260, width, 260)
    c.clipPath(clip, stroke=0, fill=0)
    c.radialGradient(width * 0.88, height + 40, 300, (_WASH, _CANVAS), extend=True)
    c.restoreState()

    c.setFillColorRGB(*_DOT)
    spacing = 13.0
    rows = int(_HEADER_HEIGHT // spacing) + 2
    cols = int(width // spacing) + 1
    for row in range(rows):
        for col in range(cols):
            c.circle(col * spacing + 6, height - row * spacing - 6, 0.55, stroke=0, fill=1)


def _draw_header(c: Any, width: float, height: float, *, subtitle: str) -> float:
    """Title and window on the left, the AgentOS mark on the right; return body top."""

    top = height - _PAGE_MARGIN

    c.setFillColorRGB(*_LIME)
    c.setFont("Helvetica-Bold", 7.5)
    c.drawString(_PAGE_MARGIN, top - 6, "AGENTOS  ·  COST SAVINGS")

    lead_width = _width(_TITLE_LEAD + " ", "Helvetica-Bold", _TITLE_SIZE)
    c.setFillColorRGB(*_TEXT)
    c.setFont("Helvetica-Bold", _TITLE_SIZE)
    c.drawString(_PAGE_MARGIN, top - 30, _TITLE_LEAD)
    c.setFillColorRGB(*_MUTED)
    c.setFont("Helvetica", _TITLE_SIZE)
    c.drawString(_PAGE_MARGIN + lead_width, top - 30, _TITLE_TAIL)

    c.setFillColorRGB(*_MUTED)
    c.setFont("Helvetica", 9)
    c.drawString(_PAGE_MARGIN, top - 46, subtitle)

    _draw_logo(c, width - _PAGE_MARGIN - 22, top - 20, 18)

    return height - _HEADER_HEIGHT - _PAGE_MARGIN + 18


def _draw_logo(c: Any, cx: float, cy: float, radius: float) -> None:
    """Draw the AgentOS mark centred on ``(cx, cy)`` with the wordmark below.

    The mark is a hub disc with three spokes to satellite discs at 90 deg,
    210 deg and 330 deg — the same geometry as ``assets/agentos-stacked-logo.png``.
    """

    hub = radius * 0.42
    satellite = radius * 0.20

    c.setStrokeColorRGB(*_LIME)
    c.setFillColorRGB(*_LIME)
    c.setLineWidth(max(1.1, radius * 0.07))

    for degrees in (90.0, 210.0, 330.0):
        angle = degrees * pi / 180.0
        sx = cx + radius * cos(angle)
        sy = cy + radius * sin(angle)
        c.line(cx, cy, sx, sy)
        c.circle(sx, sy, satellite, stroke=0, fill=1)

    c.circle(cx, cy, hub, stroke=0, fill=1)

    c.setFont("Courier-Bold", 8)
    c.drawCentredString(cx, cy - radius - 12, "agentOS_")


#: What the headline number is and is not, printed on every page.
_METHOD_NOTE = (
    "Method: the baseline is the most expensive model configured in [router.tiers] - what every "
    "routed turn would have cost had it gone to your top tier. Only input tokens are priced, at "
    "list rates, and cached input counts at the full input price, so the figure is an estimate, "
    "not a full-turn saving. Routing only: tool-result projection, short-reply enforcement, "
    "prompt-cache savings and thinking mode are excluded. "
    '"Requested" names the model the turn asked for, which is not the price comparison.'
)


def _draw_footer(c: Any, width: float, stamp: str, *, page: int, pages: int) -> None:
    inner = width - 2 * _PAGE_MARGIN
    lines = _wrap(_METHOD_NOTE, "Helvetica", 6.8, inner)

    rule_y = 22 + 8.6 * len(lines) + 8
    c.setStrokeColorRGB(*_mix(_WHITE, _CANVAS, 0.08))
    c.setLineWidth(0.6)
    c.line(_PAGE_MARGIN, rule_y, width - _PAGE_MARGIN, rule_y)

    c.setFillColorRGB(*_MUTED)
    c.setFont("Helvetica", 7.0)
    c.drawString(_PAGE_MARGIN, rule_y + 6, f"agentOS - generated {stamp}")
    c.drawRightString(width - _PAGE_MARGIN, rule_y + 6, f"Page {page} of {pages}")

    c.setFillColorRGB(*_mix(_MUTED, _CANVAS, 0.8))
    c.setFont("Helvetica", 6.8)
    text_y = rule_y - 11
    for line in lines:
        c.drawString(_PAGE_MARGIN, text_y, line)
        text_y -= 8.6


def _wrap(text: str, font: str, size: float, max_width: float) -> list[str]:
    """Greedy word wrap against the real glyph widths of ``font`` at ``size``."""

    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if current and _width(candidate, font, size) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


# --------------------------------------------------------------------------
# Lead card
# --------------------------------------------------------------------------


def _stat_cells(report: SavingsReport) -> list[tuple[str, str]]:
    """The stat-row labels and values, in display order.

    Labels are kept short on purpose: six cells share the lead card, so a
    long one runs into its neighbour.
    """

    confidence = f"{report.avg_confidence:.2f}" if report.avg_confidence is not None else "n/a"
    return [
        ("TURNS LOGGED", f"{report.turns_total:,}"),
        ("ROUTED", f"{report.turns_routed:,}"),
        ("REROUTED", f"{report.turns_rerouted:,}"),
        ("KEPT", f"{report.turns_kept:,}"),
        ("TOP TIER", f"{report.turns_at_top_tier:,}"),
        ("AVG CONF", confidence),
    ]


def _draw_lead(c: Any, width: float, top: float, report: SavingsReport) -> float:
    """Headline figure, paid-vs-saved donut and mix bar, then the stat row."""

    x = _PAGE_MARGIN
    w = width - 2 * _PAGE_MARGIN
    h = 192.0
    _card(c, x, top, w, h, wash=True)

    left = x + _CARD_PAD
    right = x + w - _CARD_PAD

    _eyebrow(c, left, top - 24, "Estimated saved by routing")
    c.setFillColorRGB(*_LIME)
    c.setFont("Helvetica-Bold", 38)
    c.drawString(left - 1.5, top - 62, _money(report.routing_savings_usd))

    if report.turns_routed:
        bold, plain = "Helvetica-Bold", "Helvetica"
        _rich(
            c,
            left,
            top - 80,
            [
                (f"{report.savings_pct:.1f}%", bold, 9.5, _TEXT),
                (" of an estimated ", plain, 9.5, _MUTED),
                (_money(report.top_tier_cost_usd), bold, 9.5, _TEXT),
                (" top-tier total over ", plain, 9.5, _MUTED),
                (f"{report.turns_routed:,}", bold, 9.5, _TEXT),
                (" routed turns", plain, 9.5, _MUTED),
            ],
        )
    else:
        c.setFillColorRGB(*_MUTED)
        c.setFont("Helvetica", 9.5)
        c.drawString(left, top - 80, "No routed turns in this window")

    # Paid vs saved, as a share of the estimated top-tier total.
    bill = report.top_tier_cost_usd
    saved_share = report.routing_savings_usd / bill if bill > 0 else 0.0
    paid_share = report.actual_cost_usd / bill if bill > 0 else 0.0
    cx, cy, radius = right - 40, top - 54, 34.0
    _ring(c, cx, cy, radius, 9.0, [(saved_share, _LIME), (paid_share, _PAID)])
    c.setFillColorRGB(*_TEXT)
    c.setFont("Helvetica-Bold", 13)
    c.drawCentredString(cx, cy - 1, f"{report.savings_pct:.1f}%")
    c.setFillColorRGB(*_MUTED)
    c.setFont("Helvetica", 6.8)
    c.drawCentredString(cx, cy - 11, "avoided")

    # Mix bar: the estimated top-tier total split into what routing saved and what was paid.
    bar_y = top - 108
    bar_h = 9.0
    bar_w = right - left
    _rounded(c, left, bar_y, bar_w, bar_h, bar_h / 2, _SURFACE_2)
    if bill > 0:
        saved_w = bar_w * saved_share
        _rounded(c, left, bar_y, bar_w * (saved_share + paid_share), bar_h, bar_h / 2, _PAID)
        _rounded(c, left, bar_y, saved_w, bar_h, bar_h / 2, _LIME)
        if 0 < saved_share < 1:
            # Square off the seam so the two segments meet flush.
            c.setFillColorRGB(*_LIME)
            c.rect(left + saved_w - bar_h / 2, bar_y, bar_h / 2, bar_h, stroke=0, fill=1)

    key_y = bar_y - 15
    x_key = left
    for label, value, colour in (
        ("Saved", _money(report.routing_savings_usd), _LIME),
        ("Paid", _money(report.actual_cost_usd), _PAID),
    ):
        _swatch(c, x_key, key_y - 0.5, colour)
        x_key = _rich(
            c,
            x_key + 11,
            key_y,
            [
                (f"{label} ", "Helvetica", 8, _MUTED),
                (value, "Helvetica-Bold", 8, _TEXT),
            ],
        )
        x_key += 18
    _rich_right(
        c,
        right,
        key_y,
        [
            ("Top-tier total (est.) ", "Helvetica", 8, _MUTED),
            (_money(report.top_tier_cost_usd), "Helvetica-Bold", 8, _TEXT),
        ],
    )

    # Stat row.
    rule_y = key_y - 14
    c.setStrokeColorRGB(*_BORDER)
    c.setLineWidth(0.6)
    c.line(left, rule_y, right, rule_y)

    cells = _stat_cells(report)
    cell_w = (right - left) / len(cells)
    for index, (label, value) in enumerate(cells):
        cx_cell = left + index * cell_w
        c.setFillColorRGB(*_TEXT)
        c.setFont("Helvetica-Bold", _STAT_VALUE_SIZE)
        c.drawString(cx_cell, rule_y - 22, value)
        c.setFillColorRGB(*_MUTED)
        c.setFont("Helvetica", _STAT_LABEL_SIZE)
        c.drawString(cx_cell, rule_y - 34, label)

    return top - h - _CARD_GAP


def _rich_right(c: Any, right: float, y: float, runs: list[tuple[str, str, float, Rgb]]) -> None:
    total = sum(_width(text, font, size) for text, font, size, _ in runs)
    _rich(c, right - total, y, runs)


# --------------------------------------------------------------------------
# Charts
# --------------------------------------------------------------------------


def _draw_chart_row(c: Any, width: float, top: float, report: SavingsReport) -> float:
    """The daily chart beside the savings-by-model donut."""

    h = 172.0
    inner = width - 2 * _PAGE_MARGIN
    daily_w = (inner - _CARD_GAP) * 0.58
    model_w = inner - _CARD_GAP - daily_w

    _draw_daily_chart(c, _PAGE_MARGIN, top, daily_w, h, report)
    _draw_model_donut(c, _PAGE_MARGIN + daily_w + _CARD_GAP, top, model_w, h, report)

    return top - h - _CARD_GAP


def _draw_daily_chart(
    c: Any, x: float, top: float, w: float, h: float, report: SavingsReport
) -> None:
    """Stacked bars per day: the estimated top-tier total split into paid and saved."""

    _card(c, x, top, w, h)
    left = x + _CARD_PAD
    right = x + w - _CARD_PAD
    _section_title(
        c, left, top - 24, "Saved per day", "Estimated top-tier total per day, paid vs saved"
    )

    if not report.by_day:
        c.setFillColorRGB(*_MUTED)
        c.setFont("Helvetica", 9)
        c.drawString(left, top - 70, "No routed turns to chart.")
        return

    _legend(c, right, top - 24, [("Saved", _LIME), ("Paid", _PAID)])

    totals = [row.savings_usd + row.actual_cost_usd for row in report.by_day]
    peak = max(max(totals), 0.0)
    step = _nice_step(peak)
    ceiling = step * max(1, ceil(peak / step - 1e-9)) if peak > 0 else step

    axis_w = 30.0
    plot_left = left + axis_w
    baseline = top - h + 30
    plot_h = h - 30 - 52

    c.setLineWidth(0.6)
    c.setDash(2, 2)
    tick = 0.0
    while tick <= ceiling + 1e-9:
        gy = baseline + plot_h * (tick / ceiling)
        c.setStrokeColorRGB(*_GRID)
        if tick > 0:
            c.line(plot_left, gy, right, gy)
        c.setFillColorRGB(*_MUTED)
        c.setFont("Helvetica", 6.5)
        c.drawRightString(plot_left - 5, gy - 2.2, _short_money(tick))
        tick += step
    c.setDash()
    c.setStrokeColorRGB(*_BORDER)
    c.line(plot_left, baseline, right, baseline)

    days = report.by_day
    slot = (right - plot_left) / len(days)
    bar_w = max(1.5, min(18.0, slot * 0.62))
    label_every = max(1, ceil(len(days) / 8))
    for index, row in enumerate(days):
        centre = plot_left + index * slot + slot / 2
        paid_h = plot_h * max(row.actual_cost_usd, 0.0) / ceiling
        saved_h = plot_h * max(row.savings_usd, 0.0) / ceiling
        bx = centre - bar_w / 2
        radius = min(3.0, bar_w / 2)
        if saved_h > 0:
            _rounded(c, bx, baseline, bar_w, paid_h + saved_h, radius, _LIME)
            if paid_h > 0:
                c.setFillColorRGB(*_PAID)
                c.rect(bx, baseline, bar_w, paid_h, stroke=0, fill=1)
        elif paid_h > 0:
            _rounded(c, bx, baseline, bar_w, paid_h, radius, _PAID)
        last = len(days) - 1
        # Regular labels stop short of the last day so its label never collides.
        if index == last or (index % label_every == 0 and last - index >= label_every * 0.6):
            c.setFillColorRGB(*_MUTED)
            c.setFont("Helvetica", 6.5)
            c.drawCentredString(centre, baseline - 11, row.date[5:])

    best = max(days, key=lambda row: row.savings_usd)
    c.setFillColorRGB(*_MUTED)
    c.setFont("Helvetica", 7)
    _rich_right(
        c,
        right,
        top - 36,
        [
            ("best day ", "Helvetica", 7, _MUTED),
            (f"{best.date[5:]} ", "Helvetica", 7, _MUTED),
            (_money(best.savings_usd), "Helvetica-Bold", 7, _LIME),
        ],
    )


def _model_shares(rows: list[RouteRow]) -> list[tuple[str, float]]:
    """Savings summed per routed model, largest first, the tail folded into "other"."""

    by_model: dict[str, float] = defaultdict(float)
    for row in rows:
        by_model[row.routed_model] += max(row.savings_usd, 0.0)
    ranked = sorted(
        ((model, saved) for model, saved in by_model.items() if saved > 0),
        key=lambda item: (-item[1], item[0]),
    )
    if len(ranked) > _MODEL_SLICES:
        head = ranked[: _MODEL_SLICES - 1]
        rest = sum(saved for _, saved in ranked[_MODEL_SLICES - 1 :])
        ranked = [*head, ("other", rest)]
    return ranked


def _draw_model_donut(
    c: Any, x: float, top: float, w: float, h: float, report: SavingsReport
) -> None:
    """Which routed models the savings landed on, as a donut with a key."""

    _card(c, x, top, w, h)
    left = x + _CARD_PAD
    right = x + w - _CARD_PAD
    _section_title(c, left, top - 24, "Savings by model", "Where routed turns landed")

    shares = _model_shares(report.by_route)
    total = sum(saved for _, saved in shares)

    radius = 30.0
    cx = left + radius + 4
    cy = top - 52 - radius - 10
    _ring(
        c,
        cx,
        cy,
        radius,
        8.0,
        [(saved / total, _SERIES[i % len(_SERIES)]) for i, (_, saved) in enumerate(shares)]
        if total > 0
        else [],
    )
    c.setFillColorRGB(*_TEXT)
    c.setFont("Helvetica-Bold", 12)
    c.drawCentredString(cx, cy - 1, f"{len(shares)}")
    c.setFillColorRGB(*_MUTED)
    c.setFont("Helvetica", 6.5)
    c.drawCentredString(cx, cy - 10, "model" if len(shares) == 1 else "models")

    list_left = cx + radius + 16
    if not shares:
        c.setFillColorRGB(*_MUTED)
        c.setFont("Helvetica", 8)
        c.drawString(list_left, cy - 3, "No savings yet.")
        return

    row_y = cy + 2 + (len(shares) - 1) * 9
    for index, (model, saved) in enumerate(shares):
        colour = _SERIES[index % len(_SERIES)]
        share = saved / total * 100
        pct = "<1%" if share < 1 else f"{share:.0f}%"
        _swatch(c, list_left, row_y - 0.5, colour)
        c.setFillColorRGB(*_TEXT)
        c.setFont("Helvetica-Bold", 7.5)
        c.drawRightString(right, row_y, pct)
        name_room = right - (list_left + 11) - _width(pct, "Helvetica-Bold", 7.5) - 6
        c.setFillColorRGB(*(_MUTED if model == "other" else _TEXT))
        c.setFont("Helvetica", 7.5)
        c.drawString(list_left + 11, row_y, _fit(model, "Helvetica", 7.5, name_room))
        row_y -= 18

    c.setFillColorRGB(*_MUTED)
    c.setFont("Helvetica", 7)
    top_model, top_saved = shares[0]
    _rich(
        c,
        left,
        top - h + 14,
        [
            ("Top: ", "Helvetica", 7, _MUTED),
            (_fit(top_model, "Helvetica-Bold", 7, w * 0.45), "Helvetica-Bold", 7, _TEXT),
            (" saved ", "Helvetica", 7, _MUTED),
            (_money(top_saved), "Helvetica-Bold", 7, _LIME),
        ],
    )


# --------------------------------------------------------------------------
# Route table
# --------------------------------------------------------------------------


def _draw_route_table(
    c: Any,
    width: float,
    top: float,
    rows: list[Any],
    *,
    limit: int,
    peak: float,
    title: str,
) -> list[Any]:
    """Draw up to ``limit`` route rows in a card; return the rows that did not fit."""

    shown = rows[:limit]
    x = _PAGE_MARGIN
    w = width - 2 * _PAGE_MARGIN
    h = 56.0 + max(1, len(shown)) * _ROW_HEIGHT
    _card(c, x, top, w, h)

    left = x + _CARD_PAD
    right = x + w - _CARD_PAD
    _section_title(c, left, top - 24, title)

    header_y = top - 44.0
    columns = _route_columns(left, right)

    c.setFillColorRGB(*_MUTED)
    c.setFont("Helvetica-Bold", 6.8)
    c.drawString(columns["requested"], header_y, "REQUESTED")
    c.drawString(columns["routed"], header_y, "ROUTED TO")
    c.drawRightString(columns["turns"], header_y, "TURNS")
    c.drawRightString(columns["pct"], header_y, "AVG %")
    c.drawRightString(columns["confidence"], header_y, "AVG CONF")
    c.drawString(columns["bar"], header_y, "SHARE OF SAVINGS")
    c.drawRightString(columns["saved"], header_y, "SAVED")

    c.setStrokeColorRGB(*_BORDER)
    c.setLineWidth(0.6)
    c.line(left, header_y - 6, right, header_y - 6)

    if not rows:
        c.setFillColorRGB(*_MUTED)
        c.setFont("Helvetica", 9)
        c.drawString(left, header_y - 20, "No routed turns in this window.")
        return []

    requested_room = columns["routed"] - columns["requested"] - 8
    routed_room = columns["turns"] - 30 - columns["routed"]
    bar_w = columns["saved"] - 46 - columns["bar"]

    row_y = header_y - 19.0
    for index, row in enumerate(shown):
        saved_any = row.savings_usd > 0
        if index % 2 == 1:
            _rounded(c, left - 6, row_y - 5, right - left + 12, _ROW_HEIGHT, 3, _SURFACE_2)

        c.setFillColorRGB(*(_MUTED if saved_any else _FAINT))
        c.setFont("Helvetica", 8)
        c.drawString(
            columns["requested"], row_y, _fit(row.requested_model, "Helvetica", 8, requested_room)
        )
        c.setFillColorRGB(*(_TEXT if saved_any else _FAINT))
        c.setFont("Helvetica-Bold", 8)
        c.drawString(
            columns["routed"], row_y, _fit(row.routed_model, "Helvetica-Bold", 8, routed_room)
        )

        c.setFont("Helvetica", 8)
        c.setFillColorRGB(*(_TEXT if saved_any else _FAINT))
        c.drawRightString(columns["turns"], row_y, f"{row.turns:,}")
        pct = row.avg_savings_pct
        c.setFillColorRGB(*(_LIME if pct is not None and pct >= 50 else _TEXT if pct else _FAINT))
        c.drawRightString(columns["pct"], row_y, f"{pct:.1f}%" if pct is not None else "-")
        c.setFillColorRGB(*(_TEXT if saved_any else _FAINT))
        c.drawRightString(
            columns["confidence"],
            row_y,
            f"{row.avg_confidence:.2f}" if row.avg_confidence is not None else "-",
        )

        track_y = row_y - 0.5
        _rounded(
            c, columns["bar"], track_y, bar_w, 5, 2.5, _SURFACE_2 if index % 2 == 0 else _BORDER
        )
        if saved_any and peak > 0:
            _rounded(
                c, columns["bar"], track_y, max(2.5, bar_w * row.savings_usd / peak), 5, 2.5, _LIME
            )

        c.setFillColorRGB(*(_LIME if saved_any else _FAINT))
        c.setFont("Helvetica-Bold" if saved_any else "Helvetica", 8)
        c.drawRightString(columns["saved"], row_y, _money(row.savings_usd))
        row_y -= _ROW_HEIGHT

    return list(rows[limit:])


def _route_columns(left: float, right: float) -> dict[str, float]:
    return {
        "requested": left,
        "routed": left + 104,
        "turns": right - 236,
        "pct": right - 194,
        "confidence": right - 148,
        "bar": right - 128,
        "saved": right,
    }
