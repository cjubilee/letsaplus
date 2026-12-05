"""Course outline logic: finding topics, matching slides to topics, splitting long notes, writing Word files.
Pure Python (no Telegram, no database), so it is easy to test."""
import io
import re
import zipfile
from xml.sax.saxutils import escape

STOP = set("""about above after again also another because been before being between both cannot could does doing during each
from have having here into just more most much must only other over same should some such than that their them then there
these they this those through under until very were what when where which while will with without would your yours
week unit chapter module topic lecture lesson session part""".split())
TOPIC_RE = re.compile(r"^(week|unit|chapter|module|topic|lecture|lesson|session|part)\s*[\divxl]+\b", re.I)
NUM_RE = re.compile(r"^\d+[.)]\s+\S")
SUB_RE = re.compile(r"^(\d+\.\d+[.)]?\s+|[-•*–·]\s+|[a-z][.)]\s+)\S")
NUM_PREFIX = re.compile(r"^(\d+(\.\d+)*[.)]?|[-•*–·]|[a-z][.)])\s+")
MIN_SCORE = 1.0

def _stem(w):
    for suf in ("ing", "ers", "er", "ed", "es", "s", "ly"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            w = w[: -len(suf)]
            break
    return w[:-1] if w.endswith("e") and len(w) > 4 else w


def tokens(text):
    return {_stem(w) for w in re.findall(r"[a-z][a-z0-9]{3,}", text.lower()) if w not in STOP}


def parse_outline_offline(text, max_topics=30):
    """Simple rules for finding topics: 'Week 1: ...', '1. ...', 'Unit 2 ...'. Bullets under a topic become keywords."""
    lines = [re.sub(r"\s+", " ", l).strip() for l in text.splitlines()]
    lines = [l for l in lines if l]
    topics, course, i = [], "", 0
    while i < len(lines):
        l = lines[i]
        i += 1
        if len(l) < 3 or len(l) > 140:
            continue
        is_topic, is_num = TOPIC_RE.match(l), NUM_RE.match(l)
        if is_topic or is_num:
            title = l.rstrip(":;,. ") if is_topic else NUM_PREFIX.sub("", l).rstrip(":;,. ")
            nxt = lines[i] if i < len(lines) else ""
            if is_topic and len(l) <= 12 and nxt and len(nxt) <= 100 and not (TOPIC_RE.match(nxt) or NUM_RE.match(nxt) or SUB_RE.match(nxt)):
                title += ": " + nxt
                i += 1
            topics.append({"title": title[:100], "keywords": []})
        elif topics and SUB_RE.match(l):
            if len(topics[-1]["keywords"]) < 8:
                topics[-1]["keywords"].append(NUM_PREFIX.sub("", l)[:60])
        elif not topics and not course and len(l) <= 100:
            course = l.rstrip(":")
    if len(topics) < 2:  # a plain list of short lines
        topics = [{"title": l[:100], "keywords": []} for l in lines[1:] if 3 <= len(l) <= 80 and not l.endswith(".")][:20]
        if len(topics) < 2:
            topics = []
    return {"course": course or "Course outline", "topics": topics[:max_topics]}


def make_matcher(topics, texts=(), course=""):
    """topics: list of {'id', 'title', 'keywords'}; texts: the student's slides; course: the course name.
    Words from the course name are ignored (they appear everywhere), and words found in most slides count less.
    Returns match(text) -> topic id or None."""
    ignore = tokens(course)
    docs = [tokens(t) for t in texts]
    n = len(docs)

    def weight(w):
        return 1.0 - 0.8 * sum(w in d for d in docs) / n if n else 1.0
    prepared = []
    for t in topics:
        title = tokens(t["title"]) - ignore
        prepared.append((t["id"], title, (tokens(" ".join(t.get("keywords") or [])) - ignore) - title))

    def match(text):
        words, best, best_score = tokens(text), None, 0.0
        for tid, title, keys in prepared:
            score = sum(2 * weight(w) for w in title & words) + sum(weight(w) for w in keys & words)
            if score > best_score:
                best, best_score = tid, score
        return best if best_score >= MIN_SCORE else None
    return match


def chunk_text(text, limit=3800):
    """Split long text into pieces that fit in one Telegram message, cutting at paragraph or line breaks."""
    out, cur = [], ""
    for para in re.split(r"\n\s*\n", text.strip()):
        while len(para) > limit:
            cut = para.rfind("\n", 0, limit)
            cut = cut if cut > 0 else para.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:cut].strip())
            para = para[cut:].strip()
        if not para:
            continue
        if cur and len(cur) + 2 + len(para) > limit:
            out.append(cur)
            cur = ""
        cur = cur + "\n\n" + para if cur else para
    if cur:
        out.append(cur)
    return out or [""]


def make_docx(title, text):
    """A simple Word file. Lines starting with '## ' become bold headings."""
    def clean(s):
        return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s))

    def para(s, bold=False):
        return f'<w:p><w:r>{"<w:rPr><w:b/></w:rPr>" if bold else ""}<w:t xml:space="preserve">{clean(s)}</w:t></w:r></w:p>'
    body = para(title, True)
    for line in text.splitlines():
        body += para(line[3:], True) if line.startswith("## ") else para(line)
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    types = (head + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="xml" ContentType="application/xml"/>'
             '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
    rels = (head + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
    doc = (head + '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + body + "</w:body></w:document>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", doc)
    return buf.getvalue()


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"\+?\d[\d\s().-]{7,}\d")


def scrub(text):
    """Remove emails and long numbers (phone numbers, student IDs) before notes are shared."""
    return PHONE_RE.sub("[number removed]", EMAIL_RE.sub("[email removed]", text))


def topic_similarity(title_a, title_b, course_a="", course_b=""):
    """0 to 1.2: how alike two topic titles are (ignores 'Week 2' and 'Unit 4'), plus a bonus for the same course."""
    a, b = tokens(title_a), tokens(title_b)
    if not a or not b:
        return 0.0
    ca, cb = tokens(course_a), tokens(course_b)
    bonus = 0.2 if ca and cb and len(ca & cb) / len(ca | cb) >= 0.5 else 0.0
    return len(a & b) / len(a | b) + bonus
