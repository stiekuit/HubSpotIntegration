"""Charts for the web pages, in plain HTML and CSS, so they need no library and fit any screen.

Each chart sits above a table with the same numbers. The colours are one per writer, and were
checked for colour blindness."""

import html
import math
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

Row = dict[str, Any]
CLAUDE, RULES, FAILED = "c1", "c2", "c3"
BANDS = [("hot", 70, 100), ("warm", 40, 70), ("cold", 0, 40)]  # the limits in qualifier.py

CSS = """
.c1{--c:#2443c4}.c2{--c:#0d9488}.c3{--c:#c2571a}.c4{--c:#8ea2ef}.chart{gap:14px}.chart h2{
font-size:19px}
.two>.chart:last-child:nth-child(odd){grid-column:1/-1}
.key{display:flex;flex-wrap:wrap;gap:4px 18px;font-size:14px;color:#4a5763}
.key span::before{content:"";display:inline-block;box-sizing:border-box;
vertical-align:-1px;width:11px;height:11px;border-radius:3px;
background:var(--c);margin-right:7px}.key .miss::before{background:#fff;border:2px solid #4a5763;
border-radius:50%}.key .band::before{background:#dbe3fb}
.tip{position:relative}.tip:hover{z-index:5}.tip:hover::after{content:attr(data-tip);
position:absolute;bottom:calc(100% + 6px);left:0;width:max-content;max-width:230px;
padding:7px 10px;
border-radius:6px;background:#14202b;color:#fff;font:13px/1.4 Inter,system-ui,sans-serif;
white-space:pre-line;
text-align:left;pointer-events:none}.tip.end:hover::after{left:auto;right:0}
.cols{display:grid;grid-template-columns:auto 1fr;gap:6px 10px;font-size:13px;color:#4a5763;
font-variant-numeric:tabular-nums}.ticks{display:flex;flex-direction:column;
justify-content:space-between;text-align:right;margin:13px 0 -9px}.plot{height:160px;
margin-top:22px;display:flex;
align-items:stretch;border-bottom:1px solid #87929d;background:linear-gradient(#e4e8ec,#e4e8ec)
0 0/100% 1px no-repeat,linear-gradient(#e4e8ec,#e4e8ec) 0 50%/100% 1px no-repeat}
.col{flex:1 1 0;min-width:0;display:flex;flex-direction:column;justify-content:flex-end;
align-items:center;gap:2px}.col:hover{background:#2443c412}.col i{display:block;width:70%;
max-width:24px;min-height:2px;background:var(--c);flex:none}.col i:first-of-type{
border-radius:4px 4px 0 0}
.col b{font-size:13px;font-weight:600;color:#1a2630;white-space:nowrap}
.days{grid-column:2;display:flex;justify-content:space-between}
.strip{display:grid;grid-template-columns:48px 1fr;gap:6px 10px;align-items:center;font-size:14px}
.lane{position:relative;height:72px;background:#f3f5f7;border-radius:4px}
.lane u{position:absolute;top:0;bottom:0;background:#dbe3fb;border-radius:4px}
.lane i{position:absolute;width:11px;height:11px;margin:-5.5px;border-radius:50%;
background:var(--c);box-shadow:0 0 0 1.5px #fff}.lane i.miss{background:#fff;
border:3px solid var(--c)}
.scale{position:relative;height:20px;grid-column:2;font-size:13px;color:#4a5763}
.scale span{position:absolute;transform:translateX(-50%)}.scale span:first-child{transform:none}
.scale span:last-child{transform:translateX(-100%)}
.bars{display:grid;grid-template-columns:auto 1fr;gap:4px 12px;align-items:center;font-size:14px}
.bars b{grid-row:span 2}.bars.one b{grid-row:span 1}.bar1{display:flex;align-items:center;gap:8px;
min-height:20px;white-space:nowrap}.bar1 i{height:18px;background:var(--c);
border-radius:0 4px 4px 0;flex:none}
.bars .gap{grid-column:1/-1;height:6px}.parts{display:flex;gap:2px;height:28px}.parts span{
background:var(--c);border-radius:4px;color:#fff;font-size:13px;font-weight:600;padding:4px 8px;
min-width:26px}.parts .c4{color:#14202b}.meter{height:8px;border-radius:4px;background:#dbe3fb;
max-width:260px;
overflow:hidden;margin-top:6px}.meter i{display:block;height:100%;background:#2443c4}
"""


def e(value: Any) -> str:
    return html.escape(str(value))


def card(title: str, about: str, body: str, key: list[tuple[str, str]] | None = None) -> str:
    names = "".join(f'<span class="{css}">{e(name)}</span>' for css, name in key or [])
    return (f'<section class="card chart"><div><h2>{e(title)}</h2><p class="soft small">{e(about)}'
            f'</p></div>{f"""<div class="key">{names}</div>""" if names else ""}{body}</section>')


def nice_top(value: float) -> float:
    """The first of 1, 2, 4, 10, 20, 40... that is not below the value, so half of it is round."""
    if value <= 0:
        return 1
    step: float = 10 ** math.floor(math.log10(value))
    return next(float(f"{m * step:.3g}") for m in (1, 2, 4, 10) if m * step >= value * 0.9999)


def columns(items: list[tuple[str, list[tuple[str, float]]]], show: Callable[[float], str],
            ends: tuple[str, str], label: str, *, whole: bool = False) -> str:
    """One column per item: what to say on hover, and its parts from top to bottom."""
    totals = [sum(size for _, size in parts) for _, parts in items]
    top = max(nice_top(max(totals, default=0)), 2 if whole else 0)
    peak = totals.index(max(totals)) if any(totals) else -1
    bars = []
    for n, (tip, parts) in enumerate(items):
        stack = "".join(f'<i class="{css}" style="height:{size / top * 100:.2f}%"></i>'
                        for css, size in parts if size)
        best = f"<b>{e(show(totals[n]))}</b>" if n == peak else ""
        bars.append(f'<div class="col tip{" end" if n >= len(items) / 2 else ""}" '
                    f'data-tip="{e(tip)}">{best}{stack}</div>')
    ticks = "".join(f"<span>{e(show(t))}</span>" for t in (top, top / 2, 0))
    return (f'<div class="cols"><div class="ticks" aria-hidden="true">{ticks}</div>'
            f'<div class="plot" role="img" aria-label="{e(label)}">{"".join(bars)}</div>'
            f'<div class="days"><span>{e(ends[0])}</span><span>{e(ends[1])}</span></div></div>')


def _verdicts(answers: list[Row], cases: list[Row], expected: str) -> tuple[int, int]:
    mine = [a["tier"] for a, c in zip(answers, cases, strict=True) if c["expected"] == expected]
    return mine.count(expected), len(mine)


def right_by_tier(cases: list[Row], writers: list[tuple[str, str, list[Row]]]) -> str:
    rows = []
    for tier, _, _ in BANDS:
        rows.append(f"<b>{tier.title()}</b>")
        for css, name, answers in writers:
            right, total = _verdicts(answers, cases, tier)
            share = right / total if total else 0
            rows.append(f'<div class="bar1 tip {css}" data-tip="{e(name)}: {right} of {total} '
                        f'{tier} enquiries right"><i style="width:{share * 80:.1f}%"></i>'
                        f"{right} of {total}</div>")
        rows.append('<div class="gap"></div>')
    one = " one" if len(writers) == 1 else ""
    return card("Right answers, by expected tier",
                "A hot enquiry marked cold is the costly mistake: nobody calls the customer.",
                f'<div class="bars{one}">{"".join(rows)}</div>',
                [(css, name[0].upper() + name[1:]) for css, name, _ in writers])


def score_strip(cases: list[Row], css: str, name: str, answers: list[Row]) -> str:
    """Every enquiry as a dot. The shaded part is where it should have landed."""
    rows = []
    for tier, low, high in BANDS:
        dots = []
        lanes: list[list[int]] = [[], [], [], [], []]  # so that dots do not hide each other
        mine = sorted(((a["score"], a["tier"], c["message"])
                       for a, c in zip(answers, cases, strict=True)
                       if c["expected"] == tier and a["score"] is not None), key=lambda x: x[0])
        for score, given, message in mine:
            lane = next((n for n, taken in enumerate(lanes)
                         if not taken or score - taken[-1] >= 5), len(lanes) - 1)
            lanes[lane].append(score)
            words = message if len(message) <= 90 else message[:87] + "..."
            side = " end" if score >= 50 else ""
            miss = "" if given == tier else " miss"
            dots.append(f'<i class="tip{side}{miss}" style="left:{2 + score * 0.96:.1f}%;'
                        f'top:{36 + (0, -13, 13, -26, 26)[lane]}px" data-tip="{score}, {given}, '
                        f'expected {tier}\n{e(words)}"></i>')
        rows.append(f'<b>{tier.title()}</b><div class="lane"><u style="left:{2 + low * 0.96:.1f}%;'
                    f'width:{(high - low) * 0.96:.1f}%"></u>{"".join(dots)}</div>')
    right = sum(_verdicts(answers, cases, tier)[0] for tier, _, _ in BANDS)
    scale = "".join(f'<span style="left:{2 + at * 0.96:.1f}%">{at}</span>'
                    for at in (0, 40, 70, 100))
    return card(f"Scores by {name}", f"{right} of {len(cases)} dots are in the right tier. "
                "Each row is the tier we expected, and each dot is one enquiry.",
                f'<div class="strip {css}" role="img" aria-label="{right} of {len(cases)} '
                f'scores by {e(name)} are in the right tier">{"".join(rows)}'
                f'<div class="scale">{scale}</div>'
                "</div>",
                [(css, "Right"), ("miss", "Wrong"), ("band", "Where it should be")])


WHO = [(CLAUDE, "Claude"), (RULES, "Rules, Claude off"), (FAILED, "Claude failed, rules took over")]


def _who(run: Row) -> str:
    return CLAUDE if run["source"] == "claude" else FAILED if run["error"] else RULES


def _money(value: float) -> str:
    if value >= 0.01 or not value:
        return f"${value:.2f}"
    return f"${value:.4f}".rstrip("0")


def _day(moment: date) -> str:
    return f"{moment.day} {moment:%b}"


def activity(daily: list[Row], latest: list[Row], today: date, days: int = 14) -> str:
    """Runs and cost per day, and how long the newest runs took."""
    found = {row["day"]: row for row in daily}
    dates = [today - timedelta(days=n) for n in reversed(range(days))]
    nothing: Row = {"by_claude": 0, "failed": 0, "claude_off": 0, "cost_usd": 0}
    runs, costs = [], []
    for when in dates:
        row = found.get(when.isoformat(), nothing)
        runs.append((f"{_day(when)}\nClaude: {row['by_claude']}\nRules, Claude off: "
                     f"{row['claude_off']}\nClaude failed: {row['failed']}",
                     [(FAILED, row["failed"]), (RULES, row["claude_off"]),
                      (CLAUDE, row["by_claude"])]))
        costs.append((f"{_day(when)}\n{_money(row['cost_usd'])}", [(CLAUDE, row["cost_usd"])]))
    ends = (_day(dates[0]), "Today")
    total = sum(cost for _, parts in costs for _, cost in parts)
    newest = [(f"{run['kind']}\n{run['seconds']:.1f} s, {dict(WHO)[_who(run)]}",
               [(_who(run), run["seconds"])]) for run in reversed(latest)]
    return '<div class="two even">' + card(
        "Runs per day", f"The last {days} days, by who did the work. Days are in UTC.",
        columns(runs, lambda v: f"{v:g}", ends, f"Runs per day for {days} days", whole=True), WHO,
    ) + card(
        "Cost per day", f"{_money(total)} on Claude in {days} days, estimated at list price.",
        columns(costs, _money, ends, f"Cost per day for {days} days"),
    ) + card(
        "Time per run", f"Seconds for each of the latest {len(newest)} runs, newest on the right.",
        columns(newest, lambda v: f"{v:.2g} s" if v < 10 else f"{v:.0f} s", ("Older", "Newest"),
                "Seconds per run"), WHO)


def verdicts(decisions: dict[str, dict[str, int]], writer: Callable[[str], str]) -> str:
    """What people did with the drafts, one bar per writer."""
    names = [(CLAUDE, "as is", "Approved as is"), ("c4", "edited", "Approved after edits"),
             (FAILED, "rejected", "Rejected")]
    bars = []
    for source, count in sorted(decisions.items()):
        total = sum(count.values())
        parts = "".join(f'<span class="{css} tip" style="flex:{count[k]} 1 0" data-tip="{name}: '
                        f'{count[k]} of {total}">{count[k]}</span>'
                        for css, k, name in names if count[k])
        bars.append(f'<div><p class="small">Written by {e(writer(source))}, {total} decided</p>'
                    f'<div class="parts">{parts}</div></div>')
    return card("What people did with the drafts",
                "The more approved as is, the better the drafts.",
                "".join(bars) or "<p>Nobody has decided on a draft yet.</p>",
                [(css, name) for css, _, name in names] if bars else None) + "</div>"


def meter(spent: float, limit: float) -> str:
    share = min(100, spent / limit * 100) if limit > 0 else 100
    return (f'<div class="meter" role="img" aria-label="{share:.0f} percent of the daily limit">'
            f'<i style="width:{share:.1f}%"></i></div>')
