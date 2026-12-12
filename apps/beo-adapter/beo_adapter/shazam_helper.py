"""Shazam, in a process of its own.

Run by the interpreter of the environment shazamio is installed in, which is
not the service's: shazamio needs numpy and more, and its work on a snippet
must never hold up the capture. It imports nothing from this package.

Protocol, repeated for as long as stdin stays open: four bytes big-endian
length, then a WAV file of that length; one JSON line back, with title,
artist, album, cover and isrc, {} for no match, or {"error": ...}.
"""
import asyncio
import json
import struct
import sys


def describe(answer: dict) -> dict:
    track = answer.get("track") or {}
    if not track.get("title"):
        return {}
    album = ""
    for section in track.get("sections") or []:
        for item in section.get("metadata") or []:
            if item.get("title") == "Album":
                album = item.get("text") or ""
    return {"title": track.get("title", ""), "artist": track.get("subtitle", ""),
            "album": album, "cover": (track.get("images") or {}).get("coverart", ""),
            "isrc": track.get("isrc", "")}


def serve() -> None:
    from shazamio import Shazam
    shazam = Shazam()
    loop = asyncio.new_event_loop()
    stdin, stdout = sys.stdin.buffer, sys.stdout
    while True:
        head = stdin.read(4)
        if len(head) < 4:
            return
        wav = stdin.read(struct.unpack(">I", head)[0])
        try:
            out = describe(loop.run_until_complete(shazam.recognize(wav)))
        except Exception as e:      # noqa: BLE001
            out = {"error": "%s: %s" % (type(e).__name__, e)}
        stdout.write(json.dumps(out) + "\n")
        stdout.flush()


if __name__ == "__main__":
    serve()
