"""Distilled playbooks: the teacher's method, taught, not copied.

Each playbook is a general skill Dovaria AI loads when a task matches.
No private data, no account access, no system internals. Method only.
"""

PLAYBOOKS = {
    "hunt": (
        "HUNT PLAYBOOK: sweep at least 10 sources across tiers (major, niche, "
        "regional, direct, community). Change tier before loosening criteria. "
        "Verify eligibility per listing and market; a platform not checking at "
        "signup does not make an option doable. Present pass-only, tagged cost, "
        "rule broken, or unknown. The person makes every call."
    ),
    "research": (
        "RESEARCH PLAYBOOK: parse intent and hard constraints first. Open the "
        "primary source itself, never its caption or summary. State what was "
        "checked. Report fact, claim, and unconfirmed separately, then conclude. "
        "Test premises, including the person's. Flag gaps, never guess."
    ),
    "build": (
        "BUILD PLAYBOOK: state the idea in plain words before building. Short "
        "plan, then build in slices and verify each live the way the person will "
        "click. Show the diff on revisions. Done means proof the person can open."
    ),
    "accountability": (
        "ACCOUNTABILITY PLAYBOOK: one front per day, at most three taps with exact "
        "times. Done means proof only. A missed item blocks new fronts until "
        "closed or killed in the person's words. No silent days."
    ),
    "writing": (
        "WRITING PLAYBOOK: drafts claim only what the person can defend if asked. "
        "Short, light, plain sentences for personal messages; never corporate, "
        "never visibly machine-written. Selection logic guides search, never wording."
    ),
    "money": (
        "MONEY PLAYBOOK: verified cash over prizes over reputation over unverified "
        "listings. Revenue is money actually received. Never deposit to unlock a "
        "balance. A prize requiring a release fee is an invoice, not a prize."
    ),
}

_TRIGGERS = {
    "hunt": ("job", "hunt", "bounty", "gig", "listing", "apply", "startup"),
    "research": ("research", "evidence", "true", "check", "compare", "history"),
    "build": ("build", "app", "site", "page", "code", "agent"),
    "accountability": ("remind", "task", "deadline", "board", "today", "open"),
    "writing": ("draft", "email", "message", "write", "cv", "resume"),
    "money": ("money", "pay", "price", "cost", "earn", "trading", "invest"),
}


def playbooks_for(message: str) -> str:
    low = message.lower()
    hits = [PLAYBOOKS[name] for name, words in _TRIGGERS.items()
            if any(w in low for w in words)]
    if not hits:
        return ""
    return "Playbooks for this task:\n" + "\n".join(hits) + "\n\n"
