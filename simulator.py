"""Play the full demo through the real signed WebSocket on loopback."""

import argparse
import asyncio
import json
import re
import secrets
import shutil
import socket
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from twilio.request_validator import RequestValidator
from websockets.asyncio.client import connect

from app import Settings, create_app
from engine import CASE, NO, YES, ROOT, normalize, stated_links

NUMBERS = dict(zip(("one", "two", "three", "four", "five"), range(1, 6)))


def tool(name, **arguments):
    return {"name": name, "id": f"call_{uuid4().hex}",
            "arguments": arguments, "raw_arguments": json.dumps(arguments)}


async def simulated_dialogue(game, history):
    utterance = history[-1]["content"]
    text = normalize(utterance)
    if text == "are you alone":
        yield "I'm alone in the bedroom."
        await asyncio.sleep(1)
        yield " Please don't leave."
    elif game.pending and (re.fullmatch(YES, text) or re.fullmatch(NO, text)):
        yield tool("confirm_accusation")
    elif text.startswith("play") and (number := re.search(r"\b([1-5]|one|two|three|four|five)\b", text)):
        raw = number.group(1)
        yield tool("play_tape", number=NUMBERS[raw] if raw in NUMBERS else int(raw))
    elif text == "hold the line":
        yield tool("hold_line")
    elif stated_links(utterance):
        yield tool("link_clues")
    elif "behind the glass" in text:
        yield tool("accuse", behind_the_glass="Ananya" if "ananya" in text else "Rohan",
                   trust_devraj="i trust devraj" in text)
    else:
        yield "I'm listening."


async def simulated_sms(to, text, callback):
    return "SM" + uuid4().hex, "simulated"


async def receive(ws, timeout=18):
    return json.loads(await asyncio.wait_for(ws.recv(), timeout))


async def send(ws, kind, **fields):
    await ws.send(json.dumps({"type": kind, **fields}))


async def listen_to(player, name, interrupt=False):
    process = await asyncio.create_subprocess_exec(
        player, "-loglevel", "error", "-nodisp", "-autoexit", str(ROOT / "audio" / name),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    if interrupt:
        await asyncio.sleep(.8)
        if process.returncode is None:
            process.terminate()
    await process.wait()
    if process.returncode and not interrupt:
        raise RuntimeError(f"ffplay failed to play {name}")


async def run_step(voice, http, transcript, *, player, final, interrupt):
    print(f"Caller  {transcript}", flush=True)
    await send(voice, "prompt", voicePrompt=transcript, last=True)
    parts, clips = [], []
    text_done = False
    while not text_done or (final and "tape-6.mp3" not in clips):
        frame = await receive(voice)
        if frame["type"] == "play":
            name = Path(frame["source"]).name
            response = await http.get(frame["source"])
            response.raise_for_status()
            if not response.headers["content-type"].startswith("audio/mpeg"):
                raise RuntimeError(f"{name} was not served as MP3")
            clips.append(name)
            print(f"Relay   {name}", flush=True)
        elif frame["type"] == "text":
            parts.append(frame["token"])
            text_done = frame["last"]
        elif frame["type"] == "end":
            raise RuntimeError("The session ended before its expected playback")
    spoken = "".join(parts)
    print(f"Meera   {spoken}", flush=True)
    if player:
        for name in clips[:1] if interrupt else clips:
            await listen_to(player, name, interrupt)
    if interrupt:
        await send(voice, "interrupt", utteranceUntilInterrupt="", durationUntilInterruptMs=800)
        print("Relay   Tape barge-in", flush=True)
    else:
        await send(voice, "info", name="tokensPlayed", value=spoken)
    return clips, spoken


async def play_demo(settings, *, live_model, player, pace=0):
    signature = RequestValidator(settings.twilio_auth_token).compute_signature(settings.ws_origin + "/ws", {})
    headers = {"X-Twilio-Signature": signature}
    async with (
        connect(settings.ws_origin + "/board", proxy=None) as board,
        connect(settings.ws_origin + "/ws", additional_headers=headers, proxy=None) as voice,
        httpx.AsyncClient(trust_env=False) as http,
    ):
        await receive(board)
        await send(voice, "setup", callSid="CA" + uuid4().hex, **{"from": "+12025550123"})
        print(f"Meera   {CASE['welcome']}", flush=True)
        if not live_model:
            await send(voice, "prompt", voicePrompt="Are you alone?", last=True)
            first = await receive(voice)
            assert first["token"] == "I'm alone in the bedroom."
            await send(voice, "interrupt", utteranceUntilInterrupt=first["token"],
                       durationUntilInterruptMs=260)
            print("Relay   Speech barge-in", flush=True)

        steps = [
            ("Play tape two.", "tape-2.mp3"),
            ("Play tape four.", "tape-4.mp3"),
            ("The knock matches the whisper.", None),
            ("Play tape five.", "tape-5.mp3"),
            ("Devraj knew all along.", None),
            ("Play tape one.", "tape-1.mp3"),
            ("The snip matches Meera's hum.", None),
            ("Ananya is behind the glass. I trust Devraj.", None),
            ("Yes, that's my final answer.", "tape-6.mp3"),
        ]
        for index, (transcript, expected_clip) in enumerate(steps):
            if pace:
                await asyncio.sleep(pace)
            clips, spoken = await run_step(voice, http, transcript, player=player,
                                           interrupt=index == 0, final=expected_clip == "tape-6.mp3")
            if expected_clip and expected_clip not in clips:
                raise RuntimeError(f"Expected {expected_clip}, got {clips}")
            if index == len(steps) - 2 and spoken != CASE["lines"]["confirm"]:
                raise RuntimeError(f"Expected a confirmation question, got {spoken!r}")

        assert (await receive(voice, timeout=65))["type"] == "end"
        while True:
            current = (await receive(board))["calls"][-1]
            if len(current["sms"]) == 2 and all(item["status"] == "simulated" for item in current["sms"]):
                break
        assert current["ending"]["id"] == "A"
        assert current["plays_left"] == 1
        assert current["edges"] == [["tape_1", "tape_5"], ["tape_2", "tape_4"]]
        assert current["highlights"] == ["tape_5"]
        assert [item["text"] for item in current["sms"]] == [
            CASE["connections"]["ananya_in_walls"]["sms"], CASE["endings"]["A"]["sms"],
        ]
        print(f"\nEnding A reached. Tape 6 played. {len(current['sms'])} simulated SMS. "
              f"{current['plays_left']} first play left.", flush=True)


async def main(args):
    player = shutil.which("ffplay") if args.listen else None
    if args.listen and not player:
        raise SystemExit("--listen requires ffplay on PATH.")
    env = Settings.from_env()
    if args.live_model and not env.openai_api_key:
        raise SystemExit("--live-model requires OPENAI_API_KEY.")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", args.port))
        port = listener.getsockname()[1]
        settings = replace(env, origin=f"http://127.0.0.1:{port}",
                           twilio_auth_token=secrets.token_urlsafe(32),
                           twilio_account_sid="", twilio_phone_number="", demo_mode=True)
        app = create_app(settings, stream=None if args.live_model else simulated_dialogue,
                         sms=simulated_sms, ending_delay=None if player else lambda *_: 0)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            for _ in range(300):
                if server.started:
                    break
                if serving.done():
                    await serving
                    raise RuntimeError("Simulator server did not start")
                await asyncio.sleep(.02)
            if not server.started:
                raise RuntimeError("Simulator server startup timed out")
            print(f"Evidence board  {settings.origin}/dashboard", flush=True)
            if args.pace:
                await asyncio.sleep(2 * args.pace)
            await play_demo(settings, live_model=args.live_model, player=player, pace=args.pace)
            if args.keep_open:
                print("The board is still live. Press Ctrl+C to close it.", flush=True)
                await serving
        finally:
            server.should_exit = True
            await serving


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="Loopback port. Use 0 for any free port.")
    parser.add_argument("--keep-open", action="store_true", help="Keep the evidence board online.")
    parser.add_argument("--listen", action="store_true", help="Play the MP3s locally with ffplay.")
    parser.add_argument("--pace", type=float, default=0, metavar="SECONDS",
                        help="Pause between demo turns so viewers can follow the board.")
    parser.add_argument("--live-model", action="store_true", help="Use OpenAI for intent and dialogue.")
    asyncio.run(main(parser.parse_args()))
