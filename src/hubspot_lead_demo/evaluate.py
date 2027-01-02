"""Measure quality and cost on fixed cases, for the rules and for Claude.

The expected answers were written for this demo, not taken from real sales results. They show
whether a change makes things better or worse, not how well the scoring predicts sales.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anthropic

from .agent import write_draft
from .claude import Usage
from .knowledge import Library
from .models import Lead
from .qualifier import Qualifier
from .replies import write_reply

CASES = Path(__file__).parent / "eval_cases"
GIVE_UP_AFTER = 2
REPLY_CASES = (1, 6, 8, 14)  # enquiries 6 and 14 are in German and ask for a case study
# Claude's latest complete run on the enquiries. The results page shows it. No file, no numbers.
CLAUDE_RUN = CASES / "claude_run.json"


def load(name: str) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads((CASES / f"{name}.json").read_text(encoding="utf-8"))
    return cases


@dataclass
class Result:
    name: str
    lines: list[str] = field(default_factory=list)
    mistakes: list[str] = field(default_factory=list)
    answers: list[dict[str, Any]] = field(default_factory=list)  # one per enquiry


def _use(usages: list[Usage], what: str) -> str:
    n = max(1, len(usages))
    return (f"${sum(u.cost_usd for u in usages) / n:.4f} and "
            f"{sum(u.seconds for u in usages) / n:.1f} seconds per {what} (cost is an estimate)")


def score_leads(claude: anthropic.Anthropic | None, model: str) -> Result:
    result = Result(f"Lead scoring by {'Claude' if claude else 'rules'}")
    qualifier = Qualifier(claude, model)
    cases, right, deal_right, missed, usages = load("leads"), 0, 0, 0, []
    for number, case in enumerate(cases, 1):
        lead = Lead(email=case.get("email") or f"case{number}@example.com",
                    company=case.get("company", ""), job_title=case.get("job_title", ""),
                    message=case["message"])
        q = qualifier.qualify(lead)
        usages.append(q.usage)
        if claude and q.source != "claude":
            result.mistakes.append(f"case {number}: Claude failed ({q.usage.error})")
            if len(result.mistakes) >= GIVE_UP_AFTER and right == 0 and len(usages) <= 3:
                result.lines.append(f"Stopped: {q.usage.error}.")
                return result
            result.answers.append({"score": None, "tier": "failed"})
            continue  # counted as wrong: the rules' answer is not Claude's
        result.answers.append({"score": q.score, "tier": q.tier})
        right += q.tier == case["expected"]
        deal_right += (q.tier == "cold") == (case["expected"] == "cold")
        missed += case["expected"] == "hot" and q.tier == "cold"
        if q.tier != case["expected"]:
            result.mistakes.append(
                f"case {number}: {q.tier} ({q.score}), expected {case['expected']}: "
                f"{case['message'][:70]}")
    result.lines += [
        f"right tier: {right} of {len(cases)}",
        f"right choice to open a deal or not: {deal_right} of {len(cases)}",
        f"hot leads scored cold: {missed} of {sum(c['expected'] == 'hot' for c in cases)}",
    ]
    if claude:
        result.lines.append(_use(usages, "lead"))
        _save(result.answers, model, usages)
    return result


def _save(answers: list[dict[str, Any]], model: str, usages: list[Usage]) -> None:
    CLAUDE_RUN.write_text(json.dumps({
        "date": f"{datetime.now(UTC):%Y-%m-%d}", "model": model, "answers": answers,
        "cost_each": sum(u.cost_usd for u in usages) / len(usages),
        "seconds_each": sum(u.seconds for u in usages) / len(usages),
    }, indent=1) + "\n", encoding="utf-8")


def claude_run() -> dict[str, Any] | None:
    """The saved run, unless the enquiries were changed since in number."""
    if not CLAUDE_RUN.is_file():
        return None
    run: dict[str, Any] = json.loads(CLAUDE_RUN.read_text(encoding="utf-8"))
    return run if len(run["answers"]) == len(load("leads")) else None


def find_case_studies() -> Result:
    library, cases = Library(), load("searches")
    result, first, top3 = Result("Case study search"), 0, 0
    for case in cases:
        hits = [study.id for study in library.search(case["query"])]
        first += hits[:1] == [case["expected"]]
        top3 += case["expected"] in hits
        if case["expected"] not in hits:
            result.mistakes.append(f"\"{case['query']}\" did not find {case['expected']}")
    result.lines = [f"right one first: {first} of {len(cases)}",
                    f"right one in the top three: {top3} of {len(cases)}"]
    return result


def write_drafts(claude: anthropic.Anthropic, model: str) -> Result:
    """Every accepted draft has already passed the checks in agent.py. This counts how often one
    is reached, and whether the case study fits. Read the drafts as well: see the output."""
    result, library = Result("Drafts by Claude"), Library()
    cases, passed, fitting, usages = load("accounts"), 0, 0, []
    now = datetime.now(UTC)
    for case in cases:
        usage = Usage()
        draft = write_draft(
            claude, model, library=library, secrets=[case["lost_reason"]], usage=usage,
            account={"today": f"{now:%Y-%m-%d}", "company": case["name"],
                     "industry": case["industry"], "days_since_last_contact": case["days"],
                     "was_customer": case["won"]},
            history=_history(case, now))
        usages.append(usage)
        if not draft:
            result.mistakes.append(f"{case['name']}: no draft ({usage.error})")
            if len(result.mistakes) >= GIVE_UP_AFTER and not passed:
                result.lines.append(f"Stopped: {usage.error}.")
                return result
            continue
        passed += 1
        expected = [case["expected_source"]] if case["expected_source"] else []
        fitting += draft.sources == expected
        if draft.sources != expected:
            result.mistakes.append(f"{case['name']}: used {draft.sources}, expected {expected}")
        result.lines.append(f"{case['name']}: {draft.subject}\n{draft.message}\n")
    result.lines += [
        f"drafts that passed the checks: {passed} of {len(cases)}",
        f"expected case study, or rightly none: {fitting} of {len(cases)}",
        f"tool calls: {sum(u.tool_calls for u in usages)}, "
        f"with errors: {sum(u.tool_errors for u in usages)}",
        _use(usages, "draft"),
    ]
    return result


def write_replies(claude: anthropic.Anthropic, model: str) -> Result:
    """Replies to four of the enquiries. Code can check their form; a person must read them."""
    result, library, passed, usages = Result("Replies by Claude"), Library(), 0, []
    leads = load("leads")
    for number in REPLY_CASES:
        case, usage = leads[number - 1], Usage()
        lead = Lead(email=f"case{number}@example.com", company=case.get("company", ""),
                    job_title=case.get("job_title", ""), message=case["message"])
        draft = write_reply(claude, model, lead, library, usage)
        usages.append(usage)
        if not draft:
            result.mistakes.append(f"case {number}: no reply ({usage.error})")
            if len(result.mistakes) >= GIVE_UP_AFTER and not passed:
                result.lines.append(f"Stopped: {usage.error}.")
                return result
            continue
        passed += 1
        result.lines.append(f"They wrote: {case['message']}\n{draft.subject}\n{draft.message}\n"
                            f"(case study: {', '.join(draft.sources) or 'none'})\n")
    result.lines += [f"replies that passed the checks: {passed} of {len(REPLY_CASES)}",
                     _use(usages, "reply")]
    return result


def _history(case: dict[str, Any], now: datetime) -> Callable[[], dict[str, Any]]:
    closed = now - timedelta(days=case["days"])
    return lambda: {
        "past_deals": [{"name": case["deal"], "outcome": "won" if case["won"] else "lost",
                        "closed": f"{closed:%Y-%m-%d}",
                        "internal_lost_reason": case["lost_reason"]}],
        "recent_notes": [{"date": f"{closed:%Y-%m-%d}", "text": case["note"]}],
    }


def evaluate(claude: anthropic.Anthropic | None, model: str) -> list[Result]:
    results = [score_leads(None, model), find_case_studies()]
    if claude:
        results += [score_leads(claude, model), write_drafts(claude, model),
                    write_replies(claude, model)]
    return results
