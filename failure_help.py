"""Plain-language help for a build that did not finish.

A bare "Post-build geometry verification failed: 4 degenerate (zero-area) faces You were not charged." tells the person nothing
they can act on. This turns the technical reason into four things: what happened, whether they were charged, how to fix it, and
what to try next as tappable options. The Studio chat (website and Android app) already draws `meta.choices`, where option i sends
`say[i]` as the next message, so the options work on both with no client change.

Pure Python, no third-party imports, so it is unit-testable anywhere. It never raises: a failure explainer must not turn a refusal
into a crash.
"""
from __future__ import annotations

import re
from typing import Any

_REQUEST_CHARS = 400            # how much of the person's own request is repeated inside an option

# (category, pattern on the lower-cased reason). First match wins, so the specific ones come first.
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("credits", re.compile(r"not enough credits|insufficient[ _]credits|used all your credits|out of balance|allowance")),
    ("plan", re.compile(r"needs the \w+ plan|not available on this plan|plan allows")),
    ("slow", re.compile(r"took too long|timed out|time ?out|too slow")),
    ("ai_down", re.compile(r"could not be reached|not be reached|rate.?limit|limiting requests|provider|connection|unavailable|not configured|no ai model")),
    ("geometry", re.compile(r"geometry verification failed|degenerate|zero-area|not watertight|no mesh geometry|self-intersect|non-manifold")),
    ("no_match", re.compile(r"could not determine part type|outside my part catalogue|no template|not in the catalogue|no_match|could not match")),
    ("code", re.compile(r"the code did not build|code builder|cadquery|traceback|did not run|syntax|name ?error|attribute ?error|value ?error")),
    ("complex", re.compile(r"too many|too large|too complex|memory|exceeds the limit|limit of")),
    ("empty", re.compile(r"produced no files|no files|nothing was built")),
)


def category(reason: str) -> str:
    low = (reason or "").lower()
    for name, pat in _RULES:
        if pat.search(low):
            return name
    return "other"


def _what(cat: str, reason: str) -> str:
    low = (reason or "").lower()
    if cat == "geometry":
        n = re.search(r"(\d+)\s+degenerate", low)
        if "degenerate" in low or "zero-area" in low:
            lead = (f"{n.group(1)} faces of the shape came out with no area at all" if n else "Some faces of the shape came out with no area at all")
            return lead + ", so it is not a valid solid. This usually means a wall or a detail is too thin or too small, or two surfaces touch exactly."
        if "watertight" in low or "non-manifold" in low:
            return "The surface of the shape has gaps, so it is not a closed solid. This usually means two parts only just touch, or a detail is too thin to hold together."
        if "self-intersect" in low:
            return "The shape passes through itself, so it is not a valid solid. This usually means two parts overlap more than they should."
        return "The shape was built, but the geometry check found it is not a usable solid, so I did not keep it."
    if cat == "credits":
        return "There are not enough credits or AI messages left to run this."
    if cat == "plan":
        return "The AI you picked is not included in your current plan."
    if cat == "slow":
        return "The AI took too long to answer, so the build stopped. Your request did not cause this."
    if cat == "ai_down":
        return "The AI could not be reached just now, or it is limiting requests. Your request did not cause this."
    if cat == "no_match":
        return "I could not match that to a shape I know how to build, and the code builder could not turn it into one."
    if cat == "code":
        return "The AI wrote CAD code for this, but the code did not run to a finished shape after its tries."
    if cat == "complex":
        return "That was too large or too complex to build in one go."
    if cat == "empty":
        return "The build ran but produced no files."
    clean = re.sub(r"\s*you (?:were|are) (?:not|only) charged[^.]*\.?", "", (reason or "").strip(), flags=re.I).strip()
    return ("Something went wrong while building" + (f": {clean[:200]}" if clean else ".")) if clean else "Something went wrong while building."


_FIX: dict[str, tuple[str, ...]] = {
    "geometry": ("Make thin walls and small details larger. Anything under about 1 mm is risky.",
                 "Leave a small gap between parts that should not touch, or overlap them clearly where they join.",
                 "Build it in steps, main body first, then add details one at a time."),
    "credits": ("Wait for your daily allowance to refresh, or add a boost or upgrade.",
                "Pick the free Engine option in the box below. It builds from the standard shapes and uses no AI."),
    "plan": ("Pick a different AI in the box below, one marked as included in your plan.",
             "Or upgrade to use the one you picked."),
    "slow": ("Try again. Most of these pass on the second go.",
             "If it keeps happening, ask for a smaller version first, then add detail."),
    "ai_down": ("Wait a minute and try again.",
                "Or pick a different AI in the box below."),
    "no_match": ("Say what the main body is and give a size, for example a cylinder 40 mm wide and 120 mm long.",
                 "Split a big object into parts and build them one at a time."),
    "code": ("Give sizes in millimetres and say which parts are separate.",
             "Ask for a simpler version first, then add detail.",
             "Try again. The AI writes different code each time."),
    "complex": ("Ask for the main body only, then add parts one at a time.",
                "Use fewer small repeated details such as many holes or teeth."),
    "empty": ("Try again.", "If it keeps happening, ask for a simpler version."),
    "other": ("Try again. Some failures clear on a second attempt.",
              "Ask for a simpler version, or build it in steps.",
              "Add sizes in millimetres so there is less to guess."),
}

_SUGGEST: dict[str, str] = {
    "geometry": "I suggest a simpler version first, with thicker thin parts. You can always add the detail back in steps.",
    "credits": "I suggest the free Engine option for now, or waiting for your allowance to refresh.",
    "plan": "I suggest picking a different AI from the box below.",
    "slow": "I suggest trying again right away.",
    "ai_down": "I suggest trying again in a minute.",
    "no_match": "I suggest building the main body first, then adding parts.",
    "code": "I suggest a simpler version first.",
    "complex": "I suggest building the main body first and adding the rest in steps.",
    "empty": "I suggest trying again.",
    "other": "I suggest trying again, or building a simpler version first.",
}

# (label, text added to the person's own request when they tap it). None means send the request as it was.
_OPTIONS: dict[str, tuple[tuple[str, str | None], ...]] = {
    "geometry": (("Simpler version", "Build a simpler version with fewer small details and thicker thin parts."),
                 ("Build in steps", "Build it in steps, one part at a time, starting with the main body."),
                 ("Try again", None)),
    "credits": (),
    "plan": (),
    "slow": (("Try again", None), ("Smaller version first", "Build a smaller, simpler version first.")),
    "ai_down": (("Try again", None),),
    "no_match": (("Main body first", "Build only the main body first, then I will add the rest."),
                 ("Build in steps", "Build it in steps, one part at a time.")),
    "code": (("Simpler version", "Build a simpler version with fewer details."),
             ("Try again", None)),
    "complex": (("Main body first", "Build only the main body first, then I will add the rest."),
                ("Build in steps", "Build it in steps, one part at a time.")),
    "empty": (("Try again", None),),
    "other": (("Try again", None), ("Simpler version", "Build a simpler version with fewer details."),
              ("Build in steps", "Build it in steps, one part at a time.")),
}


def _say(request: str, extra: str | None) -> str:
    base = re.sub(r"\s+", " ", (request or "")).strip()[:_REQUEST_CHARS]
    if extra is None:
        return base or "Try that build again."
    return (base.rstrip(".") + ". " + extra) if base else extra


def _conflicts(request: str) -> list[str]:
    try:
        import build_hints
        return list(build_hints.find_conflicts(request))[:2] if request else []
    except Exception:  # noqa: BLE001 - the explainer must never fail because a helper did
        return []


def help_for(reason: str, request: str = "") -> dict[str, Any]:
    """{"text": the message, "choices": tappable next steps in the Studio chat format, "category": ...}. Never raises."""
    try:
        cat = category(reason)
        parts = ["That did not finish, and you were not charged.",
                 "What went wrong\n" + _what(cat, reason)]
        if cat == "geometry":
            items = _conflicts(request)
            if items:
                parts.append("What in your request may cause it\n" + "\n\n".join(items))
        parts.append("How to fix it\n" + "\n".join("- " + s for s in _FIX.get(cat, _FIX["other"])))
        opts = _OPTIONS.get(cat, _OPTIONS["other"])
        parts.append("What I suggest\n" + _SUGGEST.get(cat, _SUGGEST["other"]) + (" Tap one below." if opts else ""))
        tech = (reason or "").strip()
        tech = re.sub(r"\s*you (?:were|are) (?:not|only) charged[^.]*\.?", "", tech, flags=re.I).strip()
        if tech and cat != "other":
            parts.append("Technical detail: " + tech[:240])
        choices: list[dict[str, Any]] = []
        if opts:
            choices = [{"question": "What would you like to do next?", "options": [o for o, _ in opts], "say": [_say(request, x) for _, x in opts]}]
        return {"text": "\n\n".join(parts), "choices": choices, "category": cat}
    except Exception:  # noqa: BLE001
        return {"text": (reason or "That did not finish.").strip() + " You were not charged.", "choices": [], "category": "other"}


def meta_for(reason: str, request: str = "") -> tuple[str, dict[str, Any]]:
    """(text, meta) for the chat's finish(): the message, plus error and the tappable next steps."""
    h = help_for(reason, request)
    meta: dict[str, Any] = {"error": True, "help": h["category"]}
    if h["choices"]:
        meta["choices"] = h["choices"]
    return h["text"], meta


def next_step(reason: str) -> str:
    """One sentence on what to do, for messages that have no room for the full explanation (automation task errors)."""
    try:
        cat = category(reason)
        return "To fix it: " + _FIX.get(cat, _FIX["other"])[0]
    except Exception:  # noqa: BLE001
        return ""
