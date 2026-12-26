import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from engine import CASE, Game
from llm import OpenAIDialogue, system_message


class FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def chunk(*, content=None, calls=None, finish=None):
    return SimpleNamespace(choices=[SimpleNamespace(
        delta=SimpleNamespace(content=content, tool_calls=calls), finish_reason=finish
    )])


def delta(index=0, call_id=None, name=None, args=""):
    return SimpleNamespace(index=index, id=call_id,
                           function=SimpleNamespace(name=name, arguments=args))


def run(chunks, game=None, history=None):
    async def collect():
        return [event async for event in dialogue(game, history)]

    game = game or Game()
    history = history or [{"role": "user", "content": "Play tape four."}]
    stream = FakeStream(chunks)
    create = AsyncMock(return_value=stream)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    dialogue = OpenAIDialogue(client, "gpt-4o-mini")
    events = asyncio.run(collect())
    create.assert_awaited_once()
    assert stream.closed
    return events, create.call_args.kwargs


def test_text_stream_keeps_spaces_and_one_request():
    events, request = run([chunk(content="Stay"), chunk(content=" with me.", finish="stop")])
    assert events == ["Stay", " with me."]
    assert request["stream"] is True
    assert request["parallel_tool_calls"] is False
    assert request["messages"][-1]["content"] == "Play tape four."


def test_native_tool_uses_only_completed_arguments():
    events, request = run([
        chunk(calls=[delta(call_id="call_streamed", name="play_tape", args='{"number":')]),
        chunk(calls=[delta(args="4}")], finish="tool_calls"),
    ])
    assert events == [{"id": "call_streamed", "name": "play_tape",
                       "arguments": {"number": 4}, "raw_arguments": '{"number":4}'}]
    assert "confirm_accusation" not in {item["function"]["name"] for item in request["tools"]}
    assert all(item["function"]["strict"] for item in request["tools"])


def test_incomplete_or_multiple_tool_calls_cannot_execute():
    first = delta(call_id="call_1", name="hold_line", args="{}")
    second = delta(index=1, call_id="call_2", name="link_clues", args="{}")
    with pytest.raises(ValueError, match="exactly one"):
        run([chunk(calls=[first], finish="length")])
    with pytest.raises(ValueError, match="exactly one"):
        run([chunk(calls=[first, second], finish="tool_calls")])


def test_prompt_only_exposes_heard_observations_and_made_links():
    game = Game()
    _, request = run([chunk(content="Hello.", finish="stop")], game)
    fresh = json.dumps(request)
    for value in CASE["facts"].values():
        assert value not in fresh
    for key, connection in CASE["connections"].items():
        assert key not in fresh and connection["revealed"] not in fresh

    game.commit_play(game.plan_play(2).playback)
    game.commit_play(game.plan_play(4).playback)
    before = system_message(game)["content"]
    assert CASE["facts"]["ananya_glass_whisper"] in before
    assert CASE["connections"]["ananya_in_walls"]["revealed"] not in before
    game.connect("The knock matches the whisper.")
    after = system_message(game)["content"]
    assert CASE["connections"]["ananya_in_walls"]["revealed"] in after
    assert CASE["facts"]["devraj_whispers_meera"] not in after
    assert CASE["endings"]["A"]["sms"] not in after


def test_confirmation_tool_exposed_after_accusation():
    game = Game()
    game.accuse("Rohan", False, "Rohan is behind the glass.")
    _, request = run([chunk(content="Are you sure?", finish="stop")], game)
    assert request["tools"][-1]["function"]["name"] == "confirm_accusation"
