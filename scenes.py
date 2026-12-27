"""The nine scenes of the demo video. make_demo.py adds the narration and joins them.

Every screenshot and the terminal text come from real runs. Anything drawn next to a
screenshot is an annotation, and nothing is drawn into one except the red boxes.
"""
import array
import json
import re
import textwrap
import wave
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H, FPS = 1920, 1080, 24
LEAD = 0.5  # seconds before the voice starts in a scene
RUN_LEAD = 3.0
PAPER, DIM, VIOLET, GREEN, RED, AMBER = "#f7f5fa", "#a79fb5", "#8f6bff", "#7ddf9a", "#ff5c50", "#ffc46b"
SLIDES = json.loads(Path("evidence/slides.json").read_text("utf-8"))
RUN = json.loads(Path("evidence/demo-run.json").read_text("utf-8"))


@lru_cache(None)
def font(size, kind="regular"):
    name = {"regular": "segoeui.ttf", "bold": "segoeuib.ttf", "mono": "consola.ttf"}[kind]
    return ImageFont.truetype(f"C:/Windows/Fonts/{name}", size)


def ease(x):
    x = min(1, max(0, x))
    return x * x * (3 - 2 * x)


def mix(colour, amount, base="#1d1430"):
    a, b = (tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (colour, base))
    return tuple(int(y + (x - y) * amount) for x, y in zip(a, b))


@lru_cache(None)
def backdrop():
    image = Image.new("RGB", (W, H), "#150f20")
    glow = Image.new("RGB", (W, H), "#150f20")
    draw = ImageDraw.Draw(glow)
    draw.ellipse([-500, -700, 1000, 500], fill="#3a2270")
    draw.ellipse([1250, 650, 2400, 1500], fill="#4a1f4f")
    image = Image.blend(image, glow.filter(ImageFilter.GaussianBlur(260)), 0.85)
    draw = ImageDraw.Draw(image, "RGBA")
    for x in range(0, W, 80):
        draw.line([(x, 0), (x, H)], fill=(255, 255, 255, 7))
    for y in range(0, H, 80):
        draw.line([(0, y), (W, y)], fill=(255, 255, 255, 7))
    return image


# ---------------------------------------------------------------- narration timing
def voice_path(i):
    return Path(f"evidence/video/voice-{i}.wav")


@lru_cache(None)
def pauses(i):
    """Length of the clip and the middle of each pause in it."""
    with wave.open(str(voice_path(i))) as sound:
        rate, data = sound.getframerate(), array.array("h", sound.readframes(sound.getnframes()))
    step = rate // 50
    quiet = [max(map(abs, data[k:k + step:4])) < 500 for k in range(0, len(data) - step, step)]
    found, start = [], None
    for k, q in enumerate(quiet + [False]):
        if q and start is None:
            start = k
        elif not q and start is not None:
            if k - start >= 6:
                found.append((start + k) / 100)
            start = None
    return len(data) / rate, found


def lead(i):
    return RUN_LEAD if SLIDES[i]["scene"] == "run" else LEAD


@lru_cache(None)
def captions(i):
    """Short lines of narration with start times, moved to the nearest real pause."""
    total, gaps = pauses(i)
    text, lines = SLIDES[i]["say"], []
    for part in re.split(r"(?<=[.?!:,])\s+", text):
        if lines and len(lines[-1]) + len(part) < 66 and lines[-1][-1] not in ".?!":
            lines[-1] += " " + part
        else:
            lines.append(part)
    out, used = [], 0
    for line in lines:
        guess = total * used / len(text)
        near = min(gaps, key=lambda g: abs(g - guess), default=guess)
        out.append((lead(i) + (near if used and abs(near - guess) < 1.2 else guess), line))
        used += len(line) + 1
    return out


def cue(i, phrase):
    """When the narrator gets to this phrase, from the caption that holds it."""
    text = SLIDES[i]["say"]
    lines, spot, seen = captions(i), text.index(phrase), 0
    for k, (start, line) in enumerate(lines):
        if spot < seen + len(line) + 1:
            end = lines[k + 1][0] if k + 1 < len(lines) else lead(i) + pauses(i)[0]
            return start + (end - start) * (spot - seen) / len(line)
        seen += len(line) + 1


def length(i):
    if SLIDES[i]["scene"] == "run":
        return max(RUN["lines"][-1][0] - RUN["lines"][0][0] + 1 + 5, lead(i) + pauses(i)[0] + 0.8)
    return lead(i) + pauses(i)[0] + (2.2 if i == len(SLIDES) - 1 else 0.8)


# ---------------------------------------------------------------- drawing helpers
class Stage:
    def __init__(self, i, t):
        self.i, self.t = i, t
        self.image = backdrop().copy()
        self.draw = ImageDraw.Draw(self.image)

    def on(self, start, fade=0.45):
        return ease((self.t - start) / fade)

    def text(self, xy, words, size, colour=PAPER, kind="regular", start=0.0, anchor="la"):
        a = self.on(start)
        if a > 0:
            self.draw.text((xy[0], xy[1] + 22 * (1 - a)), words, font=font(size, kind), fill=mix(colour, a), anchor=anchor)

    def title(self, words, sub=""):
        self.text((70, 48), words, 54, kind="bold")
        self.text((72, 122), sub, 33, "#cfc7da", start=0.2)

    def card(self, box, start=0.0, fill="#251a3a", edge="#4b3a70", width=2, radius=22):
        a = self.on(start)
        if a > 0:
            x0, y0, x1, y1 = box
            y0, y1 = y0 + 22 * (1 - a), y1 + 22 * (1 - a)
            self.draw.rounded_rectangle([x0, y0, x1, y1], radius, fill=mix(fill, a), outline=mix(edge, a), width=width)

    def dashed(self, box, colour, start=0.0, width=5):
        a = self.on(start)
        if a <= 0:
            return
        x0, y0, x1, y1 = box
        shift = int(self.t * 26) % 32
        for x in range(int(x0) - 32 + shift, int(x1), 32):
            for y in (y0, y1):
                left, right = max(x, x0), min(x + 18, x1)
                if right > left:
                    self.draw.line([(left, y), (right, y)], fill=mix(colour, a), width=width)
        for y in range(int(y0) - 32 + shift, int(y1), 32):
            for x in (x0, x1):
                top, bottom = max(y, y0), min(y + 18, y1)
                if bottom > top:
                    self.draw.line([(x, top), (x, bottom)], fill=mix(colour, a), width=width)

    def shot(self, spec, box, boxes_at):
        """A screenshot in a frame, with a slow push in towards the evidence."""
        source = picture(spec["image"])
        x0, y0, x1, y1 = box
        crop, target = spec["crop"], spec["zoom"]
        p = ease((self.t - 1.0) / 5.0)
        view = [a + (b - a) * p for a, b in zip(crop, target)]
        self.draw.rounded_rectangle([x0 - 8, y0 - 8, x1 + 8, y1 + 8], 14, fill="#3b2b5c")
        part = source.resize((x1 - x0, y1 - y0), Image.LANCZOS, box=view)
        self.image.paste(part, (x0, y0))
        scale = (x1 - x0) / (view[2] - view[0])
        for mark, start in zip(spec["boxes"], boxes_at):
            grow = ease((self.t - start) / 0.4)
            if grow <= 0:
                continue
            edge = [x0 + (mark[0] - view[0]) * scale, y0 + (mark[1] - view[1]) * scale,
                    x0 + (mark[2] - view[0]) * scale, y0 + (mark[3] - view[1]) * scale]
            pad = 26 * (1 - grow)
            edge = [max(x0, edge[0] - pad), max(y0, edge[1] - pad), min(x1, edge[2] + pad), min(y1, edge[3] + pad)]
            if edge[2] > edge[0] and edge[3] > edge[1]:
                self.draw.rounded_rectangle(edge, 12, outline=RED, width=6)

    def finish(self):
        now = [line for start, line in captions(self.i) if self.t >= start - 0.05]
        if now and self.i < len(SLIDES) - 1 and self.t < lead(self.i) + pauses(self.i)[0] + 0.3:
            wide = self.draw.textlength(now[-1], font=font(34, "bold"))
            self.draw.rounded_rectangle([W / 2 - wide / 2 - 28, 982, W / 2 + wide / 2 + 28, 1040], 16, fill="#0d0916")
            self.draw.text((W / 2, 1010), now[-1], font=font(34, "bold"), fill=PAPER, anchor="mm")
        total = sum(length(k) for k in range(len(SLIDES)))
        done = (sum(length(k) for k in range(self.i)) + self.t) / total
        self.draw.rectangle([0, H - 8, W, H], fill="#2a2040")
        self.draw.rectangle([0, H - 8, W * done, H], fill=VIOLET)
        # A short fade in and out between scenes.
        edge = min(self.t / 0.3, (length(self.i) - self.t) / 0.25, 1)
        if edge < 1 and not (self.i == 0 and self.t < 1):
            return Image.blend(backdrop(), self.image, max(0, ease(edge)))
        return self.image


@lru_cache(None)
def picture(path):
    return Image.open(path).convert("RGB")


# ---------------------------------------------------------------- scenes
def hook(s, spec):
    sold = cue(0, "But Bending Spoons")
    for k, line in enumerate(["My agent told me", "to sell to a company", "that had already", "been sold."]):
        s.text((100, 210 + k * 104), line, 84, AMBER if k == 3 else PAPER, "bold", start=-1)
    s.text((104, 660), "No tool call failed.", 44, "#cfc7da", start=cue(0, "No tool call"))
    s.text((104, 724), "So I opened the trace.", 44, "#cfc7da", start=cue(0, "So I opened"))
    s.card([1090, 190, 1800, 920], -1, width=3)
    s.text((1140, 232), "THE AGENT'S BRIEF", 28, DIM, "bold", start=-1)
    s.text((1140, 274), "Airtable", 84, PAPER, "bold", start=-1)
    rows = [("Status", "operating", "operating"), ("Owner", "independent", "independent"), ("Verdict", "worth contacting", "worth contacting")]
    for k, (name, value, phrase) in enumerate(rows):
        start = cue(0, phrase)
        s.text((1140, 420 + k * 82), name, 38, DIM, start=start)
        s.text((1330, 420 + k * 82), value, 38, GREEN, "bold", start=start)
    a = s.on(sold, 0.25)
    if a > 0:
        stamp = Image.new("RGBA", (640, 190), (0, 0, 0, 0))
        d = ImageDraw.Draw(stamp)
        d.rounded_rectangle([5, 5, 634, 184], 18, fill=(30, 12, 22, 235), outline=RED, width=9)
        d.text((320, 66), "ALREADY SOLD", font=font(66, "bold"), fill=RED, anchor="mm")
        d.text((320, 138), "to Bending Spoons, September 2026", font=font(31, "bold"), fill=PAPER, anchor="mm")
        big = 1 + 0.6 * (1 - a)
        stamp = stamp.resize((int(640 * big), int(190 * big)), Image.LANCZOS).rotate(7, expand=True, resample=Image.BICUBIC)
        stamp.putalpha(stamp.getchannel("A").point(lambda v: int(v * a)))
        s.image.paste(stamp, (1450 - stamp.width // 2, 790 - stamp.height // 2), stamp)


def flow(s, spec):
    s.title("A lead-research agent", "It answers one question: is this company worth contacting?")
    a, b, c = cue(1, "You give it"), cue(1, "It runs on"), cue(1, "and every step")
    out = cue(1, "and it gives you")
    s.card([90, 340, 450, 600], a)
    s.text((270, 420), "IN", 28, DIM, "bold", a, "mm")
    s.text((270, 490), "Company name", 42, PAPER, "bold", a, "mm")
    s.card([620, 250, 1300, 690], a + 0.5, "#2f2050", VIOLET, 3)
    if s.t < b:
        s.text((960, 470), "The agent", 56, PAPER, "bold", a + 0.5, "mm")
    s.text((960, 300), "Gemini 3.5 Flash-Lite", 42, PAPER, "bold", b, "mm")
    s.text((960, 350), "my own Python loop", 32, DIM, "regular", b, "mm")
    for k, name in enumerate(["search_news", "fetch_page", "find_open_roles", "submit_brief"]):
        x, y = 655 + (k % 2) * 310, 400 + (k // 2) * 130
        s.card([x, y, x + 300, y + 105], b + 0.35 + k * 0.3, "#1b1328", "#5a4690")
        s.text((x + 150, y + 52), name, 32, "#c9b8ff", "mono", b + 0.35 + k * 0.3, "mm")
    s.card([1470, 340, 1830, 600], out)
    s.text((1650, 420), "OUT", 28, DIM, "bold", out, "mm")
    s.text((1650, 490), "Sourced brief", 42, PAPER, "bold", out, "mm")
    for x0, x1, start in ((465, 605, a + 0.4), (1315, 1455, out)):
        p = s.on(start)
        if p > 0:
            end = x0 + (x1 - x0) * p
            s.draw.line([(x0, 470), (end, 470)], fill=VIOLET, width=7)
            s.draw.polygon([(end + 14, 470), (end - 10, 454), (end - 10, 486)], fill=VIOLET)
            dot = x0 + (x1 - x0) * ((s.t * 0.7) % 1)
            if p == 1:
                s.draw.ellipse([dot - 9, 461, dot + 9, 479], fill=PAPER)
    s.card([90, 780, 1830, 900], c, "#1b1328", "#5a4690")
    s.text((130, 840), "SENTRY TRACE", 28, DIM, "bold", c, "lm")
    for k, (x, wide) in enumerate([(420, 190), (630, 260), (780, 330), (1130, 210), (1360, 300), (1680, 110)]):
        p = s.on(c + 0.2 + k * 0.22, 0.5)
        if p > 0:
            s.draw.rounded_rectangle([x, 812 + (k % 2) * 34, x + max(12, wide * p), 832 + (k % 2) * 34], 8,
                                     fill=VIOLET if k % 2 else "#3fbf7f")


def run(s, spec):
    s.title("The finished agent, at real speed", "A real run, recorded as it happened")
    s.draw.rounded_rectangle([70, 190, 1850, 958], 18, fill="#0f0b17", outline="#4b3a70", width=2)
    for k, colour in enumerate(("#ff5f57", "#febc2e", "#28c840")):
        s.draw.ellipse([98 + k * 34, 210, 116 + k * 34, 228], fill=colour)
    rows = [("> " + RUN["command"], PAPER), ("", PAPER)]
    for when, line in RUN["lines"]:
        if when - RUN["lines"][0][0] + 1 > s.t:
            break
        colour = (RED if line.startswith("    !") else "#b9a7ff" if line.startswith("  >")
                  else GREEN if line.startswith(("status", "verdict")) else PAPER)
        rows += [(part, colour) for part in textwrap.wrap(line, 100) or [""]]
    if int(s.t * 2) % 2 == 0:
        rows.append(("_", DIM))
    for k, (row, colour) in enumerate(rows[-18:]):
        s.draw.text((105, 250 + k * 38), row, font=font(31, "mono"), fill=colour)


def wrong(s, spec):
    s.title("Version 1: green traces, wrong answers", "Sentry, filtered to answers that my grader marked wrong")
    s.shot(spec, [70, 200, 1850, 200 + round(1780 * 248 / 775)], [cue(3, "Look at the status")])
    for k, (big, small, colour, start) in enumerate([
            ("5 of 12", "answers were wrong", AMBER, cue(3, "five of twelve")),
            ("5 of 5", "have the status \"ok\"", GREEN, cue(3, "Every one says")),
            ("eval.correct", "the grade I put on each trace", "#c9b8ff", cue(3, "because I grade"))]):
        x = 70 + k * 605
        s.card([x, 800, x + 570, 950], start)
        s.text((x + 285, 850), big, 52, colour, "bold", start, "mm")
        s.text((x + 285, 912), small, 30, "#cfc7da", "regular", start, "mm")


SHOT = [70, 195, 1270, 195 + round(1200 * 617 / 963)]


def empty(s, spec):
    s.title("Searches that found nothing, and still looked fine", "Drift, version 1")
    found, zero = cue(4, "Fifteen bytes"), cue(4, "Sentry counts")
    s.shot(spec, SHOT, [zero, found, found + 0.3, found + 0.6])
    s.card([1320, 195, 1850, 455], found)
    s.text((1585, 285), "15 B", 100, AMBER, "bold", found, "mm")
    s.text((1585, 395), "an empty search result", 34, "#cfc7da", "regular", found, "mm")
    s.card([1320, 480, 1850, 700], zero)
    s.text((1585, 555), "0 errors", 76, GREEN, "bold", zero, "mm")
    s.text((1585, 645), "so nothing looked broken", 34, "#cfc7da", "regular", zero, "mm")
    fix = cue(4, "I fixed my tools")
    s.card([1320, 725, 1850, 960], fix, "#2f2050", VIOLET, 3)
    s.text((1355, 748), "THE FIX", 27, "#c9b8ff", "bold", fix)
    for k, line in enumerate(["Empty searches now say why", "One tool for every job board", "Code does the counting"]):
        s.text((1355, 792 + k * 50), line, 34, PAPER, "regular", fix + 0.25 * k)


def missing(s, spec):
    s.title("Version 3: the bug is a call that is not there", "Airtable. Every step in this trace is healthy.")
    looks, told = cue(5, "And every call"), cue(5, "The agent was told")
    s.shot(spec, SHOT, [cue(5, "It searched for"), cue(5, "and then it answered")])
    s.text((1320, 195), "WHAT THE AGENT DID", 28, DIM, "bold", looks)
    for k, name in enumerate(["search \"Airtable\"", "check job boards", "read airtable.com"]):
        y, start = 245 + k * 104, looks + 0.3 * k
        s.card([1320, y, 1850, y + 86], start)
        s.text((1350, y + 43), name, 34, PAPER, "regular", start, "lm")
        s.text((1820, y + 43), "ok", 34, GREEN, "bold", start, "rm")
    s.dashed([1320, 562, 1850, 712], RED, told)
    s.text((1350, 605), "search \"Airtable acquired\"", 36, RED, "bold", told, "lm")
    s.text((1350, 665), "NEVER CALLED", 36, RED, "bold", cue(5, "The bug was"), "lm")
    done = cue(5, "and then it answered")
    s.card([1320, 740, 1850, 940], done)
    s.text((1350, 790), "submit brief", 34, PAPER, "regular", done, "lm")
    s.text((1820, 790), "ok", 34, GREEN, "bold", done, "rm")
    s.text((1350, 880), "\"operating\" is wrong", 40, AMBER, "bold", done, "lm")


def fixed(s, spec):
    s.title("Version 4: code runs the search and sends the brief back", "Airtable again")
    back = cue(6, "the brief is sent back")
    s.shot(spec, SHOT, [back, cue(6, "not accepted yet")])
    steps = [("Agent says", "operating", AMBER, 0.6), ("Code searches", "\"Airtable acquired\"", "#c9b8ff", cue(6, "code runs")),
             ("Sent back", "not accepted yet", RED, back), ("Agent looks again", "acquired", GREEN, cue(6, "The agent looks"))]
    for k, (name, value, colour, start) in enumerate(steps):
        y = 195 + k * 194
        s.card([1320, y, 1850, y + 160], start)
        s.text((1355, y + 24), name, 31, DIM, "regular", start)
        s.text((1355, y + 72), value, 46, colour, "bold", start)
        if k:
            p = s.on(start)
            if p > 0:
                s.draw.polygon([(1570, y - 25), (1600, y - 25), (1585, y - 8)], fill=mix(VIOLET, p))


def results(s, spec):
    s.title("12 companies the first two versions had never seen", "Correct answers, by version")
    top, base = 270, 800
    s.draw.line([(110, base), (1230, base)], fill="#5a4690", width=3)
    starts = [cue(7, "four out of eighteen"), cue(7, "four out of eighteen") + 0.8, cue(7, "twenty-three out"), cue(7, "Version four got")]
    for k, (name, right, runs) in enumerate([("v1", 4, 18), ("v2", 20, 24), ("v3", 23, 24), ("v4", 12, 12)]):
        p = ease((s.t - starts[k]) / 0.9)
        x = 150 + k * 275
        s.text((x + 100, 820), name, 42, DIM, "bold", 0.2, "ma")
        if p <= 0:
            continue
        y = base - (base - top) * right / runs * p
        s.draw.rounded_rectangle([x, y, x + 200, base], 14, fill="#5b4a78" if k == 0 else VIOLET if k < 3 else "#4f8f6a")
        s.draw.rectangle([x, base - 14, x + 200, base], fill="#5b4a78" if k == 0 else VIOLET if k < 3 else "#4f8f6a")
        s.draw.text((x + 100, y - 14), f"{right} of {runs}", font=font(44, "bold"), fill=PAPER, anchor="mb")
    note = cue(7, "but I wrote it")
    s.text((675, 890), "v4 was written after v3's misses here, with one run each.", 31, AMBER, "regular", note, "ma")
    cost = cue(7, "It also costs")
    s.text((1320, 215), "V1 TO V4, LIST PRICE", 28, DIM, "bold", cost)
    for k, (name, was, now) in enumerate([("Cost per 100 companies", "$0.69", "$0.36"), ("Tokens per company", "27,802", "9,713"),
                                          ("Median time", "23.4 s", "15.6 s")]):
        y, start = 265 + k * 205, cost + 0.35 * k
        s.card([1320, y, 1850, y + 180], start)
        s.text((1355, y + 24), name, 32, DIM, "regular", start)
        s.text((1355, y + 82), was, 48, DIM, "regular", start)
        s.text((1580, y + 82), "to", 34, DIM, "regular", start)
        s.text((1640, y + 76), now, 54, GREEN, "bold", start)


def close(s, spec):
    s.text((960, 150), "An error rate tells you what broke.", 62, "#cfc7da", "bold", 0.2, "mm")
    s.text((960, 240), "A trace can show you what never happened.", 70, PAPER, "bold", cue(8, "A trace can"), "mm")
    timeline(s, 360, 0.3, cue(8, "what never"))
    s.text((960, 905), "github.com/Amzat19/lead-research-agent", 40, "#c9b8ff", "mono", cue(8, "what never") + 0.6, "mm")


def timeline(s, top, start, gone):
    rows = [("search_news  \"Airtable\"", 0, 300, "ok"), ("find_open_roles", 0, 380, "ok"), ("fetch_page", 330, 520, "ok"),
            ("search_news  \"Airtable acquired\"", None, None, "never called"), ("submit_brief  \"operating\"", 850, 40, "ok, and wrong")]
    for k, (name, x, wide, status) in enumerate(rows):
        y, begin = top + k * 98, gone if x is None else start + k * 0.2
        colour = RED if x is None else AMBER if "wrong" in status else GREEN
        s.text((130, y + 24), name, 34, colour if x is None else "#cfc7da", "mono", begin, "lm")
        s.text((1800, y + 24), status, 36, colour, "bold", begin, "rm")
        if x is None:
            s.dashed([800, y + 4, 1520, y + 44], RED, begin)
        else:
            p = s.on(begin, 0.7)
            if p > 0:
                left = 800 + x * 0.8
                s.draw.rounded_rectangle([left, y + 6, left + max(14, wide * 0.8 * p), y + 42], 9, fill=VIOLET)


SCENES = {f.__name__: f for f in (hook, flow, run, wrong, empty, missing, fixed, results, close)}


def frame(i, t):
    stage = Stage(i, t)
    SCENES[SLIDES[i]["scene"]](stage, SLIDES[i])
    return stage.finish()
