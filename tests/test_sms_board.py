import asyncio
from dataclasses import replace
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from app import CASE, Call, create_app
from test_server import prompt, settings, setup, signed, tool


def test_signed_delivery_updates_without_dedup_or_privacy_regressions(settings, tmp_path):
    sent = []
    can_send = asyncio.Event()

    async def sms(to, body, callback):
        sent.append((to, body, callback))
        await asyncio.wait_for(can_send.wait(), timeout=3)
        return "SM" + "1" * 32, "queued"

    async def stream(game, messages):
        yield tool("link_clues")

    local = replace(settings, demo_mode=True)
    app = create_app(local, stream=stream, audio=tmp_path, sms=sms)
    with TestClient(app) as client:
        assert client.get("/dashboard").status_code == 200
        with client.websocket_connect("/board") as board:
            assert board.receive_json() == {"demo_mode": True, "calls": []}
            with client.websocket_connect("/ws", headers=signed(local, "/ws", websocket=True)) as voice:
                setup(voice)
                for digit in ("2", "4"):
                    voice.send_json({"type": "dtmf", "digit": digit})
                    assert voice.receive_json()["type"] == "play"
                    assert voice.receive_json()["type"] == "play"
                    assert voice.receive_json()["last"]

                prompt(voice, "The hollow knock matches the whisper.")
                assert "wall opens" in voice.receive_json()["token"]
                prompt(voice, "Link the knock to the whisper.")
                assert voice.receive_json()["token"] == CASE["lines"]["link_duplicate"]
                assert len(sent) == 1

                update = board.receive_json()
                while not update["calls"][0]["sms"]:
                    update = board.receive_json()
                call = update["calls"][0]
                assert call["plays_left"] == 3
                assert call["edges"] == [["tape_2", "tape_4"]]
                assert all(tape["name"] is None for tape in call["tapes"] if not tape["heard"])
                assert "12025550123" not in str(update)
                assert call["sms"] == [{"text": sent[0][1], "status": "pending"}]

                path = urlsplit(sent[0][2]).path
                form = {"MessageSid": "SM" + "1" * 32, "MessageStatus": "delivered", "To": sent[0][0]}
                assert client.post(path, data=form).status_code == 403
                assert client.post(path, data=form, headers=signed(local, path, form)).status_code == 204
                assert next(iter(app.state.calls.values())).sms[0].status == "delivered"
                client.portal.call(can_send.set)
                while update["calls"][0]["sms"][0]["status"] == "pending":
                    update = board.receive_json()
                assert update["calls"][0]["sms"][0]["status"] == "delivered"


def test_sms_failure_stays_in_feed_and_call_continues(settings, tmp_path):
    async def sms(to, body, callback):
        raise RuntimeError("delivery failed")

    async def stream(game, messages):
        yield tool("link_clues")

    app = create_app(settings, stream=stream, audio=tmp_path, sms=sms)
    with TestClient(app) as client:
        with client.websocket_connect("/board") as board:
            board.receive_json()
            with client.websocket_connect("/ws", headers=signed(settings, "/ws", websocket=True)) as voice:
                setup(voice)
                for digit in ("2", "4"):
                    voice.send_json({"type": "dtmf", "digit": digit})
                    for _ in range(3):
                        voice.receive_json()
                prompt(voice, "The knock matches the whisper.")
                assert voice.receive_json()["last"]
                for _ in range(8):
                    call = board.receive_json()["calls"][0]
                    if call["sms"] and call["sms"][0]["status"] == "failed":
                        break
                assert call["sms"][0]["status"] == "failed"
                voice.send_json({"type": "dtmf", "digit": "5"})
                assert voice.receive_json()["source"].endswith("tape-5.mp3")


def test_brakes_link_highlights_tape_one_without_an_edge():
    call = Call("CA" + "1" * 32, "")
    call.game.commit_play(call.game.plan_play(1).playback)
    call.game.connect("The snip matches Meera's hum.")
    state = call.board_state()
    assert state["highlights"] == ["tape_1"]
    assert state["edges"] == []
    assert not next(tape for tape in state["tapes"] if tape["id"] == "tape_5")["heard"]
