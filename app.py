"""FastAPI entry point and Conversation Relay transport."""

import asyncio
import logging
import os
import re
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from xml.etree import ElementTree

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from mutagen import MutagenError
from mutagen.mp3 import MP3
from twilio.request_validator import RequestValidator

from engine import CASE, ROOT, Game, Outcome
from sms import Message, Outbox, SmsTransport, TwilioSMS

LOG = logging.getLogger("glass_widow")
History = list[dict]
Stream = Callable[[Game, History], AsyncGenerator[str | dict, None]]
CALL_SID = re.compile(r"CA[0-9a-fA-F]{32}")


@dataclass(frozen=True)
class Settings:
    origin: str = "http://127.0.0.1:8000"
    openai_api_key: str = field(default="", repr=False)
    openai_model: str = "gpt-4o-mini"
    twilio_account_sid: str = ""
    twilio_auth_token: str = field(default="", repr=False)
    twilio_phone_number: str = field(default="", repr=False)
    demo_mode: bool = False

    @classmethod
    def from_env(cls):
        load_dotenv(ROOT / ".env")
        host = os.getenv("HOST", "").strip() or cls.origin
        if "://" not in host:
            host = f"https://{host}"
        parsed = urlsplit(host)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment):
            raise ValueError("HOST must be a public hostname or an HTTP(S) origin")
        return cls(
            origin=host.rstrip("/"),
            openai_api_key=os.getenv("OPENAI_API_KEY", ""),
            openai_model=os.getenv("OPENAI_MODEL", "").strip() or cls.openai_model,
            twilio_account_sid=os.getenv("TWILIO_ACCOUNT_SID", ""),
            twilio_auth_token=os.getenv("TWILIO_AUTH_TOKEN", ""),
            twilio_phone_number=os.getenv("TWILIO_PHONE_NUMBER", ""),
            demo_mode=os.getenv("DEMO_MODE", "").casefold() == "true",
        )

    @property
    def ws_origin(self) -> str:
        scheme, domain = self.origin.split("://", 1)
        return f"{'wss' if scheme == 'https' else 'ws'}://{domain}"


def public_url(connection: Request | WebSocket, origin: str) -> str:
    path = connection.scope.get("raw_path", connection.url.path.encode()).decode("ascii")
    query = connection.scope["query_string"].decode("ascii")
    return origin + path + (f"?{query}" if query else "")


def valid_signature(connection: Request | WebSocket, settings: Settings, form=None) -> bool:
    signature = connection.headers.get("x-twilio-signature")
    if not signature or not settings.twilio_auth_token:
        return False
    validator = RequestValidator(settings.twilio_auth_token)
    if isinstance(connection, WebSocket):
        url = public_url(connection, settings.ws_origin)
        parsed = urlsplit(url)
        # Twilio documents a slash variant for signed WSS handshakes.
        slash = parsed._replace(path=parsed.path.rstrip("/") + "/").geturl()
        return any(validator.validate(candidate, {}, signature) for candidate in {url, slash})
    return validator.validate(public_url(connection, settings.origin), form, signature)


@dataclass
class Turn:
    user: str | None = None
    sent: str = ""
    heard: str = ""
    tool: dict | None = None

    def acknowledge(self, text: str, *, prefix: bool) -> None:
        # A report for a previous talk cycle cannot add text to this turn.
        sent = self.sent.lstrip()
        if prefix:
            if sent.startswith(text.lstrip()):
                self.heard = text.lstrip()
            return
        for candidate in (self.heard + text, f"{self.heard} {text.lstrip()}", text.lstrip()):
            if len(candidate) >= len(self.heard) and sent.startswith(candidate):
                self.heard = candidate
                return

    def messages(self) -> History:
        messages = [{"role": "user", "content": self.user}] if self.user else []
        if self.tool:
            messages.extend([
                {"role": "assistant", "content": None, "tool_calls": [self.tool]},
                {"role": "tool", "tool_call_id": self.tool["id"], "content": "Handled by the game."},
            ])
        if self.heard.strip():
            messages.append({"role": "assistant", "content": self.heard.strip()})
        return messages


@dataclass
class Call:
    sid: str
    caller: str
    game: Game = field(default_factory=Game)
    history: list[Turn] = field(default_factory=list)
    display_id: str = field(default_factory=lambda: uuid4().hex[:12])
    sms: list[Message] = field(default_factory=list)
    connected: bool = True

    def board_state(self) -> dict:
        game = self.game
        links = [link for key, link in CASE["connections"].items() if key in game.connections]
        return {
            "id": self.display_id, "connected": self.connected,
            "tapes": [{"id": key, "heard": key in game.heard,
                       "name": tape["name"] if key in game.heard else None}
                      for key, tape in CASE["tapes"].items()],
            "edges": [link["edge"] for link in links if "edge" in link],
            "highlights": [link["highlight"] for link in links if "highlight" in link],
            "plays_left": game.plays_left, "replays_left": game.replays_left,
            "hold_left": game.hold_left, "mood": game.mood["id"],
            "ending": ({"id": game.ending, "name": CASE["endings"][game.ending]["name"]}
                       if game.ending else None),
            "sms": [{"text": entry.text, "status": entry.status} for entry in self.sms],
        }


class Board:
    def __init__(self, calls: dict[str, Call], demo_mode: bool):
        self.calls = calls
        self.demo_mode = demo_mode
        self.listeners: set[asyncio.Queue] = set()

    def publish(self) -> None:
        for listener in self.listeners:
            if listener.empty():
                listener.put_nowait(None)

    async def listen(self, websocket: WebSocket) -> None:
        listener = asyncio.Queue(maxsize=1)
        self.listeners.add(listener)
        listener.put_nowait(None)

        async def send_updates():
            while True:
                await listener.get()
                await websocket.send_json({
                    "demo_mode": self.demo_mode,
                    "calls": [call.board_state() for call in list(self.calls.values())[-12:]],
                })

        updates = asyncio.create_task(send_updates())
        try:
            while (await websocket.receive())["type"] != "websocket.disconnect":
                continue
        finally:
            self.listeners.remove(listener)
            updates.cancel()
            await asyncio.gather(updates, return_exceptions=True)


def finale_seconds(audio: Path, name: str, line: str) -> float:
    try:
        duration = MP3(audio / name).info.length
    except (MutagenError, OSError):
        LOG.warning("Could not read finale duration (%s)", name)
        duration = 30
    # Relay has no documented MP3-complete event. Allow for the intro TTS and media fetch.
    return duration + len(line.split()) / 2 + 3


class Relay:
    def __init__(self, socket: WebSocket, call: Call, settings: Settings, stream: Stream | None,
                 audio: Path, board: Board, outbox: Outbox,
                 ending_delay: Callable[[str, str], float]):
        self.socket = socket
        self.call = call
        self.settings = settings
        self.stream = stream
        self.audio = audio
        self.board = board
        self.outbox = outbox
        self.ending_delay = ending_delay
        self.task: asyncio.Task | None = None
        self.finale: asyncio.Task | None = None
        self.turn: Turn | None = None

    @property
    def game(self) -> Game:
        return self.call.game

    async def text(self, token: str, *, last: bool) -> None:
        await self.socket.send_json({
            "type": "text", "token": token, "last": last,
            "interruptible": True, "preemptible": False,
        })
        if self.turn:
            self.turn.sent += token

    async def play(self, name: str, *, interruptible: bool = True) -> None:
        await self.socket.send_json({
            "type": "play", "source": f"{self.settings.origin}/audio/{name}",
            "loop": 1, "preemptible": False, "interruptible": interruptible,
        })

    async def finish(self, delay: float) -> None:
        await asyncio.sleep(delay)
        await self.socket.send_json({"type": "end"})

    async def emit(self, outcome: Outcome, *, delay: float = 0) -> None:
        if outcome.playback:
            clip = outcome.playback
            name = clip.audio
            if clip.fallback and not (self.audio / name).is_file():
                name = clip.fallback
            await self.play(name)
            self.game.commit_play(clip)
            self.board.publish()
            LOG.info("Tape sent (%s, %s)", clip.tape_id, clip.kind)
        if outcome.mood_audio:
            await self.play(outcome.mood_audio)
        await self.text(outcome.line, last=True)
        if outcome.ending_audio:
            await self.play(outcome.ending_audio, interruptible=False)
            self.finale = asyncio.create_task(self.finish(delay))

    def dispatch(self, name: str, arguments: dict, transcript: str) -> Outcome:
        match name:
            case "play_tape":
                number = arguments.get("number")
                return self.game.plan_play(number) if type(number) is int else self.game.line("bad_tool")
            case "hold_line":
                return self.game.plan_play(hold=True)
            case "link_clues":
                return self.game.connect(transcript)
            case "accuse":
                who = arguments.get("behind_the_glass")
                trust = arguments.get("trust_devraj")
                if isinstance(who, str) and type(trust) is bool:
                    return self.game.accuse(who, trust, transcript)
            case "confirm_accusation":
                return self.game.confirm(transcript)
        return self.game.line("bad_tool")

    async def prompt(self, turn: Turn) -> None:
        if not self.stream:
            await self.text(CASE["lines"]["service_error"], last=True)
            return

        history = [message for past in self.call.history[-16:] for message in past.messages()]
        history.append({"role": "user", "content": turn.user})
        try:
            async with aclosing(self.stream(self.game, history)) as events:
                async for event in events:
                    if isinstance(event, str):
                        await self.text(event, last=False)
                        continue
                    outcome = self.dispatch(event["name"], event["arguments"], turn.user)
                    turn.tool = {
                        "id": event["id"], "type": "function",
                        "function": {"name": event["name"], "arguments": event["raw_arguments"]},
                    }
                    delay = self.ending_delay(outcome.ending_audio, outcome.line) if outcome.ending_audio else 0
                    if outcome.sms:
                        _, text = outcome.sms
                        entry = Message(text)
                        self.call.sms.append(entry)
                        self.outbox.enqueue(self.call.caller, entry, delay=delay)
                    self.board.publish()
                    LOG.info("Handled tool (%s)", event["name"])
                    if turn.sent:
                        await self.text("", last=True)
                    await self.emit(outcome, delay=delay)
                    return
        except (WebSocketDisconnect, OSError):
            raise
        except Exception as error:
            LOG.warning("Dialogue stream failed (%s)", type(error).__name__)
            await self.text(" " + CASE["lines"]["service_error"] if turn.sent
                            else CASE["lines"]["service_error"], last=True)
            return
        await self.text("" if turn.sent else CASE["lines"]["bad_tool"], last=True)

    async def stop_task(self) -> None:
        if self.task is None:
            return
        if not self.task.done():
            self.task.cancel()
        try:
            await self.task
        except (asyncio.CancelledError, WebSocketDisconnect, OSError):
            pass
        finally:
            self.task = None

    async def rotate_turn(self) -> None:
        await self.stop_task()
        if self.turn and self.turn.messages():
            self.call.history.append(self.turn)
            del self.call.history[:-16]
        self.turn = None

    async def run(self) -> None:
        try:
            while True:
                message = await self.socket.receive_json()
                if not isinstance(message, dict):
                    continue
                match message.get("type"):
                    case "interrupt" if not self.game.ending:
                        await self.stop_task()
                        utterance = message.get("utteranceUntilInterrupt")
                        if self.turn and isinstance(utterance, str):
                            self.turn.acknowledge(utterance, prefix=True)
                    case "info":
                        value = message.get("value")
                        if self.turn and message.get("name") == "tokensPlayed" and isinstance(value, str):
                            self.turn.acknowledge(value, prefix=False)
                    case "prompt" if message.get("last") is True and not self.game.ending:
                        utterance = message.get("voicePrompt")
                        if isinstance(utterance, str) and (utterance := utterance.strip()):
                            await self.rotate_turn()
                            self.turn = Turn(user=utterance)
                            self.task = asyncio.create_task(self.prompt(self.turn))
                    case "dtmf" if not self.game.ending:
                        digit = message.get("digit")
                        if isinstance(digit, str) and digit in ("1", "2", "3", "4", "5"):
                            await self.rotate_turn()
                            self.turn = Turn()
                            self.task = asyncio.create_task(self.emit(self.game.plan_play(int(digit))))
                    case "error":
                        description = message.get("description")
                        code = re.search(r"\bcode:\s*(\d{5})\b", description) if isinstance(description, str) else None
                        LOG.warning("Conversation Relay error code %s", code[1] if code else "unreported")
        except (WebSocketDisconnect, ValueError, OSError):
            pass
        finally:
            await self.rotate_turn()
            if self.finale:
                self.finale.cancel()
                await asyncio.gather(self.finale, return_exceptions=True)


def create_app(settings: Settings | None = None, *, stream: Stream | None = None,
               audio: Path = ROOT / "audio", sms: SmsTransport | None = None,
               ending_delay: Callable[[str, str], float] | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    calls: dict[str, Call] = {}
    board = Board(calls, settings.demo_mode)
    if sms is None and all((settings.twilio_account_sid, settings.twilio_auth_token,
                            settings.twilio_phone_number)):
        sms = TwilioSMS(settings.twilio_account_sid, settings.twilio_auth_token,
                        settings.twilio_phone_number)
    outbox = Outbox(settings.origin, sms, board.publish)
    if ending_delay is None:
        def ending_delay(name: str, line: str) -> float:
            return finale_seconds(audio, name, line)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        demo_handler = None
        previous_level = LOG.level
        if settings.demo_mode:
            demo_handler = logging.StreamHandler()
            demo_handler.setFormatter(logging.Formatter("DEMO    %(message)s"))
            LOG.addHandler(demo_handler)
            LOG.setLevel(logging.INFO)
            LOG.info("Demo event logging enabled")
        try:
            if stream is not None or not settings.openai_api_key:
                app.state.dialogue = stream
                yield
                return
            from openai import AsyncOpenAI

            from llm import OpenAIDialogue

            async with AsyncOpenAI(api_key=settings.openai_api_key, timeout=12, max_retries=0) as client:
                app.state.dialogue = OpenAIDialogue(client, settings.openai_model)
                yield
        finally:
            await outbox.drain()
            if demo_handler is not None:
                LOG.removeHandler(demo_handler)
                LOG.setLevel(previous_level)

    app = FastAPI(title=CASE["title"], lifespan=lifespan)
    app.state.calls = calls

    @app.get("/")
    @app.get("/dashboard")
    async def dashboard():
        return FileResponse(ROOT / "dashboard.html", headers={"Cache-Control": "no-store"})

    @app.websocket("/board")
    async def evidence_board(websocket: WebSocket):
        origin = websocket.headers.get("origin")
        if origin and origin not in {settings.origin, f"http://{websocket.url.netloc}"}:
            await websocket.close(code=1008)
            return
        await websocket.accept()
        await board.listen(websocket)

    @app.post("/sms-status/{receipt}")
    async def sms_status(receipt: str, request: Request):
        form = await request.form()
        if not valid_signature(request, settings, form):
            raise HTTPException(status_code=403)
        outbox.callback(receipt, str(form.get("MessageSid", "")), str(form.get("MessageStatus", "")),
                        str(form.get("ErrorCode", "")))
        return Response(status_code=204)

    @app.post("/twiml")
    async def twiml(request: Request):
        form = await request.form()
        if not valid_signature(request, settings, form):
            raise HTTPException(status_code=403)
        root = ElementTree.Element("Response")
        connect = ElementTree.SubElement(root, "Connect")
        ElementTree.SubElement(connect, "ConversationRelay", {
            "url": f"{settings.ws_origin}/ws",
            "welcomeGreeting": CASE["welcome"],
            "welcomeGreetingInterruptible": "any",
            "language": "en-IN",
            "ttsProvider": "Google",
            "voice": "en-IN-Neural2-A",
            "dtmfDetection": "true",
            "interruptible": "any",
            "reportInputDuringAgentSpeech": "any",
            "events": "tokens-played",
            "hints": "Kanchankothi,Meera,Ananya,Devraj,Rohan,Darjeeling,Tiger Hill",
        })
        return Response(ElementTree.tostring(root, encoding="utf-8", xml_declaration=True),
                        media_type="application/xml")

    @app.websocket("/ws")
    async def voice(websocket: WebSocket):
        if not valid_signature(websocket, settings):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        try:
            setup = await asyncio.wait_for(websocket.receive_json(), timeout=10)
        except WebSocketDisconnect:
            return
        except (asyncio.TimeoutError, ValueError):
            await websocket.close(code=1008)
            return
        sid = setup.get("callSid") if isinstance(setup, dict) else None
        if (not isinstance(sid, str) or not CALL_SID.fullmatch(sid)
                or setup.get("type") != "setup"
                or (settings.twilio_account_sid and setup.get("accountSid") != settings.twilio_account_sid)):
            await websocket.close(code=1008)
            return
        call = calls.get(sid)
        if call and call.connected:
            await websocket.close(code=1008)
            return
        if call is None:
            call = calls[sid] = Call(sid, "")
        caller = setup.get("from")
        call.caller = caller if isinstance(caller, str) else ""
        call.connected = True
        board.publish()
        LOG.info("Call connected (%s)", sid)
        try:
            await Relay(websocket, call, settings, app.state.dialogue, audio,
                        board, outbox, ending_delay).run()
        finally:
            call.connected = False
            call.caller = ""
            board.publish()
            LOG.info("Call disconnected (%s)", sid)

    app.mount("/audio", StaticFiles(directory=audio, check_dir=False), name="audio")
    return app


app = create_app()
