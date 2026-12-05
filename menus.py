"""Every button the student can tap. Change labels here without touching the logic."""
from telegram import InlineKeyboardButton, InlineKeyboardMarkup as M


def btn(text, data):
    return InlineKeyboardButton(text, callback_data=data)


def _cut(s, n=55):
    return s if len(s) <= n else s[: n - 1] + "…"


HOME = btn("🏠 Home", "m:home")


def main_menu():
    return M([
        [btn("📤 Send slides", "m:upload"), btn("📚 My subjects", "m:subjects")],
        [btn("📄 Summary", "m:summary"), btn("✍️ Start studying", "m:study")],
        [btn("🗂️ Course outline", "m:outline")],
        [btn("🧩 Make a trail", "m:trail"), btn("▶️ Continue", "m:continue")],
        [btn("📊 My progress", "m:progress"), btn("🔔 Reminders", "m:remind")],
        [btn("❓ Help", "m:help"), btn("🗑️ Delete my data", "m:delete")],
    ])


def home_only():
    return M([[HOME]])


def upload_menu():
    return M([[btn("📤 Send slides", "m:upload")], [HOME]])


def time_menu():
    return M([[btn(f"{m} min", f"t:{m}") for m in (15, 30, 45, 60)], [HOME]])


def subject_picker(subjects, picked):
    rows = [[btn(("✅ " if s["id"] in picked else "⬜ ") + _cut(s["name"]), f"s:{s['id']}")] for s in subjects]
    rows.append([btn("▶️ Start quiz", "go")])
    rows.append([HOME])
    return M(rows)


def subject_list(subjects, prefix):
    return M([[btn(_cut(s["name"]), f"{prefix}:{s['id']}")] for s in subjects] + [[HOME]])


def length_menu(subject_id):
    return M([[btn("Short", f"sl:{subject_id}:short"), btn("Medium", f"sl:{subject_id}:medium"),
               btn("Detailed", f"sl:{subject_id}:long")], [HOME]])


def after_upload(subject_id, outlines=()):
    rows = [[btn("📄 Summary", f"sum:{subject_id}"), btn("✍️ Start quiz", "m:study")]]
    rows += [[btn("🔗 Link to " + _cut(o["course"] or o["name"], 30), f"lk:{o['id']}:{subject_id}")] for o in outlines[:3]]
    return M(rows + [[HOME]])


def question_keyboard(q):
    rows = [[btn(f"{'ABCD'[i] if q['type'] == 'mcq' else ''} {_cut(o)}".strip(), f"a:{i}")]
            for i, o in enumerate(q["options"])]
    rows.append([btn("⏭️ Skip", "q:skip"), btn("⏹️ Stop", "q:stop")])
    return M(rows)


def after_quiz():
    return M([[btn("🔁 Try again", "m:study"), btn("📊 Progress", "m:progress")], [HOME]])


def delete_confirm():
    return M([[btn("⚠️ Yes, delete everything", "m:delete_yes")], [btn("Cancel", "m:home")]])


# ---------- course outline ----------
def outline_home(outlines):
    rows = [[btn(_cut("🗂️ " + (o["course"] or o["name"])), f"o:view:{o['id']}")] for o in outlines]
    return M(rows + [[btn("📤 Upload an outline", "o:new")], [HOME]])


def outline_view(oid):
    return M([[btn("📝 Notes by topic", f"o:topics:{oid}")],
              [btn("📄 Short summary of all", f"o:all:{oid}:short"), btn("📚 Full summary of all", f"o:all:{oid}:full")],
              [btn("🔗 Link my slides", f"o:link:{oid}"), btn("🤝 My shared notes", f"o:mine:{oid}")],
              [btn("🗑️ Remove outline", f"o:del:{oid}")],
              [btn("⬅️ Outlines", "m:outline"), HOME]])


def topic_list(oid, topics):
    rows = [[btn(("✅ " if t["slides"] else "⬜ ") + _cut(t["title"]), f"o:t:{oid}:{t['id']}")] for t in topics]
    return M(rows + [[btn("⬅️ Back", f"o:view:{oid}")]])


def topic_screen(oid, tid, has_slides):
    rows = []
    if has_slides:
        rows += [[btn("📄 Short notes", f"o:n:{oid}:{tid}:short:s"), btn("📚 Full notes", f"o:n:{oid}:{tid}:full:s")],
                 [btn("✍️ Quiz me on this", f"o:q:{oid}:{tid}")]]
    rows += [[btn("🌐 General notes (not from your lecturer)", f"o:n:{oid}:{tid}:short:g")],
             [btn("🤝 Classmates’ notes", f"o:peers:{oid}:{tid}")],
             [btn("⬅️ Topics", f"o:topics:{oid}")]]
    return M(rows)


def notes_actions(oid, tid, kind, src):
    rows = []
    if tid and kind in ("short", "full"):
        other = "full" if kind == "short" else "short"
        rows.append([btn("📚 Full version" if kind == "short" else "📄 Short version", f"o:n:{oid}:{tid}:{other}:{src}")])
    if src == "s" and tid and kind in ("short", "full"):
        rows.append([btn("🤝 Share with classmates", f"o:share:{oid}:{tid}:{kind}")])
    rows.append([btn("📎 Word file", f"o:doc:{oid}:{tid}:{kind}:{src}")])
    rows.append([btn("⬅️ Back", f"o:t:{oid}:{tid}" if tid else f"o:view:{oid}"), HOME])
    return M(rows)


def link_picker(oid, subjects):
    rows = [[btn(("✅ " if s["outline_id"] == oid else "⬜ ") + _cut(s["name"]), f"lk:{oid}:{s['id']}")] for s in subjects]
    return M(rows + [[btn("⬅️ Back", f"o:view:{oid}")]])


def after_link(oid):
    return M([[btn("📝 Notes by topic", f"o:topics:{oid}"), btn("✍️ Start quiz", "m:study")],
              [btn("🔗 Link more", f"o:link:{oid}"), HOME]])


def delete_outline_confirm(oid):
    return M([[btn("⚠️ Yes, remove it", f"o:delyes:{oid}")], [btn("Cancel", f"o:view:{oid}")]])


# ---------- sharing and classmates' notes ----------
def share_confirm(oid, tid, kind):
    return M([[btn("✅ Yes, share", f"o:shareyes:{oid}:{tid}:{kind}")], [btn("Cancel", f"o:t:{oid}:{tid}")]])


def after_share(oid):
    return M([[btn("🤝 My shared notes", f"o:mine:{oid}")], [btn("⬅️ Outline", f"o:view:{oid}"), HOME]])


def my_shared(oid, notes):
    rows = [[btn(_cut(f"🗑️ Stop sharing: {n['topic_title']} ({n['kind']})", 60), f"o:unshare:{n['id']}:{oid}")] for n in notes]
    return M(rows + [[btn("⬅️ Outline", f"o:view:{oid}"), HOME]])


def peer_list(oid, tid, notes):
    rows = [[btn(_cut(f"{n['kind'].title()} notes · 👍 {n['helpful']}", 50), f"o:pn:{n['id']}:{oid}:{tid}")] for n in notes]
    rows.append([btn("🧩 Combine and rephrase (AI)", f"o:pmix:{oid}:{tid}")])
    return M(rows + [[btn("⬅️ Back", f"o:t:{oid}:{tid}")]])


def peer_actions(nid, oid, tid):
    return M([[btn("👍 Helpful", f"o:pv:{nid}:{oid}:{tid}:h"), btn("🚩 Report", f"o:pv:{nid}:{oid}:{tid}:r")],
              [btn("✨ Rephrase simply (AI)", f"o:prp:{nid}:{oid}:{tid}")],
              [btn("⬅️ Back", f"o:peers:{oid}:{tid}"), HOME]])


def peer_back(oid, tid):
    return M([[btn("⬅️ Classmates’ notes", f"o:peers:{oid}:{tid}"), HOME]])
