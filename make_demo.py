"""Build evidence/demo.mp4 from one real run plus the Sentry screenshots.

  python make_demo.py record "Brex" "Corporate cards."   run the agent, save each line with its time
  python make_demo.py voice                              read the narration in slides.json aloud (Gemini TTS)
  python make_demo.py render                             draw the video at the recorded speed

Needs two extra packages: pip install av pillow
"""
import json
import sys
from pathlib import Path

RECORDING = Path("evidence/demo-run.json")
VIDEO = Path("evidence/demo.mp4")
W, H, FPS = 1920, 1080, 12
INK, PAPER, DIM, RED, GREEN = "#1b1523", "#f7f5fa", "#9b91a8", "#ff7a6b", "#7ddf9a"

VOICE = "Charon"
STYLE = "a calm, confident developer explaining a discovery to a friend, natural and warm, steady pace"

SLIDES = json.loads(Path("evidence/slides.json").read_text("utf-8")) if Path("evidence/slides.json").exists() else []


def record(company: str, note: str) -> None:
    import ask
    result = ask.main(company, note)
    RECORDING.write_text(json.dumps({"command": f'python ask.py "{company}" "{note}"', "lines": ask.LOG,
                                     "trace_id": result["trace_id"]}, indent=1), "utf-8")


def voice_file(i: int) -> Path:
    return Path(f"evidence/video/voice-{i}.wav")


def voice(*only: str) -> None:
    """One request per scene. Pass scene numbers to redo just those."""
    import base64
    import os

    from dotenv import load_dotenv
    from google import genai

    load_dotenv()
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options={"api_version": "v1beta"})
    for i, slide in enumerate(SLIDES):
        if only and str(i) not in only:
            continue
        spoken = client.interactions.create(
            model="gemini-3.8-flash-tts",
            input=[{"type": "user_input", "content": [{
                "type": "text", "text": slide["say"],
                "annotations": [{"type": "speech_metadata", "style": STYLE}]}]}],
            response_format={"type": "audio"},
            generation_config={"speech_config": [{"voice": VOICE}]})
        voice_file(i).write_bytes(base64.b64decode(spoken.output_audio.data))
        print(voice_file(i), f"{seconds(i):.1f}s", flush=True)


def seconds(i: int) -> float:
    import wave
    if not voice_file(i).exists():
        return 0
    with wave.open(str(voice_file(i))) as sound:
        return sound.getnframes() / sound.getframerate()


def render() -> None:
    import textwrap
    import wave

    import av
    from PIL import Image, ImageDraw, ImageFont

    fonts = Path("C:/Windows/Fonts")
    mono = ImageFont.truetype(str(fonts / "consola.ttf"), 29)
    big = ImageFont.truetype(str(fonts / "segoeuib.ttf"), 74)
    head = ImageFont.truetype(str(fonts / "segoeuib.ttf"), 46)
    body = ImageFont.truetype(str(fonts / "segoeui.ttf"), 36)

    def blank(colour):
        image = Image.new("RGB", (W, H), colour)
        return image, ImageDraw.Draw(image)

    def text_slide(slide, shown):
        """Lines appear one after another. The last one shown is bright."""
        image, draw = blank(INK)
        y = 190
        for line in textwrap.wrap(slide["title"], 42):
            draw.text((130, y), line, font=big, fill=PAPER)
            y += 96
        y += 40
        for row in slide.get("rows", []):
            for x, cell in zip((130, 860, 1110, 1360, 1610), row):
                draw.text((x, y), cell, font=body, fill=DIM if row is slide["rows"][0] else PAPER)
            y += 68
        y += 20 if "rows" in slide else 0
        for i, line in enumerate(slide.get("lines", [])[:shown]):
            for part in textwrap.wrap(line, 88):
                draw.text((130, y), part, font=body, fill=PAPER if i == shown - 1 else DIM)
                y += 52
            y += 18
        return image

    def shot_slide(slide, marked):
        image, draw = blank(INK)
        draw.text((60, 26), slide["title"], font=head, fill=PAPER)
        draw.text((60, 92), slide["text"], font=body, fill="#cfc7da")
        shot = Image.open(slide["image"]).convert("RGB")
        left, top, right, bottom = slide["crop"]
        shot = shot.crop(slide["crop"])
        scale = min((W - 80) / shot.width, (H - 200) / shot.height)
        shot = shot.resize((int(shot.width * scale), int(shot.height * scale)), Image.LANCZOS)
        x, y = (W - shot.width) // 2, 168
        image.paste(shot, (x, y))
        if marked:
            for box in slide.get("boxes", []):
                draw.rounded_rectangle([x + (box[0] - left) * scale, y + (box[1] - top) * scale,
                                        x + (box[2] - left) * scale, y + (box[3] - top) * scale],
                                       radius=14, outline="#ff3b30", width=6)
        return image

    def terminal(lines, command):
        image, draw = blank("#14101a")
        rows = [("> " + command, PAPER), ("", PAPER)]
        for _, line in lines:
            colour = (RED if line.startswith("    !") else "#b9a7ff" if line.startswith("  >")
                      else GREEN if line.startswith(("status", "verdict")) else PAPER)
            rows += [(part, colour) for part in textwrap.wrap(line, 108) or [""]]
        draw.text((60, 40), "The finished agent running, at real speed", font=head, fill=PAPER)
        for i, (row, colour) in enumerate(rows[-24:]):
            draw.text((60, 140 + i * 37), row, font=mono, fill=colour)
        return image

    with av.open(str(VIDEO), "w") as out:
        stream = out.add_stream("libx264", rate=FPS)
        codec = stream.codec_context
        codec.width, codec.height, codec.pix_fmt, codec.options = W, H, "yuv420p", {"crf": "18"}
        sound = out.add_stream("aac", rate=24000)
        sound.codec_context.layout, sound.codec_context.bit_rate = "mono", 128_000
        track = bytearray()
        total = 0

        def hold(image, seconds):
            nonlocal total
            frame = av.VideoFrame.from_image(image)
            for _ in range(max(1, round(seconds * FPS))):
                frame.pts = total
                total += 1
                out.mux(stream.encode(frame))

        for number, slide in enumerate(SLIDES):
            print(f"{total / FPS:5.1f}s  {slide.get('title', slide['kind'])}")
            # Each scene lasts at least as long as its narration, plus a short breath.
            slide["hold"] = max(slide["hold"], seconds(number) + 1.1) if slide["kind"] != "run" else slide["hold"]
            begins = total / FPS + (3 if slide["kind"] == "run" else 0.4)
            track.extend(bytes(max(0, 2 * int(begins * 24000) - len(track))))
            if voice_file(number).exists():
                with wave.open(str(voice_file(number))) as spoken:
                    track += spoken.readframes(spoken.getnframes())
            if slide["kind"] == "run":
                run = json.loads(RECORDING.read_text("utf-8"))
                hold(terminal([], run["command"]), 1)
                for i, (when, _) in enumerate(run["lines"]):
                    later = run["lines"][i + 1][0] if i + 1 < len(run["lines"]) else when + slide["hold"]
                    if later - when >= 1 / FPS:
                        hold(terminal(run["lines"][: i + 1], run["command"]), later - when)
            elif slide["kind"] == "shot":
                hold(shot_slide(slide, False), 2)
                hold(shot_slide(slide, True), slide["hold"] - 2)
            else:
                steps = len(slide.get("lines", [])) or 1
                for i in range(1, steps + 1):
                    hold(text_slide(slide, i), slide["hold"] / steps)
        out.mux(stream.encode())
        track.extend(bytes(max(0, 2 * int(total / FPS * 24000) - len(track))))
        for at in range(0, len(track) // 2, 1024):
            chunk = bytes(track[2 * at: 2 * (at + 1024)])
            frame = av.AudioFrame("s16", "mono", len(chunk) // 2)
            frame.planes[0].update(chunk + bytes(frame.planes[0].buffer_size - len(chunk)))
            frame.sample_rate, frame.pts = 24000, at
            out.mux(sound.encode(frame))
        out.mux(sound.encode())
    print(f"{VIDEO}: {total / FPS:.0f} seconds")


if __name__ == "__main__":
    {"record": record, "voice": voice, "render": render}[sys.argv[1]](*sys.argv[2:])
