import pytest

from engine import CASE, Game


def play(game, number):
    planned = game.plan_play(number)
    assert planned.playback
    game.commit_play(planned.playback)
    return planned


def solve(game):
    for tape in (2, 4, 5, 1):
        play(game, tape)
    assert game.connect("Link the knock to the whisper.").sms
    game.connect("Devraj knew all along.")
    game.connect("The snip matches Meera's hum.")


def test_play_budget_and_unlock_at_send():
    game = Game()
    planned = game.plan_play(2)
    assert game.plays_left == 5
    assert not game.facts
    game.commit_play(planned.playback)
    assert "hollow_wall_knock" in game.facts
    assert play(game, 2).playback.kind == "replay"
    assert game.plan_play(2) == game.line("no_replay")
    for tape in (1, 3, 4, 5):
        play(game, tape)
    assert game.plays_left == game.replays_left == 0
    assert len(game.facts) == len(CASE["facts"])
    assert game.plan_play(6) == game.line("invalid_tape")


def test_hold_is_once_and_free_with_a_normal_fallback():
    game = Game()
    assert game.plan_play(hold=True) == game.line("no_last")
    play(game, 3)
    held = game.plan_play(hold=True)
    assert held.playback.audio == "tape-3-hold.mp3"
    assert held.playback.fallback == "tape-3.mp3"
    game.commit_play(held.playback)
    assert game.plan_play(hold=True) == game.line("no_hold")
    assert (game.plays_left, game.replays_left) == (4, 1)


def test_locked_and_unstated_links():
    game = Game()
    play(game, 2)
    assert game.connect("The knock matches the whisper.") == game.line("link_locked")
    play(game, 4)
    for transcript in ("Please tell me the answer.", "The knock, the whisper.",
                       "I listened to the knock and whisper.",
                       "Does the knock match the whisper?", "The knock is unrelated to the whisper.",
                       "The knock in the wall was loud."):
        assert game.connect(transcript) == game.line("link_needed")
    assert not game.connections
    assert game.connect("The knock matches the whisper.").sms[0] == "ananya_in_walls"


def test_splice_requires_lighter_on_both_tapes():
    game = Game()
    play(game, 4)
    claim = "The same lighter and missing tick show the tape was spliced."
    assert game.connect(claim) == game.line("link_locked")
    play(game, 3)
    assert "Five-minute splice" in game.connect(claim).sms[1]
    assert game.connect(claim).sms is None


@pytest.mark.parametrize("solution,who,trust,expected,audio", [
    ("all", "Ananya", True, "A", "tape-6.mp3"),
    ("all", "Ananya", False, "B", "ending-b.mp3"),
    ("wall", "Ananya", True, "B", "ending-b.mp3"),
    ("all", "Rohan", True, "C", "ending-c.mp3"),
    ("none", "Ananya", True, "C", "ending-c.mp3"),
])
def test_endings_and_tape_six_gating(solution, who, trust, expected, audio):
    game = Game()
    if solution == "all":
        solve(game)
        assert "tape_splice" not in game.connections
    elif solution == "wall":
        play(game, 2)
        play(game, 4)
        game.connect("The knock matches the whisper.")
    assert game.plan_play(6).playback is None
    answer = f"{who} is behind the glass. I {'trust' if trust else 'do not trust'} Devraj."
    assert game.accuse(who, trust, answer) == game.line("confirm")
    assert game.ending is None
    assert game.confirm("Fine weather.").ending_audio is None
    outcome = game.confirm("Yes, that's my final answer.")
    assert (game.ending, outcome.ending_audio) == (expected, audio)
    assert (outcome.sms is not None) == (expected == "A")
    assert game.confirm("Yes").sms is None
    assert game.plan_play(1).playback is None


def test_accusation_uses_caller_words_and_can_be_rejected():
    game = Game()
    solve(game)
    assert game.accuse("Ananya", True, "Please tell me the answer.") == game.line("accuse_needed")
    assert game.accuse("Ananya", True, "It's not Ananya.") == game.line("accuse_needed")
    game.accuse("Ananya", True, "It's Ananya. I don't trust Devraj.")
    assert not game.pending.trust_devraj
    assert game.confirm("No").ending_audio is None
    assert game.confirm("Yes") == game.line("confirm_missing")
    assert game.ending is None
    game.accuse("Ananya", False, "It's Ananya behind the glass.")
    game.accuse("Ananya", True, "I trust Devraj.")
    assert game.confirm("Yes").ending_audio == "tape-6.mp3"


def test_sms_claimed_only_once_and_moods_advance():
    game = Game()
    assert game.mood["id"] == "guarded"
    assert play(game, 2).mood_audio == "rohan-knock.mp3"
    assert play(game, 4).mood_audio == "mirror-breathing.mp3"
    assert not play(game, 5).mood_audio
    assert play(game, 1).mood_audio == "devraj-cut-in.mp3"
    link = "I link the hollow knock to the whisper."
    assert game.connect(link).sms[0] == "ananya_in_walls"
    assert game.connect(link).sms is None
    assert game.claim_sms("ananya_in_walls", "Different text") is None
