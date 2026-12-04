"""
YouTube Shorts generator for AI Robot Shorts channel.
Reads an episode JSON config, generates Korean TTS audio via edge-tts,
renders 1080x1920 frames with subtitles via Pillow, and muxes MP4 via ffmpeg.
"""

import argparse
import asyncio
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import edge_tts
import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

WIDTH = 1080
HEIGHT = 1920
FPS = 30
DEFAULT_VOICE = "ko-KR-InJoonNeural"
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\malgunbd.ttf",
    r"C:\Windows\Fonts\malgun.ttf",
    r"C:\Windows\Fonts\NanumGothicBold.ttf",
]


def get_font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip() if current else word
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [text]


def render_scene_image(image_path: Path | None, subtitle: str, out_path: Path) -> None:
    if image_path and image_path.exists():
        img = Image.open(image_path).convert("RGB")
        src_ratio = img.width / img.height
        dst_ratio = WIDTH / HEIGHT
        if src_ratio > dst_ratio:
            new_w = int(img.height * dst_ratio)
            left = (img.width - new_w) // 2
            img = img.crop((left, 0, left + new_w, img.height))
        else:
            new_h = int(img.width / dst_ratio)
            top = (img.height - new_h) // 2
            img = img.crop((0, top, img.width, top + new_h))
        img = img.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)
    else:
        img = Image.new("RGB", (WIDTH, HEIGHT), (14, 18, 28))

    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    ov_draw = ImageDraw.Draw(overlay)
    # Subtle dark gradient band at the lower third for readable subtitles
    ov_draw.rectangle([(0, HEIGHT - 620), (WIDTH, HEIGHT - 180)], fill=(0, 0, 0, 155))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")

    draw = ImageDraw.Draw(img)
    font = get_font(62)
    lines = wrap_text(draw, subtitle, font, WIDTH - 140)

    line_height = 84
    total_h = len(lines) * line_height
    start_y = HEIGHT - 400 - total_h // 2

    for i, line in enumerate(lines):
        bbox = draw.textbbox((0, 0), line, font=font)
        text_w = bbox[2] - bbox[0]
        x = (WIDTH - text_w) // 2
        y = start_y + i * line_height
        # Outline + white text
        draw.text((x, y), line, font=font, fill=(255, 255, 255), stroke_width=5, stroke_fill=(0, 0, 0))

    img.save(out_path, "PNG")


async def synthesize_tts(text: str, voice: str, out_mp3: Path) -> None:
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(str(out_mp3))


def get_audio_duration(ffmpeg_exe: str, audio_path: Path) -> float:
    result = subprocess.run(
        [ffmpeg_exe, "-i", str(audio_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not match:
        return 3.0
    h, m, s = int(match.group(1)), int(match.group(2)), float(match.group(3))
    return h * 3600 + m * 60 + s


def run_ffmpeg(cmd: list[str]) -> None:
    res = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg failed ({res.returncode}):\n{res.stderr}")


def build_shorts(episode_json: Path, output_mp4: Path) -> None:
    data = json.loads(episode_json.read_text(encoding="utf-8"))
    voice = data.get("voice", DEFAULT_VOICE)
    scenes = data["scenes"]
    base_dir = episode_json.parent
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        clip_paths: list[Path] = []

        for idx, scene in enumerate(scenes, start=1):
            text = scene["text"].strip()
            img_rel = scene.get("image")
            img_path = (base_dir / img_rel) if img_rel else None

            audio_path = tmp_dir / f"scene_{idx:02d}.mp3"
            frame_path = tmp_dir / f"scene_{idx:02d}.png"
            clip_path = tmp_dir / f"clip_{idx:02d}.mp4"

            asyncio.run(synthesize_tts(text, voice, audio_path))
            duration = scene.get("duration") or (get_audio_duration(ffmpeg_exe, audio_path) + 0.25)
            render_scene_image(img_path, text, frame_path)

            run_ffmpeg(
                [
                    ffmpeg_exe,
                    "-y",
                    "-loop", "1",
                    "-i", str(frame_path),
                    "-i", str(audio_path),
                    "-c:v", "libx264",
                    "-threads", "2",
                    "-preset", "veryfast",
                    "-tune", "stillimage",
                    "-t", f"{duration:.3f}",
                    "-pix_fmt", "yuv420p",
                    "-r", str(FPS),
                    "-c:a", "aac",
                    "-b:a", "192k",
                    str(clip_path),
                ]
            )
            clip_paths.append(clip_path)

        concat_list = tmp_dir / "concat.txt"
        concat_list.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in clip_paths),
            encoding="utf-8",
        )

        run_ffmpeg(
            [
                ffmpeg_exe,
                "-y",
                "-f", "concat",
                "-safe", "0",
                "-i", str(concat_list),
                "-c", "copy",
                str(output_mp4),
            ]
        )

    print(f"Created Shorts video: {output_mp4}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build YouTube Shorts MP4 from episode JSON.")
    parser.add_argument("episode_json", type=Path, help="Path to episode script.json")
    parser.add_argument("-o", "--output", type=Path, required=True, help="Output MP4 path")
    args = parser.parse_args()
    build_shorts(args.episode_json, args.output)


if __name__ == "__main__":
    main()
