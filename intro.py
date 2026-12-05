"""Friendly, changing greetings. Each student's style comes from their seed (1 of 10 styles),
and the wording rotates daily. Pure logic: easy to test."""
import logging
import random

log = logging.getLogger(__name__)

STYLES = [  # the student's style is seed % 10
    ["Hey {name}! 👋 Great to see you.", "Hi {name}! 🌟 Ready to learn something new?", "Hello {name}! 😊 Let’s make today count."],
    ["Hi {name}. Take your time, no rush.", "Hello {name}. A calm study session starts here.", "Good to see you, {name}. One step at a time."],
    ["Welcome, {name}! 💪 Let’s get some points on the board.", "Hey {name}, game time! Let’s train that memory.", "Ready, {name}? Small effort, big results."],
    ["Well, well, {name}! 🎉 The quiz master was waiting.", "Ooh, {name} is here! 🎈 Let’s have fun with facts.", "Hi {name}! 🧠 Your brain called, it wants a workout."],
    ["Hi {name}! 🔍 What shall we explore today?", "Hello {name}! 🧩 Let’s find out what you already know.", "Hey {name}! 💡 Curious what you’ll discover today."],
    ["Hey {name} 😎 No rush, we’ll go at your pace.", "Yo {name}! Easy does it. A little study goes far.", "Hi {name}, a relaxed round today? I’m in."],
    ["Welcome, {name}! 🚀 Every question is a step toward an A+.", "Hi {name}! 🏆 Today’s effort is tomorrow’s result.", "Hello {name}! 🌱 Small steps, big grades."],
    ["Greetings, {name}! 🤓 Let’s turn those slides into knowledge.", "Hi {name}! 📚 Time to put those facts to the test.", "Hello {name}! 🧪 Let’s run an experiment on your memory."],
    ["Hi {name} 🤗 So glad you’re here.", "Welcome, {name}! 💛 Let’s do this together.", "Hello {name}! ☀️ Hope your day is going well."],
    ["{name}! ⚡ Let’s go, that A+ won’t earn itself.", "Hey {name}, ready to crush it? 🔥", "Hi {name}! 💥 Let’s make this round count."],
]



def style_index(seed):
    try:
        return int(seed) % len(STYLES)
    except (TypeError, ValueError):
        log.warning("Bad seed %r: using greeting style 0", seed)
        return 0


def build_intro(name, seed, day, info=None, is_new=False):
    """name: first name. day: any number that changes daily (date.today().toordinal()).
    info: {'subjects': int, 'paused': {'index': i, 'total': n} or None, 'last': (score, total) or None}"""
    info = info if info is not None else {}
    name = (name or "").strip()[:30] or "there"

    rng_open = random.Random(f"open:{seed}:{day}")  # separate streams: the greeting never shifts the nudge
    rng_nudge = random.Random(f"nudge:{seed}:{day}")

    opener = rng_open.choice(STYLES[style_index(seed)]).format(name=name)

    if is_new:
        nudge = ("I’m LetsA+, your study buddy. Send me your slides and "
                 "I’ll turn them into quizzes made just for you.")
    elif (p := info.get("paused")) and p.get("total", 0) > 0:
        i = max(0, min(p.get("index", 0), p["total"] - 1))
        nudge = (f"You paused a quiz at question {i + 1} of {p['total']}. "
                 "Tap ▶️ Continue to finish it.")
    elif not info.get("subjects"):
        nudge = "Send me your first slides and I’ll build your first quiz. 📤"
    elif (last := info.get("last")) and last[1] > 0:
        s, t = last
        nudge = rng_nudge.choice([
            f"Last time you scored {s} out of {t}. Ready to beat it?",
            f"Your last quiz was {s}/{t}. Want to improve on that?",
        ])
    else:
        nudge = rng_nudge.choice(["Ready for a study round?",
                                  "What shall we study today?"])

    return f"{opener}\n\n{nudge}"
