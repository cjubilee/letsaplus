"""Turns slide text into a fact bank (facts + question variants) and summaries.
Tries free AI services in order (Gemini, then Groq, then optional Claude). If none work or no keys are set,
it falls back to simple offline questions, so the bot always works."""
import json
import logging
import os
import random
import re
import urllib.request

log = logging.getLogger(__name__)

CHUNK_CHARS = int(os.getenv("AI_CHUNK_CHARS", "8000"))
MAX_CHUNKS = int(os.getenv("AI_MAX_CHUNKS", "12"))  # cost and rate-limit control
SUMMARY_CHARS = int(os.getenv("SUMMARY_CHARS", "30000"))
KEYS = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}

FACT_PROMPT = """You make study questions from lecture slides. Using ONLY the slide text below, return a JSON array
of up to 12 items and nothing else. Each item:
{{"topic": "short topic name", "difficulty": "easy" | "medium" | "hard", "fact": "one sentence key fact",
 "variants": [
  {{"type": "mcq", "question": "...", "options": ["4 options, one correct"], "answer": "exact text of the correct option", "explanation": "one line"}},
  {{"type": "tf", "question": "a statement", "answer": "True" or "False", "explanation": "one line"}},
  {{"type": "fill", "question": "a sentence with _____ for the missing word", "answer": "short word or phrase", "explanation": "one line"}}
 ]}}
Give 2 or 3 variants per fact, each worded differently. Slide text:
{text}"""

OUTLINE_PROMPT = """Read this course outline and return ONLY JSON: {{"course": "course title", "topics": [{{"title": "topic title (keep any Week or Unit number)", "keywords": ["3 to 8 key terms from that topic"]}}]}}
List the topics in order, at most 30. Outline text:
{text}"""
NOTES_PROMPT = """You are writing study notes for a student. Use ONLY the lecture slide text below and add nothing that is not in it.
Topic: {title}
Write {size}. Plain words, no jargon. If the text barely covers the topic, say so in one line.

Slide text:
{text}"""
GENERAL_PROMPT = """Write {size} on the topic "{title}" from the course "{course}", using general knowledge. Plain words, no jargon. Be accurate, and say when something differs between textbooks."""
NOTE_SIZES = {"brief": "one or two short sentences", "short": "at most 5 short bullet points",
              "full": "clear study notes of 300 to 450 words: a one-line overview, key terms with simple definitions, the main points, and a short \"remember this\" list"}

SUMMARY_SIZES = {"short": "3 short bullet points", "medium": "about 8 bullet points", "long": "a detailed summary of about 15 bullet points"}


def _post_json(url, payload, headers, timeout=90):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "LetsAPlus/1.0", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _gemini(prompt, max_tokens):
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    data = _post_json(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                      {"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"maxOutputTokens": max(max_tokens, 8192)}},
                      {"x-goog-api-key": os.environ["GEMINI_API_KEY"]})
    return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])


def _groq(prompt, max_tokens):
    data = _post_json("https://api.groq.com/openai/v1/chat/completions",
                      {"model": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"), "max_tokens": max_tokens,
                       "temperature": 0.4, "messages": [{"role": "user", "content": prompt}]},
                      {"Authorization": "Bearer " + os.environ["GROQ_API_KEY"]})
    return data["choices"][0]["message"]["content"]


def _anthropic(prompt, max_tokens):
    data = _post_json("https://api.anthropic.com/v1/messages",
                      {"model": os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5"), "max_tokens": max_tokens,
                       "messages": [{"role": "user", "content": prompt}]},
                      {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
    return "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text")


def providers():
    """AI services that have a key set, in the order we try them (change with AI_PROVIDERS)."""
    order = [p.strip() for p in os.getenv("AI_PROVIDERS", "gemini,groq,anthropic").split(",")]
    return [p for p in order if p in KEYS and os.getenv(KEYS[p])]


def ask(prompt, max_tokens=3000):
    """Ask the first AI service that works. Never logs slide text."""
    funcs = {"gemini": _gemini, "groq": _groq, "anthropic": _anthropic}
    for name in providers():
        try:
            return funcs[name](prompt, max_tokens)
        except Exception as e:  # rate limit, network, bad key...
            log.warning("AI service %s failed (%s). Trying the next one.", name, e)
    raise RuntimeError("No AI service answered")


def _parse_json(raw):
    raw = re.sub(r"```(?:json)?", "", raw)
    return json.loads(raw[raw.index("["): raw.rindex("]") + 1])


def _clean_variant(v):
    t, q, a = v.get("type"), str(v.get("question", "")).strip(), str(v.get("answer", "")).strip()
    if t not in ("mcq", "tf", "fill") or not q or not a:
        return None
    opts = [str(o).strip() for o in v.get("options", [])] if t == "mcq" else []
    if t == "mcq" and (len(set(opts)) < 3 or a not in opts):
        return None
    if t == "tf":
        a = "True" if a.lower().startswith("t") else "False"
    return {"type": t, "question": q, "answer": a, "options": opts, "explanation": str(v.get("explanation", "")).strip()}


def _clean_item(it):
    fact = str(it.get("fact", "")).strip()
    topic = str(it.get("topic", "General")).strip()[:40] or "General"
    diff = it.get("difficulty") if it.get("difficulty") in ("easy", "medium", "hard") else "medium"
    variants = [x for x in (_clean_variant(v) for v in it.get("variants", []) if isinstance(v, dict)) if x]
    return {"topic": topic, "difficulty": diff, "fact": fact, "variants": variants} if fact and variants else None


def _chunks(slide_texts):
    text = "\n\n".join(f"[Slide {i + 1}] {t}" for i, t in enumerate(slide_texts))
    parts = [text[i: i + CHUNK_CHARS] for i in range(0, len(text), CHUNK_CHARS)]
    if len(parts) <= MAX_CHUNKS:
        return parts
    if MAX_CHUNKS < 2:
        return parts[:1]
    last = len(parts) - 1  # sample evenly, always including the first and the last part
    return [parts[round(i * last / (MAX_CHUNKS - 1))] for i in range(MAX_CHUNKS)]


def build_fact_bank(slide_texts):
    if not providers():
        return simple_fact_bank(slide_texts)
    items = []
    for chunk in _chunks(slide_texts):
        try:
            data = _parse_json(ask(FACT_PROMPT.format(text=chunk), 6000))
            items += [c for c in (_clean_item(x) for x in data if isinstance(x, dict)) if c]
        except Exception:  # one bad chunk should not break the whole upload
            continue
    return items or simple_fact_bank(slide_texts)


def summarize(text, length="medium"):
    if providers():
        try:
            return ask(f"Summarize these lecture slides as {SUMMARY_SIZES[length]}. Plain words, no jargon.\n\n"
                       f"{text[:SUMMARY_CHARS]}", 2000)
        except Exception:
            pass
    count = {"short": 3, "medium": 8, "long": 15}[length]
    return "\n".join("• " + x for x in _sentences(text)[:count]) or "I couldn't find enough text to summarize."


def parse_outline(text):
    """Course outline -> {'course', 'topics'} from an AI service, or None (the caller then uses simple rules)."""
    if not providers():
        return None
    try:
        raw = ask(OUTLINE_PROMPT.format(text=text[:12000]), 3000)
        data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
        topics = []
        for t in data.get("topics", [])[:30]:
            title = str(t.get("title", "")).strip()[:100]
            if title:
                topics.append({"title": title, "keywords": [str(k).strip()[:40] for k in t.get("keywords", [])][:8]})
        if len(topics) >= 2:
            return {"course": str(data.get("course", "")).strip()[:80] or "Course outline", "topics": topics}
    except Exception:
        pass
    return None


def extractive_notes(text, kind):
    n = {"brief": 2, "short": 4}.get(kind, 12)
    return "\n".join("• " + x for x in _sentences(text)[:n]) or "I couldn’t find enough text for notes."


def topic_notes(title, text, kind):
    """Notes built only from the lecturer's slide text. Returns (notes, used_ai)."""
    if providers():
        try:
            return ask(NOTES_PROMPT.format(title=title, size=NOTE_SIZES[kind], text=text[:SUMMARY_CHARS]), 2500).strip(), True
        except Exception:
            pass
    return extractive_notes(text, kind), False


def general_notes(title, course, kind):
    """General-knowledge notes, NOT from the lecturer. Returns text, or None if no AI service answers."""
    if not providers():
        return None
    try:
        return ask(GENERAL_PROMPT.format(size=NOTE_SIZES[kind], title=title, course=course), 2500).strip()
    except Exception:
        return None


COMBINE_PROMPT = """Below are study notes on the topic "{title}", written by students. Combine them into one clear set of notes, in your own words.
Use ONLY facts that appear in the notes and add nothing new. If the notes disagree, point that out in one line. Plain words, at most about 300 words.

{notes}"""


def combine_shared(title, texts):
    """Rephrase and merge classmates' shared notes. Returns (notes, used_ai); without AI it returns the first note."""
    if providers():
        try:
            joined = "\n\n---\n\n".join(t[:4000] for t in texts[:3])
            return ask(COMBINE_PROMPT.format(title=title, notes=joined), 2000).strip(), True
        except Exception:
            pass
    return texts[0], False


# ---------- offline fallback ----------
def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if 40 <= len(s.strip()) <= 220]


def _keyword(sentence):
    words = re.findall(r"[A-Za-z][A-Za-z\-]{5,}", sentence)
    return max(words, key=len) if words else None


def simple_fact_bank(slide_texts, limit=40):
    rng = random.Random(7)
    pool = []
    for i, text in enumerate(slide_texts):
        group = f"Slides {i // 5 * 5 + 1}-{i // 5 * 5 + 5}"
        for s in _sentences(text):
            kw = _keyword(s)
            if kw:
                pool.append((s, kw, group))
    rng.shuffle(pool)
    pool = pool[:limit]
    words = sorted({kw for _, kw, _ in pool})
    items = []
    for s, kw, group in pool:
        blank, note = s.replace(kw, "_____", 1), f"Slides say: {s}"[:200]
        variants = [{"type": "fill", "question": blank, "answer": kw, "options": [], "explanation": note}]
        others = [w for w in words if w.lower() != kw.lower()]
        if len(others) >= 3:
            opts = rng.sample(others, 3) + [kw]
            rng.shuffle(opts)
            variants.append({"type": "mcq", "question": blank, "answer": kw, "options": opts, "explanation": note})
        if others:
            if rng.random() < 0.5:
                variants.append({"type": "tf", "question": s, "answer": "True", "options": [], "explanation": note})
            else:
                variants.append({"type": "tf", "question": s.replace(kw, rng.choice(others), 1),
                                 "answer": "False", "options": [], "explanation": note})
        diff = "easy" if len(kw) < 8 else "medium" if len(kw) < 11 else "hard"
        items.append({"topic": group, "difficulty": diff, "fact": s, "variants": variants})
    return items
