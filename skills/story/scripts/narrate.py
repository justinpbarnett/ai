"""Render local, single-voice audio for a blind reading. No network calls."""

import base64
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[1] / "assets" / "listen.html"


def narrate(text):
    with tempfile.TemporaryDirectory() as tmp:
        sound = Path(tmp) / "reading.aiff"
        mp3 = sound.with_suffix(".mp3")
        try:
            subprocess.run(
                ["say", "-v", "Daniel", "-r", "157", "-o", str(sound)],
                input=text,
                text=True,
                check=True,
            )
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-i",
                    str(sound),
                    "-map_metadata",
                    "-1",
                    "-ac",
                    "1",
                    "-ar",
                    "22050",
                    "-b:a",
                    "48k",
                    str(mp3),
                ],
                check=True,
            )
            audio = mp3.read_bytes()
        except subprocess.CalledProcessError as exc:
            raise ValueError(
                f"Local audio failed in {exc.cmd[0]}. Check the Daniel voice "
                "and ffmpeg, or omit --listen to create text sheets."
            ) from exc
    if not audio:
        raise ValueError("The local voice returned no audio")
    return "data:audio/mpeg;base64," + base64.b64encode(audio).decode("ascii")


def record(cases):
    for command in ("say", "ffmpeg"):
        if not shutil.which(command):
            raise ValueError(
                f"--listen needs macOS say and ffmpeg. Missing {command}. "
                "Omit --listen to create text sheets."
            )
    unique = dict.fromkeys(text for _, texts in cases.values() for text in texts)
    return {text: narrate(text) for text in unique}


def page(mode, pairs):
    # Neither the case IDs nor the key should reach the browser. Treat even
    # a manuscript containing a literal closing script tag as plain text.
    data = json.dumps({"mode": mode, "pairs": pairs}).replace("<", r"\u003c")
    return TEMPLATE.read_text(encoding="utf-8").replace("__PACKET__", data)
