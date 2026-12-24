"""The monthly report, as a web page or a PDF."""

from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path

from . import INDEPENDENT, NO_WARRANTY, charts
from .analysis import FAIL, OK, Analysis, analyse, month_range
from .config import Limits
from .db import Database
from .model import DIP, GAP, INTERRUPTION, SWELL, TRANSIENT, Event, Table, format_duration, format_ms

MAX_EVENTS = 40
_IMPORTANCE = {INTERRUPTION: 0, GAP: 1, DIP: 2, SWELL: 3, TRANSIENT: 4}
_STATUS = {OK: "✓ Within limits", FAIL: "✗ Outside limits"}


@dataclass
class Report:
    title: str
    subtitle: str
    analysis: Analysis
    trend: Table
    quality: Table
    limits: Limits
    nominal_v: float

    @property
    def figures(self) -> list[tuple[str, str]]:
        a = self.analysis

        def volts(value: float) -> str:
            return "–" if value != value else f"{value:.1f} V"

        return [
            ("Average voltage", volts(a.v_avg)),
            ("Lowest", volts(a.v_min)),
            ("Highest", volts(a.v_max)),
            ("Power lost", f"{a.count(INTERRUPTION)}×" if a.count(INTERRUPTION) else "None"),
            ("Time without power", format_duration(a.outage_ms) if a.count(INTERRUPTION) else "None"),
            ("Measured", f"{a.coverage * 100:.0f}% of period"),
        ]

    @property
    def scenes(self) -> list[charts.Scene]:
        a = self.analysis
        if not a.samples or a.v_avg != a.v_avg:
            return []
        scenes = [
            charts.voltage_trend(a, self.trend, self.limits),
            charts.voltage_distribution(a),
            charts.voltage_by_hour(a),
        ]
        if len(self.quality):
            scenes.append(charts.harmonics(self.quality, self.limits))
        if (scene := charts.itic(a.events, self.nominal_v)) is not None:
            scenes.append(scene)
        return scenes

    @property
    def shown_events(self) -> list[Event]:
        """The most important ones, in time order."""
        ranked = sorted(self.analysis.events, key=lambda e: (_IMPORTANCE[e.kind], -(e.duration_ms or 0)))
        return sorted(ranked[:MAX_EVENTS], key=lambda e: e.start_ms)

    @property
    def notes(self) -> list[str]:
        out = [
            "Times are those of the computer the logger was downloaded to.",
            f"The statutory limits used are {self.limits.voltage_low:g} V to {self.limits.voltage_high:g} V. "
            "The other limits follow EN 50160, applied to the whole period rather than week by week.",
            "The VR1710 is not a Class A instrument, so these results are an indication only.",
            f"{INDEPENDENT} {NO_WARRANTY}",
        ]
        hidden = len(self.analysis.events) - len(self.shown_events)
        if hidden:
            out.insert(0, f"{hidden} less significant events are not listed.")
        return out


def _event_row(e: Event) -> tuple[str, str, str, str]:
    duration = "–" if e.duration_ms is None else format_duration(e.duration_ms)
    value = "–" if e.value is None else f"{e.value:.1f} V" + (" peak" if e.kind == TRANSIENT else "")
    return format_ms(e.start_ms), e.label, duration, value


def build(db: Database, logger_id: int, start_ms: int, end_ms: int, title: str, limits: Limits) -> Report:
    logger = next((x for x in db.loggers() if x["id"] == logger_id), None)
    if logger is None:
        raise KeyError(f"no logger {logger_id}")
    trend, quality = db.trend(logger_id, start_ms, end_ms), db.quality(logger_id, start_ms, end_ms)
    recordings = [r for r in db.recordings(logger_id) if r["start_ms"] < end_ms and r["end_ms"] >= start_ms]
    nominal = recordings[-1]["nominal_v"] if recordings else 230.0
    result = analyse(
        trend, quality, db.events(logger_id, start_ms, end_ms, waveforms=False), start_ms, end_ms, limits,
        nominal_v=nominal, nominal_hz=recordings[-1]["nominal_hz"] if recordings else 50.0,
        interval_ms=recordings[-1]["interval_ms"] if recordings else 0,
    )  # fmt: skip
    swell_v = recordings[-1]["swell_v"] if recordings else None
    if result.count(SWELL) and swell_v and swell_v < limits.voltage_high:
        result.findings.append(
            f"The logger is set to record a swell above {swell_v:g} V, which is within the normal range. Raising "
            f"that to {limits.voltage_high:g} V would leave only the swells that matter."
        )
    name = f"{logger['model'].title().replace('Vr', 'VR')} {logger['serial']}".replace("VR1710 VR1710", "VR1710")
    subtitle = " · ".join(filter(None, [logger["site"], name]))
    return Report(title, subtitle, result, trend, quality, limits, nominal)


def monthly(db: Database, logger_id: int, year: int, month: int, limits: Limits) -> Report:
    start, end = month_range(year, month)
    return build(db, logger_id, start, end, f"Mains supply report, {datetime(year, month, 1):%B %Y}", limits)


_CSS = """
:root{color-scheme:light}*{box-sizing:border-box}
body{margin:0;background:#f3f4f6;color:#191919;font:15px/1.5 system-ui,"Segoe UI",sans-serif}
main{max-width:860px;margin:24px auto;background:#fff;padding:36px 44px;border-radius:10px}
h1{font-size:26px;line-height:1.2;margin:0}h2{font-size:17px;margin:32px 0 8px}
.sub{color:#666;margin:4px 0 20px}ul{padding-left:20px;margin:8px 0}
.figures{display:grid;grid-template-columns:repeat(3,1fr);gap:16px 24px;margin:24px 0;padding:0}
.figures dt{color:#666;font-size:13px}.figures dd{margin:0;font-size:22px;font-weight:600}
table{border-collapse:collapse;width:100%;font-size:14px}
th{font-weight:600;text-align:left;color:#666}
th,td{padding:7px 10px 7px 0;border-bottom:1px solid #e6e6e6;vertical-align:top}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;padding-right:20px}
.fail{color:#b52526;font-weight:600}
figure{margin:20px 0}figcaption{font-weight:600;font-size:14px;margin-bottom:4px}
svg{width:100%;height:auto;display:block}
.notes{color:#666;font-size:13px}.scroll{overflow-x:auto}
@media(max-width:600px){main{margin:0;padding:20px;border-radius:0}.figures{grid-template-columns:1fr 1fr}}
@media print{body{background:#fff}main{margin:0;padding:0;max-width:none}figure,tr{break-inside:avoid}}
"""


def to_html(r: Report) -> str:
    e = escape
    out = [
        '<!DOCTYPE html><html lang="en-GB"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{e(r.title)}</title><style>{_CSS}</style></head><body><main>",
        f'<h1>{e(r.title)}</h1><p class="sub">{e(r.subtitle)}</p>',
        "<ul>" + "".join(f"<li>{e(f)}</li>" for f in r.analysis.findings) + "</ul>",
        '<dl class="figures">' + "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>" for k, v in r.figures) + "</dl>",
        '<h2>Against the limits</h2><div class="scroll"><table><tr><th>Check</th><th>Requirement</th>'
        '<th class="n">Within it</th><th>Result</th></tr>',
    ]
    for c in r.analysis.checks:
        css = ' class="fail"' if c.status == FAIL else ""
        out.append(
            f"<tr><td>{e(c.name)}</td><td>{e(c.requirement)}</td><td class=n>{e(c.measured)}</td>"
            f"<td{css}>{e(_STATUS.get(c.status, 'Not recorded'))}</td></tr>"
        )
    out.append("</table></div>")
    if scenes := r.scenes:
        out.append("<h2>Charts</h2>")
        out += [f"<figure><figcaption>{e(s.title)}</figcaption>{s.svg()}</figure>" for s in scenes]
    if events := r.shown_events:
        out.append(
            '<h2>Events</h2><div class="scroll"><table><tr><th>Started</th><th>Event</th><th class="n">Lasted</th>'
            '<th class="n">Voltage</th></tr>'
        )
        for row in map(_event_row, events):
            out.append("<tr><td>{}</td><td>{}</td><td class=n>{}</td><td class=n>{}</td></tr>".format(*map(e, row)))
        out.append("</table></div>")
    out.append('<div class="notes"><h2>Notes</h2>' + "".join(f"<p>{e(n)}</p>" for n in r.notes) + "</div>")
    return "\n".join(out) + "</main></body></html>\n"


def to_pdf(r: Report) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    muted, rule, red = colors.HexColor(charts.MUTED), colors.HexColor(charts.GRID), colors.HexColor("#b52526")
    body = ParagraphStyle("body", fontName="Helvetica", fontSize=9.5, leading=13.5)
    small = ParagraphStyle("small", body, fontSize=8, leading=11, textColor=muted)
    cell = ParagraphStyle("cell", body, fontSize=8.5, leading=11)
    head = ParagraphStyle("head", cell, textColor=muted, fontName="Helvetica-Bold")
    right = ParagraphStyle("right", cell, alignment=2, rightIndent=10)
    head_right = ParagraphStyle("head_right", head, alignment=2, rightIndent=10)
    h1 = ParagraphStyle("h1", body, fontName="Helvetica-Bold", fontSize=18, leading=22)
    h2 = ParagraphStyle("h2", body, fontName="Helvetica-Bold", fontSize=12, leading=16, spaceBefore=12, spaceAfter=4)
    figure = ParagraphStyle("figure", body, fontName="Helvetica-Bold", fontSize=13, leading=17)
    width = A4[0] - 36 * mm - 12  # the page frame has 6 pt of padding each side

    def p(text: str, style=body) -> Paragraph:
        return Paragraph(escape(text), style)

    lines = [("LINEBELOW", (0, 0), (-1, -1), 0.5, rule), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 3),
             ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]  # fmt: skip
    story = [p(r.title, h1), p(r.subtitle, small), Spacer(0, 8)]
    story += [Paragraph(escape(f), body, bulletText="•") for f in r.analysis.findings]
    cells = [[p(k, small), p(v, figure)] for k, v in r.figures]
    story += [
        Spacer(0, 8),
        Table([cells[:3], cells[3:]], [width / 3] * 3, style=[("LEFTPADDING", (0, 0), (-1, -1), 0)]),
    ]

    rows = [[p("Check", head), p("Requirement", head), p("Within it", head_right), p("Result", head)]]
    bad = ParagraphStyle("bad", cell, textColor=red, fontName="Helvetica-Bold")
    for c in r.analysis.checks:
        # The standard PDF fonts have no tick or cross
        status = _STATUS.get(c.status, "Not recorded").lstrip("✓✗ ")
        rows.append(
            [
                p(c.name, cell),
                p(c.requirement, cell),
                p(c.measured, right),
                p(status, bad if c.status == FAIL else cell),
            ]
        )
    # fmt: off
    story += [p("Against the limits", h2),
              Table(rows, [width * f for f in (0.25, 0.37, 0.19, 0.19)], repeatRows=1, style=TableStyle(lines))]
    # fmt: on
    caption = ParagraphStyle("caption", cell, fontName="Helvetica-Bold")
    for scene in r.scenes:
        story.append(KeepTogether([Spacer(0, 10), p(scene.title, caption),
                                   scene.pdf(width)]))  # fmt: skip
    if events := r.shown_events:
        rows = [[p("Started", head), p("Event", head), p("Lasted", head_right), p("Voltage", head_right)]]
        rows += [[p(a, cell), p(b, cell), p(c, right), p(d, right)] for a, b, c, d in map(_event_row, events)]
        story += [p("Events", h2), Table(rows, [width * f for f in (0.28, 0.28, 0.22, 0.22)], repeatRows=1,
                                        style=TableStyle(lines))]  # fmt: skip
    story += [p("Notes", h2), *(p(n, small) for n in r.notes)]

    def footer(canvas, document) -> None:
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(muted)
        canvas.drawString(18 * mm, 10 * mm, r.title)
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {document.page}")

    out = io.BytesIO()
    document = SimpleDocTemplate(out, pagesize=A4, title=r.title, leftMargin=18 * mm, rightMargin=18 * mm,
                                 topMargin=16 * mm, bottomMargin=18 * mm)  # fmt: skip
    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()


def save(r: Report, path: str | Path) -> Path:
    """Write the report; the extension (.pdf or .html) decides the format."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".pdf":
        path.write_bytes(to_pdf(r))
    elif path.suffix.lower() in (".html", ".htm"):
        path.write_text(to_html(r), encoding="utf-8")
    else:
        raise ValueError("reports can be saved as .pdf or .html")
    return path
