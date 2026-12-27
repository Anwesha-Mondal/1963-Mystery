import asyncio
import secrets
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from app import Settings, create_app
from engine import CASE


@pytest.fixture
def settings():
    return Settings(origin="https://relay.example.test", twilio_auth_token=secrets.token_hex(16))


def signed(settings, path, form=None, *, websocket=False):
    origin = settings.ws_origin if websocket else settings.origin
    signature = RequestValidator(settings.twilio_auth_token).compute_signature(origin + path, form or {})
    return {"X-Twilio-Signature": signature}


def setup(ws, sid="CA" + "1" * 32):
    ws.send_json({"type": "setup", "callSid": sid, "from": "+12025550123"})


def prompt(ws, transcript, last=True):
    ws.send_json({"type": "prompt", "voicePrompt": transcript, "last": last})


def tool(name, arguments=None):
    import json

    arguments = arguments or {}
    return {"id": "call_example", "name": name, "arguments": arguments,
            "raw_arguments": json.dumps(arguments)}


def test_twiml_signature_and_relay_protocol(settings, tmp_path):
    form = {"CallSid": "CA" + "1" * 32, "ExtraTwilioField": "new"}
    with TestClient(create_app(settings, audio=tmp_path)) as client:
        assert client.post("/twiml", data=form).status_code == 403
        assert client.post("/twiml", data={**form, "ExtraTwilioField": "altered"},
                           headers=signed(settings, "/twiml", form)).status_code == 403
        response = client.post("/twiml?demo=a%2Bb", data=form,
                               headers=signed(settings, "/twiml?demo=a%2Bb", form))
        assert response.status_code == 200
        attributes = ElementTree.fromstring(response.content).find("Connect/ConversationRelay").attrib
        assert attributes["url"] == "wss://relay.example.test/ws"
        assert attributes["welcomeGreeting"] == CASE["welcome"]
        assert attributes["dtmfDetection"] == "true"
        assert attributes["interruptible"] == attributes["reportInputDuringAgentSpeech"] == "any"
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws"):
                pytest.fail("Unsigned websocket was accepted")


def test_dtmf_interrupt_and_hold_fallback(settings, tmp_path, caplog):
    async def stream(game, messages):
        assert "hollow_wall_knock" in game.facts
        yield tool("hold_line")

    app = create_app(settings, stream=stream, audio=tmp_path)
    with TestClient(app) as client, client.websocket_connect(
        "/ws", headers=signed(settings, "/ws", websocket=True)
    ) as ws:
        setup(ws)
        ws.send_json({"type": "dtmf", "digit": "2"})
        assert ws.receive_json() == {
            "type": "play", "source": "https://relay.example.test/audio/tape-2.mp3",
            "loop": 1, "interruptible": True, "preemptible": False,
        }
        # Twilio owns playback and reports the barge-in. The clue is already unlocked.
        assert ws.receive_json()["source"].endswith("rohan-knock.mp3")
        assert ws.receive_json()["last"]
        ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": ""})
        ws.send_json({"type": "error", "description": "Invalid message received, code: 64107"})
        prompt(ws, "Hold the line.")
        assert ws.receive_json()["source"].endswith("tape-2.mp3")
        assert ws.receive_json()["token"] == CASE["lines"]["hold"]
        game = next(iter(app.state.calls.values())).game
        assert (game.plays_left, game.replays_left, game.hold_left) == (4, 1, False)
        assert "Conversation Relay error code 64107" in caplog.text


def test_interrupt_and_new_prompt_cancel_generation_and_trim_history(settings, tmp_path):
    histories = []
    cancelled = []

    async def stream(game, messages):
        histories.append(messages)
        text = messages[-1]["content"]
        if text == "First":
            try:
                yield "Only this part"
                yield " and unheard words"
                await asyncio.Event().wait()
            finally:
                cancelled.append(text)
        elif text == "Second":
            try:
                yield "Also unheard"
                await asyncio.Event().wait()
            finally:
                cancelled.append(text)
        else:
            yield "Still here."

    with TestClient(create_app(settings, stream=stream, audio=tmp_path)) as client:
        with client.websocket_connect("/ws", headers=signed(settings, "/ws/", websocket=True)) as ws:
            setup(ws)
            prompt(ws, "partial", last=False)
            prompt(ws, "First")
            assert ws.receive_json()["token"] == "Only this part"
            assert ws.receive_json()["token"] == " and unheard words"
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "Only this part"})
            prompt(ws, "Second")
            assert ws.receive_json()["token"] == "Also unheard"
            prompt(ws, "Third")
            assert ws.receive_json()["token"] == "Still here."
            assert ws.receive_json()["last"]
    assert cancelled == ["First", "Second"]
    assert [{"role": "assistant", "content": "Only this part"}] == [
        item for item in histories[-1] if item["role"] == "assistant"
    ]


def test_history_preserves_tool_pair_when_spoken_line_is_interrupted(settings, tmp_path):
    histories = []

    async def stream(game, messages):
        histories.append(messages)
        if len(histories) == 1:
            yield tool("play_tape", {"number": 5})
        else:
            yield "I'm still here."

    with TestClient(create_app(settings, stream=stream, audio=tmp_path)) as client:
        with client.websocket_connect("/ws", headers=signed(settings, "/ws", websocket=True)) as ws:
            setup(ws)
            prompt(ws, "Play five.")
            assert ws.receive_json()["source"].endswith("tape-5.mp3")
            assert ws.receive_json()["type"] == "play"
            assert ws.receive_json()["last"]
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "Did you hear that?"})
            prompt(ws, "What was that?")
            assert ws.receive_json()["token"] == "I'm still here."
            assert ws.receive_json()["last"]
    first, call, result, heard, second = histories[-1]
    assert first["content"] == "Play five."
    assert call["tool_calls"][0]["id"] == result["tool_call_id"]
    assert heard == {"role": "assistant", "content": "Did you hear that?"}
    assert second["content"] == "What was that?"


def test_only_finale_audio_is_uninterruptible(settings, tmp_path):
    async def stream(game, messages):
        if game.pending:
            yield tool("confirm_accusation")
        else:
            yield tool("accuse", {"behind_the_glass": "Rohan", "trust_devraj": False})

    app = create_app(settings, stream=stream, audio=tmp_path, ending_delay=lambda name, line: 0)
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=signed(settings, "/ws", websocket=True)) as ws:
            setup(ws)
            ws.send_json({"type": "dtmf", "digit": "2"})
            assert [ws.receive_json()["interruptible"] for _ in range(3)] == [True, True, True]
            prompt(ws, "Rohan is behind the glass.")
            assert ws.receive_json()["token"] == CASE["lines"]["confirm"]
            prompt(ws, "Yes, I'm sure.")
            assert ws.receive_json()["token"] == CASE["endings"]["C"]["line"]
            assert ws.receive_json() == {
                "type": "play", "source": "https://relay.example.test/audio/ending-c.mp3",
                "loop": 1, "interruptible": False, "preemptible": False,
            }
            assert ws.receive_json() == {"type": "end"}
