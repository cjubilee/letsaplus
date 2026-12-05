"""All the bot's screens and actions. Read top to bottom: menu, upload, study setup, quiz, results."""
import asyncio
import json
import os
import re
import shutil
import tempfile
import time
from datetime import date
from pathlib import Path

from telegram import BotCommand, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

import menus
import db as store
import ai
import intro
import outline
import quiz
import slides

QUESTION_SECONDS = int(os.getenv("QUESTION_SECONDS", "30"))
TICK_SECONDS = 5  # how often the countdown message updates (Telegram limits edits)
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "20"))
LOCKS = {}  # one lock per chat so a tap and a timeout can't both grade the same question

PRIVACY = (
    "🔒 Your privacy:\n"
    "• I keep the text of your slides and outlines, your notes and your scores, nothing else. Other students can't see them unless you choose to share notes (never your files), and then without your name.\n"
    "• To make questions, slide text is sent to an AI service. Free AI services may use what they receive to "
    "improve their products, so only send study material, nothing private.\n"
    "• Telegram bot chats aren't end-to-end encrypted.\n"
    "• Study mode pauses my reminders, but Telegram can't lock your phone.\n"
    "• Erase everything anytime with 🗑️ Delete my data (old backups clear out within about a week)."
)
HELP = (
    "How it works:\n1. 📤 Send a PDF, Word or PowerPoint file\n2. ✍️ Pick your study time and subjects (two or more makes a trail 🧩)\n"
    "3. Answer timed questions\n4. 📊 See how you did\n\n🗂️ Course outline: upload your outline to get notes for each topic, plus a short or full summary of everything.\n"
    "🤝 Sharing is optional: notes you share help classmates, appear without your name, and you can remove them anytime.\n"
    "Stopped halfway? Tap ▶️ Continue.\n"
    "Typed shortcuts also work: /menu /continue /progress /stop /help /deletemydata\n\n" + PRIVACY
)


async def set_commands(app):
    await app.bot.set_my_commands([
        BotCommand("menu", "Open the main menu"), BotCommand("outline", "Course outline and notes"),
        BotCommand("continue", "Pick up where you left off"),
        BotCommand("progress", "See your progress"), BotCommand("stop", "Pause your quiz"),
        BotCommand("help", "How it works"), BotCommand("deletemydata", "Erase all my data"),
    ])


async def show(update: Update, text, markup=None):
    """Edit the current menu message if the student tapped a button, otherwise send a new message."""
    q = update.callback_query
    if q:
        try:
            await q.edit_message_text(text, reply_markup=markup)
            return
        except BadRequest as e:
            if "not modified" in str(e).lower():
                return
        await q.message.reply_text(text, reply_markup=markup)
    else:
        await update.effective_message.reply_text(text, reply_markup=markup)


# ---------- main menu ----------
async def start(update, context):
    u = update.effective_user
    is_new = store.upsert_user(u.id, u.first_name or "")
    text = intro.build_intro(u.first_name, quiz.user_seed(u.id), date.today().toordinal(),
                             store.user_snapshot(u.id), is_new)
    if is_new:  # the privacy notes are never varied or skipped for new students
        text += "\n\n" + PRIVACY
    await show(update, text, menus.main_menu())


async def home(update, context):
    await show(update, "What would you like to do?", menus.main_menu())


async def help_screen(update, context):
    await show(update, HELP, menus.home_only())


async def reminders_screen(update, context):
    await show(update, "🔔 Reminders are coming in the next update.\nFor now, tap ▶️ Continue to jump back in.",
               menus.home_only())


async def subjects_screen(update, context):
    subs = store.list_subjects(update.effective_user.id)
    if not subs:
        await show(update, "No subjects yet. Send me your slides 📤", menus.upload_menu())
        return
    text = "📚 Your subjects:\n" + "\n".join(f"• {s['name']} ({s['facts']} key facts)" for s in subs)
    await show(update, text, menus.main_menu())


async def upload_prompt(update, context):
    await show(update, f"📤 Send me a PDF, Word or PowerPoint file (up to {MAX_UPLOAD_MB} MB) as a file in this chat.\n\n"
                       "Only send material you're allowed to use.", menus.home_only())


async def delete_confirm(update, context):
    await show(update, "This erases all your subjects, slides, quizzes and scores. It can't be undone.",
               menus.delete_confirm())


async def delete_now(update, context):
    uid, chat_id = update.effective_user.id, update.effective_chat.id
    _cancel_timer(context, chat_id)
    store.delete_user_data(uid)
    await show(update, "🗑️ Done. All your data is erased. Send /start anytime to begin again.")


# ---------- upload ----------
async def handle_document(update, context):
    user, doc = update.effective_user, update.message.document
    store.upsert_user(user.id, user.first_name or "")
    name = doc.file_name or "slides"
    ext = Path(name).suffix.lower()
    awaiting = context.user_data.pop("awaiting", None)  # set when the student tapped "Upload an outline"
    if ext in slides.OLD_FORMATS:
        await update.message.reply_text(f"I can’t read old {ext} files. Please save it as .docx, .pptx or PDF and send it again.")
        return
    if ext not in slides.SUPPORTED:
        await update.message.reply_text("I can read PDF, Word (.docx), PowerPoint (.pptx), text (.txt, .md) and "
                                        "OpenDocument (.odt, .odp) files. Could you send one of those?")
        return
    if doc.file_size and doc.file_size > MAX_UPLOAD_MB * 1024 * 1024:
        await update.message.reply_text(f"That file is bigger than {MAX_UPLOAD_MB} MB. Try a smaller one.")
        return
    status = await update.message.reply_text("Got it! Reading your file… 🧠")
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "upload" + ext)
        await (await doc.get_file()).download_to_drive(path)
        if awaiting == "outline":
            text = await asyncio.to_thread(slides.extract_text, path)
        else:
            texts, trimmed = await asyncio.to_thread(slides.extract_slides, path)
    except Exception:
        await status.edit_text("Sorry, I couldn't read that file. Is it a normal PDF, Word or PowerPoint file?")
        return
    finally:
        shutil.rmtree(tmp, ignore_errors=True)  # the original file is never kept, only its text
    if awaiting == "outline":
        await _save_outline(user, status, Path(name).stem[:40], text)
        return
    if not texts:
        await status.edit_text("I couldn't find any text in that file. Scanned images can't be read yet.")
        return
    facts = await asyncio.to_thread(ai.build_fact_bank, texts)
    if not facts:
        await status.edit_text("I couldn't find enough facts to make questions from that file.")
        return
    sid = store.add_subject(user.id, Path(name).stem[:40], texts, facts)
    topics = len({f["topic"] for f in facts})
    note = f"\n⚠️ That file is very long, so I used the first {len(texts)} slides/pages." if trimmed else ""
    if not ai.providers():
        note += "\nℹ️ Practice mode: add an AI key for smarter questions."
    await status.edit_text(f"Found {len(facts)} key facts across {topics} topics ✅{note}\nWant a summary, or a quiz?",
                           reply_markup=menus.after_upload(sid, store.list_outlines(user.id)))


# ---------- summary ----------
async def summary_pick(update, context):
    subs = store.list_subjects(update.effective_user.id)
    if not subs:
        await show(update, "No subjects yet. Send me your slides 📤", menus.upload_menu())
        return
    await show(update, "Which subject?", menus.subject_list(subs, "sum"))


async def summary_make(update, context, subject_id, length):
    text = store.get_subject_text(update.effective_user.id, subject_id)
    if not text:
        await show(update, "I couldn't find that subject.", menus.home_only())
        return
    await show(update, "Writing your summary… ✍️")
    result = await asyncio.to_thread(ai.summarize, text, length)
    await show(update, "📄 " + result[:3900], menus.home_only())


# ---------- study setup ----------
async def study_start(update, context, trail=False):
    subs = store.list_subjects(update.effective_user.id)
    if not subs:
        await show(update, "No subjects yet. Send me your slides first 📤", menus.upload_menu())
        return
    context.user_data["study"] = {"minutes": None, "picked": [], "trail": trail}
    intro = "🧩 Trail mode: pick two or more subjects to mix.\n\n" if trail else ""
    await show(update, intro + "How long do you want to study?", menus.time_menu())


async def pick_time(update, context, minutes):
    st = context.user_data.get("study")
    if not st:
        return await study_start(update, context)
    st["minutes"] = minutes
    await _show_picker(update, context)


async def toggle_subject(update, context, subject_id):
    st = context.user_data.get("study")
    if not st:
        return await study_start(update, context)
    st["picked"] = [i for i in st["picked"] if i != subject_id] if subject_id in st["picked"] else st["picked"] + [subject_id]
    await _show_picker(update, context)


async def _show_picker(update, context):
    st = context.user_data["study"]
    subs = store.list_subjects(update.effective_user.id)
    hint = "Pick two or more to make a trail 🧩" if st["trail"] else "Tap the subjects to include."
    await show(update, f"{st['minutes']} minutes. {hint}", menus.subject_picker(subs, st["picked"]))


async def begin_quiz(update, context):
    uid, chat_id = update.effective_user.id, update.effective_chat.id
    st = context.user_data.get("study")
    if not st or not st["minutes"]:
        return await study_start(update, context)
    if not st["picked"] or (st["trail"] and len(st["picked"]) < 2):
        await update.effective_message.reply_text("Pick at least " + ("two subjects for a trail" if st["trail"] else "one subject") + " first 🙂")
        return
    facts, variants = store.load_facts(uid, st["picked"])
    await _launch_quiz(update, context, facts, variants, st["minutes"])


async def _launch_quiz(update, context, facts, variants, minutes):
    uid, chat_id = update.effective_user.id, update.effective_chat.id
    seed = quiz.user_seed(uid)
    weak, seen = store.weak_and_seen(uid)
    questions = quiz.build_quiz(facts, variants, seed, store.next_attempt(uid), minutes, weak, seen)
    if not questions:
        await show(update, "I couldn't build questions from those subjects.", menus.home_only())
        return
    sid = store.create_session(uid, minutes, questions)
    await show(update, "Building your quiz… ✨")
    name = update.effective_user.first_name or "you"
    await context.bot.send_message(chat_id, f"✨ Today’s quiz: {len(questions)} questions, a "
                                            f"{quiz.profile_name(seed)} mix, built just for you, {name}.\n"
                                            "Study mode is on: I won't send reminders until you finish.")
    await _send_question(context, chat_id, store.get_session(sid))


# ---------- the quiz ----------
def _question_text(index, total, q, remaining):
    text = f"Question {index + 1} of {total}   ⏳ {remaining}s\n\n{q['question']}"
    return text + ("\n\n✏️ Type your answer" if q["type"] == "fill" else "")


def _job_name(chat_id):
    return f"quiz-{chat_id}"


def _cancel_timer(context, chat_id):
    for job in context.job_queue.get_jobs_by_name(_job_name(chat_id)):
        job.schedule_removal()


async def _send_question(context, chat_id, s):
    questions = json.loads(s["questions_json"])
    i = s["current_index"]
    if i >= len(questions):
        return await _finish(context, chat_id, s)
    q = questions[i]
    msg = await context.bot.send_message(chat_id, _question_text(i, len(questions), q, QUESTION_SECONDS),
                                         reply_markup=menus.question_keyboard(q))
    store.update_session(s["id"], state="active", deadline=time.time() + QUESTION_SECONDS, message_id=msg.message_id)
    _cancel_timer(context, chat_id)
    context.job_queue.run_repeating(_tick, interval=TICK_SECONDS, first=TICK_SECONDS, chat_id=chat_id,
                                    name=_job_name(chat_id), data={"session_id": s["id"]})


async def _tick(context):
    job = context.job
    s = store.get_session(job.data["session_id"])
    if not s or s["state"] != "active":
        job.schedule_removal()
        return
    remaining = int(s["deadline"] - time.time())
    if remaining <= 0:
        job.schedule_removal()
        await _grade(context, job.chat_id, s["id"], s["message_id"], how="timeout")
        return
    questions = json.loads(s["questions_json"])
    q = questions[s["current_index"]]
    try:
        await context.bot.edit_message_text(_question_text(s["current_index"], len(questions), q, remaining),
                                            chat_id=job.chat_id, message_id=s["message_id"],
                                            reply_markup=menus.question_keyboard(q))
    except BadRequest:
        pass


async def _grade(context, chat_id, session_id, expected_message_id, given=None, how="answer"):
    lock = LOCKS.setdefault(chat_id, asyncio.Lock())
    async with lock:
        s = store.get_session(session_id)
        if not s or s["state"] != "active" or s["message_id"] != expected_message_id:
            return  # an old button, or already graded
        _cancel_timer(context, chat_id)
        q = json.loads(s["questions_json"])[s["current_index"]]
        seconds = round(QUESTION_SECONDS - max(0, s["deadline"] - time.time()), 1)
        if how == "timeout":
            correct, head = False, "⏰ Time’s up."
        elif how == "skip":
            correct, head = False, "⏭️ Skipped."
        else:
            correct = quiz.check_answer(q, given)
            head = "✅ Correct!" if correct else "❌ Not quite."
        store.record_answer(session_id, q, correct, seconds)
        store.update_session(session_id, current_index=s["current_index"] + 1, score=s["score"] + int(correct))
        text = head + ("" if correct else f"\nAnswer: {q['answer']}")
        if q.get("explanation"):
            text += f"\n💡 {q['explanation']}"
        await context.bot.send_message(chat_id, text)
        await _send_question(context, chat_id, store.get_session(session_id))


async def _finish(context, chat_id, s):
    _cancel_timer(context, chat_id)
    store.update_session(s["id"], state="done")
    total = len(json.loads(s["questions_json"]))
    best, worst = quiz.strongest_weakest(store.session_topic_stats(s["id"]))
    lines = [f"🎉 You scored {s['score']} out of {total}!"]
    if best:
        lines.append(f"💪 Strongest: {best}")
    if worst:
        lines += [f"📚 Needs work: {worst}", f"💡 Tip: try a 15-minute round on {worst} next."]
    lines.append("Missed questions will come back later, asked in a new way.")
    await context.bot.send_message(chat_id, "\n".join(lines), reply_markup=menus.after_quiz())


async def handle_button_answer(update, context, data):
    s = store.get_active_session(update.effective_user.id)
    if not s:
        return
    chat_id, mid = update.effective_chat.id, update.callback_query.message.message_id
    if data == "q:skip":
        await _grade(context, chat_id, s["id"], mid, how="skip")
    elif data == "q:stop":
        await stop_quiz(update, context)
    else:
        await _grade(context, chat_id, s["id"], mid, given=int(data[2:]))


async def handle_text(update, context):
    s = store.get_active_session(update.effective_user.id)
    if s and s["state"] == "active":
        questions = json.loads(s["questions_json"])
        if s["current_index"] < len(questions) and questions[s["current_index"]]["type"] == "fill":
            await _grade(context, update.effective_chat.id, s["id"], s["message_id"], given=update.message.text)
            return
    await update.message.reply_text("Tap a button to get started 👇", reply_markup=menus.main_menu())


async def stop_quiz(update, context):
    s = store.get_active_session(update.effective_user.id)
    if s and s["state"] == "active":
        _cancel_timer(context, update.effective_chat.id)
        store.update_session(s["id"], state="paused")
        await update.effective_message.reply_text("⏸️ Paused. Tap ▶️ Continue whenever you're ready.",
                                                  reply_markup=menus.main_menu())
    else:
        await show(update, "There's no quiz running right now.", menus.main_menu())


async def continue_quiz(update, context):
    s = store.get_active_session(update.effective_user.id)
    if not s:
        await show(update, "No quiz in progress. Tap ✍️ Start studying to begin.", menus.main_menu())
        return
    await show(update, "▶️ Picking up where you left off…")
    await _send_question(context, update.effective_chat.id, s)


# ---------- progress ----------
async def progress_screen(update, context):
    p = store.progress(update.effective_user.id)
    if not p["total"]:
        await show(update, "No quizzes yet. Tap ✍️ Start studying to begin.", menus.main_menu())
        return
    best, worst = quiz.strongest_weakest(p["topics"])
    lines = ["📊 Your progress", f"Quizzes finished: {p['sessions']}", f"Questions answered: {p['total']}",
             f"Correct: {p['correct']} ({round(100 * p['correct'] / p['total'])}%)"]
    if best:
        lines.append(f"💪 Strongest: {best}")
    if worst:
        lines.append(f"📚 Needs work: {worst}")
    await show(update, "\n".join(lines), menus.main_menu())


# ---------- course outline and notes ----------
SRC_LABEL = {"s": "📘 Based on your lecturer’s material",
             "g": "🌐 General notes, not from your lecturer’s material. Check them against your slides.",
             "c": "🤝 Shared by a classmate. Not verified by your lecturer. Check it against your slides.",
             "p": "🤝 Shared by classmates, rephrased by AI. Not verified by your lecturer. Check it against your slides."}
KIND_NAME = {"brief": "short summary of everything", "short": "short notes", "full": "full notes"}
AI_DAILY_LIMIT = int(os.getenv("AI_DAILY_LIMIT", "60"))  # AI calls for notes, per student per day
AI_USE = {}


def _ai_left(uid):
    return AI_USE.get((uid, date.today().toordinal()), 0) < AI_DAILY_LIMIT


def _ai_spend(uid):
    key = (uid, date.today().toordinal())
    AI_USE[key] = AI_USE.get(key, 0) + 1


def _find_topic(o, tid):
    return next((t for t in o["topics"] if t["id"] == tid), None) if o else None


def _source_line(rows):
    by = {}
    for r in rows:
        by.setdefault(r["name"], []).append(str(r["slide_no"]))
    return "; ".join(f"{n} (slides {', '.join(nums[:8])}{'…' if len(nums) > 8 else ''})" for n, nums in by.items())


def _outline_text(o):
    lines = [f"🗂️ {o['course']}", ""]
    lines += [f"{'✅' if t['slides'] else '⬜'} {t['title']}" + (f" ({t['slides']} slides)" if t["slides"] else "") for t in o["topics"]]
    return "\n".join(lines + ["", "✅ has slides, ⬜ no slides yet. Send your slides, then tap 🔗 Link my slides."])


async def _send_long(context, chat_id, text, markup=None):
    parts = outline.chunk_text(text.replace("## ", "📌 "))
    for i, part in enumerate(parts):
        await context.bot.send_message(chat_id, part, reply_markup=markup if i == len(parts) - 1 else None)


async def outline_home(update, context):
    outs = store.list_outlines(update.effective_user.id)
    text = ("🗂️ Your course outlines:" if outs else
            "🗂️ Course outline\nUpload your course outline and I’ll sort your slides under its topics. Then you can get notes "
            "for each topic, a short or full summary of everything, and quizzes by topic.\n\n"
            "Outlines can be PDF, Word, PowerPoint or text files.")
    await show(update, text, menus.outline_home(outs))


async def _save_outline(user, status, name, text):
    parsed = await asyncio.to_thread(ai.parse_outline, text) or outline.parse_outline_offline(text)
    if len(parsed["topics"]) < 2:
        await status.edit_text("I couldn’t find a list of topics in that file. Outlines with lines like "
                               "“Week 1: Introduction” or “1. Introduction” work best.", reply_markup=menus.outline_home([]))
        return
    oid = store.add_outline(user.id, name, parsed["course"], parsed["topics"])
    await status.edit_text(_outline_text(store.get_outline(user.id, oid)), reply_markup=menus.outline_view(oid))


async def _need_outline(update, oid):
    o = store.get_outline(update.effective_user.id, oid)
    if not o:
        await show(update, "I couldn’t find that outline.", menus.home_only())
    return o


async def outline_view(update, context, oid):
    o = await _need_outline(update, oid)
    if o:
        await show(update, _outline_text(o), menus.outline_view(oid))


async def topic_screen(update, context, oid, tid):
    uid = update.effective_user.id
    o = await _need_outline(update, oid)
    t = _find_topic(o, tid)
    if not t:
        return
    rows = store.topic_slides(uid, oid, tid)
    body = ("📘 Your lecturer’s slides: " + _source_line(rows)) if rows else \
        "No slides under this topic yet. Link or send your slides, ask for general notes, or see what classmates shared."
    await show(update, f"📌 {t['title']}\n\n{body}", menus.topic_screen(oid, tid, bool(rows)))


async def _topic_body(uid, o, t, kind, src="s"):
    """Notes for one topic: the saved copy, or new. Returns (text or None, used_ai). Slide notes use only the lecturer's slides."""
    cached = store.get_note(uid, o["id"], t["id"], kind, src)
    if cached:
        return cached, True
    use_ai = bool(ai.providers()) and _ai_left(uid)
    if src == "g":
        if not use_ai:
            return None, False
        _ai_spend(uid)
        body = await asyncio.to_thread(ai.general_notes, t["title"], o["course"], kind)
        if body:
            store.save_note(uid, o["id"], t["id"], kind, src, body)
        return body, True
    rows = store.topic_slides(uid, o["id"], t["id"])
    if not rows:
        return None, False
    text = "\n".join(r["text"] for r in rows)
    if use_ai:
        _ai_spend(uid)
        body, used = await asyncio.to_thread(ai.topic_notes, t["title"], text, kind)
    else:
        body, used = ai.extractive_notes(text, kind), False
    if used:
        store.save_note(uid, o["id"], t["id"], kind, src, body)
    return body, used


async def notes_screen(update, context, oid, tid, kind, src):
    uid, chat_id = update.effective_user.id, update.effective_chat.id
    o = await _need_outline(update, oid)
    t = _find_topic(o, tid)
    if not t:
        return
    await show(update, "Writing your notes… ✍️")
    body, used = await _topic_body(uid, o, t, kind, src)
    if body is None:
        msg = ("No slides under this topic yet." if src == "s" else
               "General notes need an AI service, which isn’t available right now.")
        await show(update, msg, menus.topic_screen(oid, tid, bool(t["slides"])))
        return
    label = SRC_LABEL[src] + (": " + _source_line(store.topic_slides(uid, oid, tid)) if src == "s" else "")
    note = "" if used else "\nℹ️ Simple summary: the AI service wasn’t available."
    await _send_long(context, chat_id, f"## {t['title']} ({KIND_NAME[kind]})\n{label}{note}\n\n{body}",
                     menus.notes_actions(oid, tid, kind, src))
    await show(update, f"✅ Notes for “{t['title']}” are below.")


async def _all_text(update, uid, o, kind):
    """A summary of every topic that has slides (brief = short summary of all, full = full notes)."""
    topics = [t for t in o["topics"] if t["slides"]]
    if not topics:
        return None
    parts, simple = [], False
    for i, t in enumerate(topics, 1):
        if update is not None:
            await show(update, f"Writing notes… {i} of {len(topics)} ✍️")
        body, used = await _topic_body(uid, o, t, kind)
        simple = simple or not used
        parts.append(f"## {t['title']}\n{body}")
    head = f"🗂️ {o['course']}: {KIND_NAME[kind]}\n{SRC_LABEL['s']}"
    if simple:
        head += "\nℹ️ Some parts are simple summaries: the AI service wasn’t available."
    missing = [t["title"] for t in o["topics"] if not t["slides"]]
    tail = ("\n\n⬜ No slides yet for: " + ", ".join(missing)) if missing else ""
    return head + "\n\n" + "\n\n".join(parts) + tail


async def all_summary(update, context, oid, kind):
    uid = update.effective_user.id
    o = await _need_outline(update, oid)
    if not o:
        return
    text = await _all_text(update, uid, o, kind)
    if text is None:
        await show(update, "No slides are linked to this outline yet. Send your slides, then tap 🔗 Link my slides.",
                   menus.outline_view(oid))
        return
    await _send_long(context, update.effective_chat.id, text, menus.notes_actions(oid, 0, kind, "s"))
    await show(update, f"✅ Your {KIND_NAME[kind]} is below.")


async def send_doc(update, context, oid, tid, kind, src):
    uid = update.effective_user.id
    o = await _need_outline(update, oid)
    if not o:
        return
    if tid == 0:
        title, text = o["course"], await _all_text(None, uid, o, kind)
    else:
        t = _find_topic(o, tid)
        body = (await _topic_body(uid, o, t, kind, src))[0] if t else None
        title, text = (t["title"], f"## {t['title']}\n{SRC_LABEL[src]}\n\n{body}") if body else ("", None)
    if not text:
        await update.effective_message.reply_text("I don’t have notes to send yet.")
        return
    filename = (re.sub(r"[^\w\- ]", "", title).strip()[:40] or "notes") + ".docx"
    await context.bot.send_document(update.effective_chat.id, document=outline.make_docx(title, text), filename=filename)


async def link_screen(update, context, oid):
    o = await _need_outline(update, oid)
    if not o:
        return
    subs = store.list_subjects(update.effective_user.id)
    if not subs:
        await show(update, "No slides yet. Send me your slides first 📤", menus.upload_menu())
        return
    await show(update, "Tap a subject to link it to this outline (tap again to unlink).", menus.link_picker(oid, subs))


async def link_toggle(update, context, oid, sid):
    uid = update.effective_user.id
    o = await _need_outline(update, oid)
    if not o:
        return
    r = store.link_subject(uid, sid, oid, lambda texts: outline.make_matcher(o["topics"], texts, o["course"]))
    if r is None:
        await show(update, "I couldn’t find that subject.", menus.home_only())
    elif r["linked"]:
        await show(update, f"🔗 Linked! I sorted {r['matched']} of {r['total']} slides under the outline topics.\n"
                           "Quiz topics now use your outline’s topic names.", menus.after_link(oid))
    else:
        await link_screen(update, context, oid)


async def outline_quiz(update, context, oid, tid):
    uid = update.effective_user.id
    o = await _need_outline(update, oid)
    t = _find_topic(o, tid)
    if not t:
        return
    facts, variants = store.load_topic_facts(uid, oid, t["title"])
    if not facts:
        await show(update, "I don’t have quiz questions for this topic yet. Link your slides first.", menus.topic_screen(oid, tid, bool(t["slides"])))
        return
    await _launch_quiz(update, context, facts, variants, 15)


def _peer_matches(uid, o, t, limit=3):
    scored = []
    for n in store.shared_candidates(uid):
        s = outline.topic_similarity(t["title"], n["topic_title"], o["course"], n["course"])
        if s >= 0.5:
            scored.append((s, n["helpful"], n["id"], n))
    scored.sort(key=lambda x: (-x[0], -x[1], -x[2]))
    return [x[3] for x in scored[:limit]]


async def share_consent(update, context, oid, tid, kind, confirmed=False):
    uid = update.effective_user.id
    o = await _need_outline(update, oid)
    t = _find_topic(o, tid)
    if not t:
        return
    text = store.get_note(uid, oid, tid, kind, "s")
    if not text:
        await show(update, "Only AI-written notes can be shared. Get the notes first (this needs an AI service).",
                   menus.topic_screen(oid, tid, bool(t["slides"])))
        return
    if not confirmed:
        await show(update, f"🤝 Share your {kind} notes on “{t['title']}” with classmates?\n\n"
                           "• Only the summary is shared, never your files.\n"
                           "• Other students see it without your name, marked as not verified by your lecturer.\n"
                           "• Share only what you’re allowed to share.\n"
                           "• Remove it anytime in 🤝 My shared notes. Deleting all your data removes it too.",
                   menus.share_confirm(oid, tid, kind))
        return
    nid = store.share_note(uid, o["course"], t["title"], kind, outline.scrub(text)[:6000])
    if nid is None:
        await show(update, f"You’ve reached the limit of {store.SHARE_LIMIT_PER_USER} shared notes. Remove one first.", menus.after_share(oid))
    else:
        await show(update, f"✅ Shared. Classmates studying “{t['title']}” can now find your notes. Thank you!", menus.after_share(oid))


async def my_shared_screen(update, context, oid):
    notes = store.my_shared(update.effective_user.id)
    text = ("🤝 Notes you shared:\n" + "\n".join(f"• {n['topic_title']} ({n['kind']}) 👍 {n['helpful']}"
                                              + (" · hidden after reports" if n["status"] != "active" else "") for n in notes)
            if notes else "You haven’t shared any notes yet. After you get notes for a topic, tap 🤝 Share with classmates.")
    await show(update, text, menus.my_shared(oid, notes))


async def peers_screen(update, context, oid, tid):
    uid = update.effective_user.id
    o = await _need_outline(update, oid)
    t = _find_topic(o, tid)
    if not t:
        return
    matches = _peer_matches(uid, o, t)
    if not matches:
        await show(update, "No classmate notes for this topic yet. Be the first: get your notes and tap 🤝 Share with classmates.",
                   menus.topic_screen(oid, tid, bool(t["slides"])))
    else:
        await show(update, f"🤝 Notes shared by classmates on “{t['title']}” (not verified by your lecturer):", menus.peer_list(oid, tid, matches))


async def peer_note(update, context, nid, oid, tid):
    n = store.get_shared(nid, update.effective_user.id)
    if not n:
        await show(update, "That note isn’t available any more.", menus.peer_back(oid, tid))
        return
    await _send_long(context, update.effective_chat.id, f"## {n['topic_title']} ({KIND_NAME[n['kind']]})\n{SRC_LABEL['c']}\n\n{n['text']}",
                     menus.peer_actions(nid, oid, tid))
    await show(update, "✅ The shared notes are below.")


async def peer_mix(update, context, oid, tid, nid=0):
    uid = update.effective_user.id
    o = await _need_outline(update, oid)
    t = _find_topic(o, tid)
    if not t:
        return
    notes = [store.get_shared(nid, uid)] if nid else [store.get_shared(n["id"], uid) for n in _peer_matches(uid, o, t)]
    texts = [n["text"] for n in notes if n]
    if not texts:
        await show(update, "I don’t have classmate notes for this topic yet.", menus.peer_back(oid, tid))
        return
    await show(update, "Rephrasing the shared notes… ✍️")
    if ai.providers() and _ai_left(uid):
        _ai_spend(uid)
        body, used = await asyncio.to_thread(ai.combine_shared, t["title"], texts)
    else:
        body, used = texts[0], False
    label = SRC_LABEL["p"] if used else SRC_LABEL["c"] + "\nℹ️ Not rephrased: the AI service wasn’t available."
    await _send_long(context, update.effective_chat.id, f"## {t['title']}\n{label}\n\n{body}",
                     menus.peer_actions(nid, oid, tid) if nid else menus.peer_back(oid, tid))
    await show(update, "✅ The notes are below.")


async def peer_vote(update, context, nid, oid, tid, vote):
    counted = store.shared_feedback(nid, update.effective_user.id, "helpful" if vote == "h" else "report")
    msg = ("Thanks! 👍" if vote == "h" else "Thanks, I’ve flagged it for review. 🚩") if counted else \
        "That didn’t count: you already answered, or it’s your own note."
    await show(update, msg, menus.peer_back(oid, tid))


async def outline_router(update, context, d):
    p = d.split(":")
    a, uid = p[1], update.effective_user.id
    if a == "new":
        context.user_data["awaiting"] = "outline"
        await show(update, "📤 Send me your course outline as a file (PDF, Word, PowerPoint or text).", menus.home_only())
    elif a == "view":
        await outline_view(update, context, int(p[2]))
    elif a == "topics":
        o = await _need_outline(update, int(p[2]))
        if o:
            await show(update, "Pick a topic (✅ has slides, ⬜ no slides yet):", menus.topic_list(o["id"], o["topics"]))
    elif a == "t":
        await topic_screen(update, context, int(p[2]), int(p[3]))
    elif a == "n":
        await notes_screen(update, context, int(p[2]), int(p[3]), p[4], p[5])
    elif a == "all":
        await all_summary(update, context, int(p[2]), "brief" if p[3] == "short" else p[3])
    elif a == "doc":
        await send_doc(update, context, int(p[2]), int(p[3]), p[4], p[5])
    elif a == "q":
        await outline_quiz(update, context, int(p[2]), int(p[3]))
    elif a == "link":
        await link_screen(update, context, int(p[2]))
    elif a == "del":
        await show(update, "Remove this outline and its saved notes? Your slides and scores stay.", menus.delete_outline_confirm(int(p[2])))
    elif a == "share":
        await share_consent(update, context, int(p[2]), int(p[3]), p[4])
    elif a == "shareyes":
        await share_consent(update, context, int(p[2]), int(p[3]), p[4], confirmed=True)
    elif a == "mine":
        await my_shared_screen(update, context, int(p[2]))
    elif a == "unshare":
        store.unshare(uid, int(p[2]))
        await my_shared_screen(update, context, int(p[3]))
    elif a == "peers":
        await peers_screen(update, context, int(p[2]), int(p[3]))
    elif a == "pn":
        await peer_note(update, context, int(p[2]), int(p[3]), int(p[4]))
    elif a == "pmix":
        await peer_mix(update, context, int(p[2]), int(p[3]))
    elif a == "prp":
        await peer_mix(update, context, int(p[3]), int(p[4]), nid=int(p[2]))
    elif a == "pv":
        await peer_vote(update, context, int(p[2]), int(p[3]), int(p[4]), p[5])
    elif a == "delyes":
        store.remove_outline(uid, int(p[2]))
        await outline_home(update, context)


# ---------- button router ----------
async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    d, user = q.data, update.effective_user
    store.upsert_user(user.id, user.first_name or "")
    if d != "o:new":
        context.user_data.pop("awaiting", None)  # leaving the "send your outline" step
    routes = {"m:home": home, "m:upload": upload_prompt, "m:subjects": subjects_screen, "m:summary": summary_pick,
              "m:study": study_start, "m:continue": continue_quiz, "m:progress": progress_screen,
              "m:remind": reminders_screen, "m:help": help_screen, "m:delete": delete_confirm,
              "m:delete_yes": delete_now, "go": begin_quiz, "m:outline": outline_home}
    if d in routes:
        await routes[d](update, context)
    elif d == "m:trail":
        await study_start(update, context, trail=True)
    elif d.startswith("t:"):
        await pick_time(update, context, int(d[2:]))
    elif d.startswith("s:"):
        await toggle_subject(update, context, int(d[2:]))
    elif d.startswith("sum:"):
        await show(update, "How long should the summary be?", menus.length_menu(int(d[4:])))
    elif d.startswith("sl:"):
        _, sid, length = d.split(":")
        await summary_make(update, context, int(sid), length)
    elif d.startswith(("a:", "q:")):
        await handle_button_answer(update, context, d)
    elif d.startswith("o:"):
        await outline_router(update, context, d)
    elif d.startswith("lk:"):
        _, oid, sid = d.split(":")
        await link_toggle(update, context, int(oid), int(sid))
