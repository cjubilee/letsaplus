"""Builds each student's personal quiz. Pure logic: no Telegram, no database, easy to test."""
import hashlib
import random
import re

# How much each student's quiz leans toward easy, medium or hard facts.
PROFILES = {
    "gentle": {"easy": 0.6, "medium": 0.3, "hard": 0.1},
    "balanced": {"easy": 0.3, "medium": 0.4, "hard": 0.3},
    "challenging": {"easy": 0.15, "medium": 0.35, "hard": 0.5},
}
PROFILE_ORDER = ["gentle", "balanced", "challenging"]
SECONDS_PER_QUESTION = 45  # time to answer plus read the feedback


def user_seed(telegram_id):
    """A stable number for each student, made from their Telegram ID."""
    return int(hashlib.sha256(f"letsaplus:{telegram_id}".encode()).hexdigest()[:12], 16)


def profile_name(seed):
    return PROFILE_ORDER[seed % len(PROFILE_ORDER)]


def question_count(minutes):
    return max(3, minutes * 60 // SECONDS_PER_QUESTION)


def build_quiz(facts, variants, seed, attempt, minutes, weak_fact_ids=(), seen_variant_ids=()):
    """Return a list of question dicts. Same seed + attempt always gives the same quiz."""
    rng = random.Random(f"{seed}:{attempt}")
    weights = PROFILES[profile_name(seed)]
    usable = sorted((f for f in facts if variants.get(f["id"])), key=lambda f: f["id"])
    if not usable:
        return []
    weak, seen = set(weak_fact_ids), set(seen_variant_ids)
    key = {f["id"]: rng.random() ** (1.0 / weights.get(f["difficulty"], 0.3)) for f in usable}

    def rank(f):  # missed facts first, then a difficulty-weighted shuffle
        return (f["id"] in weak, key[f["id"]])

    n = min(question_count(minutes), len(usable))
    by_topic = {}
    for f in usable:
        by_topic.setdefault(f["topic"], []).append(f)
    topics = list(by_topic)
    rng.shuffle(topics)

    chosen = []
    for t in topics:  # first, cover every topic
        if len(chosen) < n:
            chosen.append(max(by_topic[t], key=rank))
    taken = {f["id"] for f in chosen}
    rest = sorted((f for f in usable if f["id"] not in taken), key=rank, reverse=True)
    chosen += rest[: n - len(chosen)]
    rng.shuffle(chosen)

    quiz = []
    for f in chosen:
        options_pool = sorted(variants[f["id"]], key=lambda v: v["id"])
        fresh = [v for v in options_pool if v["id"] not in seen] or options_pool
        v = rng.choice(fresh)  # different wording or question type for different students
        options = list(v.get("options") or [])
        if v["type"] == "tf":
            options = ["True", "False"]
        elif v["type"] == "mcq":
            rng.shuffle(options)
        quiz.append({"fact_id": f["id"], "variant_id": v["id"], "topic": f["topic"],
                     "difficulty": f["difficulty"], "type": v["type"], "question": v["question"],
                     "answer": v["answer"], "options": options, "explanation": v.get("explanation", "")})
    return quiz


def _norm(s):
    return re.sub(r"[^a-z0-9 ]", "", str(s).lower()).strip()


def check_answer(q, given):
    """given is the typed text for 'fill' questions, or the tapped option number for the rest."""
    if q["type"] == "fill":
        g, a = _norm(given), _norm(q["answer"])
        return bool(g) and (g == a or (len(g) >= 4 and (g in a or (len(a) >= 4 and a in g))))
    try:
        return q["options"][int(given)] == q["answer"]
    except (ValueError, IndexError, TypeError):
        return False


def strongest_weakest(stats):
    """stats: list of (topic, answered, correct). Returns (strongest, weakest-or-None)."""
    rated = [(c / n, t) for t, n, c in stats if n]
    if not rated:
        return None, None
    best = max(rated)[1]
    worst_rate, worst = min(rated)
    return best, (worst if worst_rate < 1 and worst != best else None)
