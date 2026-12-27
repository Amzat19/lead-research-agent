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


def render_scene(i: int) -> str:
    import av

    import scenes

    part = Path(f"evidence/video/part-{i}.mp4")
    with av.open(str(part), "w") as out:
        stream = out.add_stream("libx264", rate=scenes.FPS)
        codec = stream.codec_context
        codec.width, codec.height, codec.pix_fmt = scenes.W, scenes.H, "yuv420p"
        codec.options = {"crf": "19", "preset": "medium", "threads": "2"}
        for n in range(round(scenes.length(i) * scenes.FPS)):
            frame = av.VideoFrame.from_image(scenes.frame(i, n / scenes.FPS))
            frame.pts = n
            out.mux(stream.encode(frame))
        out.mux(stream.encode())
    return str(part)


def render() -> None:
    """Draw the scenes in parallel, then join them and lay the narration underneath."""
    import wave
    from concurrent.futures import ProcessPoolExecutor

    import av

    import scenes

    with ProcessPoolExecutor(3) as pool:
        parts = list(pool.map(render_scene, range(len(SLIDES))))
    track, frames = bytearray(), 0
    with av.open(str(VIDEO), "w", options={"movflags": "faststart"}) as out:
        picture = None
        sound = out.add_stream("aac", rate=24000)
        sound.codec_context.layout, sound.codec_context.bit_rate = "mono", 128_000
        for i, part in enumerate(parts):
            begins = frames / scenes.FPS + scenes.lead(i)
            track.extend(bytes(max(0, 2 * int(begins * 24000) - len(track))))
            with wave.open(str(voice_file(i))) as spoken:
                track += spoken.readframes(spoken.getnframes())
            with av.open(part) as piece:
                source = piece.streams.video[0]
                if picture is None:
                    picture = out.add_stream_from_template(source)
                step = round(1 / (scenes.FPS * source.time_base))
                for packet in piece.demux(source):
                    if packet.dts is None:
                        continue
                    packet.pts += frames * step
                    packet.dts += frames * step
                    packet.stream = picture
                    out.mux(packet)
            frames += round(scenes.length(i) * scenes.FPS)
            Path(part).unlink()
        track.extend(bytes(max(0, 2 * int(frames / scenes.FPS * 24000) - len(track))))
        for at in range(0, len(track) // 2, 1024):
            chunk = bytes(track[2 * at: 2 * (at + 1024)])
            frame = av.AudioFrame("s16", "mono", len(chunk) // 2)
            frame.planes[0].update(chunk + bytes(frame.planes[0].buffer_size - len(chunk)))
            frame.sample_rate, frame.pts = 24000, at
            out.mux(sound.encode(frame))
        out.mux(sound.encode())
    print(f"{VIDEO}: {frames / scenes.FPS:.0f} seconds")


if __name__ == "__main__":
    {"record": record, "voice": voice, "render": render}[sys.argv[1]](*sys.argv[2:])
