import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from hydrogram import Client

CHAT = int(os.environ["CHAT"])
STATUS_MSG = int(os.environ["STATUS_MSG"])
MESSAGE_IDS = json.loads(os.environ["VIDEO_MESSAGE_IDS"])
HEIGHT = os.environ.get("HEIGHT", "720")
MODE = os.environ.get("MODE", "normal")
BOT_TOKEN = os.environ["BOT_TOKEN"]
API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
MAX_INPUT = 4 * 1024**3
MAX_OUTPUT = 2 * 1024**3


def run(args):
    subprocess.run(args, check=True)


def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,width,height",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True
    )
    data = json.loads(result.stdout)
    video = next((x for x in data.get("streams", []) if x.get("codec_type") == "video"), None)
    if not video:
        raise RuntimeError("یکی از فایل‌های آلبوم ویدیوی معتبر نیست.")
    duration = float(data.get("format", {}).get("duration", 0) or 0)
    return max(0.1, duration), int(video.get("width", 0)), int(video.get("height", 0)), any(
        x.get("codec_type") == "audio" for x in data.get("streams", [])
    )


def bot_edit(text):
    payload = json.dumps({
        "chat_id": CHAT, "message_id": STATUS_MSG, "text": text,
        "reply_markup": {"inline_keyboard": []}
    }).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText",
        data=payload, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        result = json.loads(response.read().decode())
        if not result.get("ok"):
            raise RuntimeError("به‌روزرسانی وضعیت تلگرام انجام نشد.")


async def main():
    if not isinstance(MESSAGE_IDS, list) or not MESSAGE_IDS or len(MESSAGE_IDS) > 10:
        raise RuntimeError("فهرست ویدئوهای آلبوم معتبر نیست.")
    work = Path(tempfile.mkdtemp(prefix="tg-album-"))
    app = Client("album-session", api_id=API_ID, api_hash=API_HASH,
                 bot_token=BOT_TOKEN, in_memory=True)
    try:
        bot_edit("در حال اتصال به تلگرام و دریافت ویدئوهای آلبوم… ⬇️")
        await app.start()
        normalized = []
        total_input = 0
        target_height = int(HEIGHT) if str(HEIGHT).isdigit() else 720
        target_height = max(240, min(1080, target_height))
        for index, message_id in enumerate(MESSAGE_IDS, 1):
            message = await app.get_messages(CHAT, int(message_id))
            if not message:
                raise RuntimeError(f"ویدئوی شماره {index} در تلگرام پیدا نشد.")
            media = message.video or message.document
            if not media or (message.document and not str(media.mime_type or "").startswith("video/")):
                continue
            raw = work / f"source_{index}"
            downloaded = await app.download_media(message, file_name=str(raw))
            if not downloaded:
                raise RuntimeError(f"دریافت ویدئوی شماره {index} ناموفق بود.")
            source = Path(downloaded)
            if not source.exists() or not source.stat().st_size:
                raise RuntimeError(f"فایل ویدئوی شماره {index} خالی است.")
            total_input += source.stat().st_size
            if total_input > MAX_INPUT:
                raise RuntimeError("حجم مجموع ویدئوهای آلبوم از سقف ۴ گیگابایت بیشتر است.")
            duration, _, _, has_audio = probe(source)
            target = work / f"normalized_{index:02d}.mp4"
            scale = "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1"
            common = ["-vf", scale, "-r", "30", "-c:v", "libx264",
                      "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"]
            if has_audio:
                cmd = ["ffmpeg", "-y", "-i", str(source), "-map", "0:v:0", "-map", "0:a:0",
                       *common, "-c:a", "aac", "-b:a", "96k", "-ar", "44100",
                       "-ac", "2", "-movflags", "+faststart", str(target)]
            else:
                cmd = ["ffmpeg", "-y", "-i", str(source), "-f", "lavfi", "-i",
                       "anullsrc=channel_layout=stereo:sample_rate=44100", "-t", str(duration),
                       "-map", "0:v:0", "-map", "1:a:0", *common,
                       "-c:a", "aac", "-b:a", "96k", "-ar", "44100", "-ac", "2",
                       "-shortest", "-movflags", "+faststart", str(target)]
            run(cmd)
            normalized.append(target)
            bot_edit(f"آماده‌سازی آلبوم… {index} از {len(MESSAGE_IDS)} ویدئو تکمیل شد.")
        if not normalized:
            raise RuntimeError("هیچ ویدئوی قابل پردازشی در آلبوم پیدا نشد.")
        concat_file = work / "concat.txt"
        concat_file.write_text("".join(f"file '{p.as_posix()}'\n" for p in normalized), encoding="utf-8")
        merged = work / "merged.mp4"
        bot_edit("در حال اتصال ویدئوها به ترتیب آلبوم… 🎞")
        run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
             "-c", "copy", "-movflags", "+faststart", str(merged)])
        duration, _, _, _ = probe(merged)
        output = work / "album_compressed.mp4"
        crf = 34 if MODE == "smaller" else 27 if MODE == "quality" else 31
        if MODE == "normal":
            crf = 31
        max_height = 480 if HEIGHT.lower() == "small" else target_height
        vf = f"scale=-2:'min({max_height},ih)'"
        bot_edit("در حال فشرده‌سازی ویدیوی نهایی آلبوم… ⏳")
        run(["ffmpeg", "-y", "-i", str(merged), "-map", "0:v:0", "-map", "0:a?",
             "-c:v", "libx264", "-crf", str(crf), "-preset", "faster",
             "-vf", vf, "-c:a", "aac", "-b:a", "64k",
             "-movflags", "+faststart", str(output)])
        if not output.exists() or not output.stat().st_size:
            raise RuntimeError("ساخت ویدیوی نهایی آلبوم ناموفق بود.")
        if output.stat().st_size >= MAX_OUTPUT:
            raise RuntimeError("حجم خروجی آلبوم برای ارسال بیش از حد مجاز است.")
        out_duration, width, height, _ = probe(output)
        reduction = max(0, round((1 - output.stat().st_size / total_input) * 100))
        caption = (
            "✅ اتصال و فشرده‌سازی آلبوم انجام شد\n"
            f"تعداد ویدئوها: {len(normalized)}\n"
            f"حجم اولیه: {total_input / 1024**2:.1f} مگابایت\n"
            f"حجم نهایی: {output.stat().st_size / 1024**2:.1f} مگابایت\n"
            f"کاهش حجم: {reduction}٪"
        )
        bot_edit("در حال ارسال ویدیوی نهایی آلبوم… ⬆️")
        await app.send_video(CHAT, str(output), caption=caption,
                             duration=int(out_duration), width=width, height=height,
                             supports_streaming=True)
        try:
            bot_edit("✅ آلبوم با موفقیت پردازش و ارسال شد.")
        except Exception:
            pass
    except Exception as exc:
        detail = str(exc).replace(BOT_TOKEN, "[مخفی]")
        print("Album processing failed:", detail[:500])
        try:
            bot_edit("❌ پردازش آلبوم انجام نشد.\n" + detail[:700])
        except Exception as status_exc:
            print("Could not update album status:", type(status_exc).__name__)
        raise
    finally:
        try:
            await app.stop()
        except Exception:
            pass
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
