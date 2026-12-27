"""Build evidence/demo.mp4 from one real run plus the Sentry screenshots.

  python make_demo.py record "Brex" "Corporate cards."   run the agent, save each line with its time
  python make_demo.py render                             draw the video at the recorded speed

Needs two extra packages: pip install av pillow
"""
import json
import sys
from pathlib import Path

RECORDING = Path("evidence/demo-run.json")
VIDEO = Path("evidence/demo.mp4")
W, H, FPS = 1280, 720, 12
INK, PAPER, DIM, RED, GREEN = "#1b1523", "#f7f5fa", "#9b91a8", "#ff7a6b", "#7ddf9a"

SLIDES = json.loads(Path("evidence/slides.json").read_text("utf-8")) if Path("evidence/slides.json").exists() else []


def record(company: str, note: str) -> None:
    import ask
    result = ask.main(company, note)
    RECORDING.write_text(json.dumps({"command": f'python ask.py "{company}" "{note}"', "lines": ask.LOG,
                                     "trace_id": result["trace_id"]}, indent=1), "utf-8")


def render() -> None:
    import textwrap

    import av
    from PIL import Image, ImageDraw, ImageFont

    fonts = Path("C:/Windows/Fonts")
    mono = ImageFont.truetype(str(fonts / "consola.ttf"), 19)
    big = ImageFont.truetype(str(fonts / "segoeuib.ttf"), 46)
    head = ImageFont.truetype(str(fonts / "segoeuib.ttf"), 27)
    body = ImageFont.truetype(str(fonts / "segoeui.ttf"), 24)

    def blank(colour):
        image = Image.new("RGB", (W, H), colour)
        return image, ImageDraw.Draw(image)

    def text_slide(slide):
        image, draw = blank(INK)
        draw.text((90, 150), "\n".join(textwrap.wrap(slide["title"], 46)), font=big, fill=PAPER, spacing=12)
        y = 150 + 72 * len(textwrap.wrap(slide["title"], 46)) + 30
        for row in slide.get("rows", []):
            for x, cell in zip((90, 560, 720, 880, 1040), row):
                draw.text((x, y), cell, font=body, fill=DIM if row is slide["rows"][0] else PAPER)
            y += 46
        for line in textwrap.wrap(slide.get("text", ""), 92):
            draw.text((90, y), line, font=body, fill=DIM)
            y += 36
        return image

    def shot_slide(slide):
        image, draw = blank(INK)
        draw.text((40, 14), slide["title"], font=head, fill=PAPER)
        draw.text((40, 52), slide["text"], font=body, fill=DIM)
        shot = Image.open(slide["image"]).convert("RGB")
        if "crop" in slide:
            shot = shot.crop(slide["crop"])
        scale = min((W - 40) / shot.width, (H - 110) / shot.height)
        shot = shot.resize((int(shot.width * scale), int(shot.height * scale)), Image.LANCZOS)
        image.paste(shot, ((W - shot.width) // 2, 96))
        return image

    def terminal(lines, command):
        image, draw = blank("#14101a")
        rows = [("> " + command, PAPER), ("", PAPER)]
        for _, line in lines:
            colour = (RED if line.startswith("    !") else DIM if line.startswith("  >")
                      else GREEN if line.startswith(("status", "verdict")) else PAPER)
            rows += [(part, colour) for part in textwrap.wrap(line, 108, subsequent_indent="      ",
                                                              drop_whitespace=False) or [""]]
        for i, (row, colour) in enumerate(rows[-27:]):
            draw.text((36, 26 + i * 25), row, font=mono, fill=colour)
        return image

    with av.open(str(VIDEO), "w") as out:
        stream = out.add_stream("libx264", rate=FPS)
        codec = stream.codec_context
        codec.width, codec.height, codec.pix_fmt, codec.options = W, H, "yuv420p", {"crf": "20"}
        total = 0

        def hold(image, seconds):
            nonlocal total
            frame = av.VideoFrame.from_image(image)
            for _ in range(max(1, round(seconds * FPS))):
                frame.pts = total
                total += 1
                out.mux(stream.encode(frame))

        for slide in SLIDES:
            if slide["kind"] == "run":
                run = json.loads(RECORDING.read_text("utf-8"))
                for i, (when, _) in enumerate(run["lines"]):
                    later = run["lines"][i + 1][0] if i + 1 < len(run["lines"]) else when + slide["hold"]
                    if later - when >= 1 / FPS:
                        hold(terminal(run["lines"][: i + 1], run["command"]), later - when)
            else:
                hold((shot_slide if slide["kind"] == "shot" else text_slide)(slide), slide["hold"])
        out.mux(stream.encode())
    print(f"{VIDEO}: {total / FPS:.0f} seconds")


if __name__ == "__main__":
    record(*sys.argv[2:4]) if sys.argv[1] == "record" else render()
