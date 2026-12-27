"""Deterministic case rules. The voice provider never owns game state."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CASE = json.loads((ROOT / "case.json").read_text(encoding="utf-8"))

TAPE_LIMIT = 5
REPLAY_LIMIT = 1
ENDING_A_LINKS = {"ananya_in_walls", "devraj_knew_always", "meera_cut_brakes"}

SNIP = r"\b(snip|clip|cutters?|scissors?|brakes?)\b"
HUM = r"\b(hum|hummed|humming|tune|three.note|melody)\b"
KNOCK = r"\b(knock\w*|hollow|tap\w*)\b"
WHISPER = r"\b(whisper\w*|imposter|impostor|voice (?:at|by|behind|from) (?:the )?(?:mirror|glass|wall|east wing))\b"
LIGHTER = r"\b(lighter|flint|click\w*|strike)\b"
CLOCK = r"\b(clock|tick\w*|gap|missing beat|splice\w*|five minutes)\b"
ASSERTION = (
    r"\b(link\w*|connect\w*|match\w*|same|means?|proves?|because|shows?|recognize\w*|"
    r"comes? from|belongs? to|ties?|points? to|must be from|is from|was from|spliced)\b"
)
BRAKES_ASSERTION = r"\b(?:meera|you)\s+(?:must have\s+|had\s+)?cut\s+(?:the\s+)?brakes?\b"
NEGATION = r"\b(don't|do not|didn't|did not|wasn't|was not|isn't|is not|no link|unrelated|separate sounds|not connected)\b"
KNEW = r"\b(devraj|he)\b.*\b(knew|recognized|already knew|said my name|said meera|called (?:her|you|me) meera)\b"
UNCERTAIN_QUESTION = r"^(?:did|does|do|can|could|would|is|are|was|were|who|what|where|how|why)\b"
TRUST = r"\b(?:i (?:do )?trust|i (?:do )?believe|i(?:'m| am) with|i(?:'ll| will) (?:trust|believe)|we can trust|trust)\s+(?:devraj|him)\b"
# A bare "not him" may reject a suspect, so "him" only counts here after a trust verb.
DISTRUST = (
    r"\b(?:(?:don't|do not|can't|cannot|never|won't|will not|wouldn't|would not|not)\s+(?:ever\s+)?"
    r"(?:(?:trust|believe)\s+(?:devraj|him)|devraj)|distrust\s+(?:devraj|him))\b"
)
YES = r"(?:yes(?: (?:that'?s|it'?s|that is|it is) my final answer)?|yep|yeah|confirm|i confirm|i do|correct|absolutely|that(?:'s| is) my final answer|final answer|go ahead)"
NO = (
    r"\b(?:no(?![ -](?:doubt|question|one|going back)\b)|nope|not (?:yet|sure|certain)|wait|hold on|cancel|"
    r"i (?:take it back|changed my mind))\b"
)


def normalize(text: str) -> str:
    return " ".join(re.sub(r"[^\w' -]", " ", text.casefold().replace("’", "'")).split())


def has(pattern: str, text: str) -> bool:
    return re.search(pattern, text) is not None


@dataclass(frozen=True)
class Playback:
    tape_id: str
    kind: str
    audio: str
    fallback: str | None = None


@dataclass(frozen=True)
class Outcome:
    line: str
    playback: Playback | None = None
    mood_audio: str | None = None
    ending_audio: str | None = None
    sms: tuple[str, str] | None = None


@dataclass(frozen=True)
class Accusation:
    behind_the_glass: str
    trust_devraj: bool


def stated_links(utterance: str) -> tuple[str, ...]:
    links = set()
    for part in re.split(r"[.!?;]+", utterance):
        text = normalize(part)
        if not text or has(NEGATION, text) or has(UNCERTAIN_QUESTION, text):
            continue
        if has(KNEW, text):
            links.add("devraj_knew_always")
        asserted = has(ASSERTION, text)
        if has(SNIP, text) and has(HUM, text) and (asserted or has(BRAKES_ASSERTION, text)):
            links.add("meera_cut_brakes")
        if asserted and has(KNOCK, text) and has(WHISPER, text):
            links.add("ananya_in_walls")
        if asserted and has(LIGHTER, text) and has(CLOCK, text) and has(
            r"\b(same|both|study|two|identical|matching|match\w*|splice\w*|edited|cut)\b", text
        ):
            links.add("tape_splice")
    return tuple(key for key in CASE["connections"] if key in links)


class Game:
    def __init__(self) -> None:
        self.heard: set[str] = set()
        self.facts: set[str] = set()
        self.connections: set[str] = set()
        self.sms_claimed: set[str] = set()
        self.replays_left = REPLAY_LIMIT
        self.hold_left = True
        self.last_tape: str | None = None
        self.pending: Accusation | None = None
        self.ending: str | None = None

    @property
    def plays_left(self) -> int:
        return TAPE_LIMIT - len(self.heard)

    def mood_at(self, plays: int) -> dict:
        return next(mood for mood in reversed(CASE["moods"]) if plays >= mood["min_tapes"])

    @property
    def mood(self) -> dict:
        return self.mood_at(len(self.heard))

    def line(self, key: str) -> Outcome:
        return Outcome(CASE["lines"][key])

    def plan_play(self, number: int | None = None, *, hold: bool = False) -> Outcome:
        if self.ending:
            return self.line("ended")
        if hold:
            if self.last_tape is None:
                return self.line("no_last")
            if not self.hold_left:
                return self.line("no_hold")
            tape = CASE["tapes"][self.last_tape]
            return Outcome(CASE["lines"]["hold"], Playback(
                self.last_tape, "hold", tape["hold"], tape["audio"]
            ))

        tape_id = f"tape_{number}"
        tape = CASE["tapes"].get(tape_id)
        if tape is None:
            return self.line("invalid_tape")
        if tape_id in self.heard:
            if not self.replays_left:
                return self.line("no_replay")
            return Outcome(tape["line"], Playback(tape_id, "replay", tape["audio"]))
        if not self.plays_left:
            return self.line("no_plays")
        next_mood = self.mood_at(len(self.heard) + 1)
        if next_mood != self.mood:
            return Outcome(next_mood["line"], Playback(tape_id, "first", tape["audio"]),
                           mood_audio=next_mood["audio"])
        return Outcome(tape["line"], Playback(tape_id, "first", tape["audio"]))

    def commit_play(self, playback: Playback) -> None:
        """Apply the reservation after its play message has been sent."""
        number = int(playback.tape_id.rsplit("_", 1)[1])
        if self.plan_play(number, hold=playback.kind == "hold").playback != playback:
            raise ValueError("Playback no longer matches the game state")
        self.last_tape = playback.tape_id
        if playback.kind == "hold":
            self.hold_left = False
        elif playback.kind == "replay":
            self.replays_left -= 1
        else:
            self.heard.add(playback.tape_id)
            self.facts.update(CASE["tapes"][playback.tape_id]["facts"])

    def claim_sms(self, trigger: str, text: str) -> tuple[str, str] | None:
        if trigger in self.sms_claimed:
            return None
        self.sms_claimed.add(trigger)
        return trigger, text

    def connect(self, utterance: str) -> Outcome:
        if self.ending:
            return self.line("ended")
        candidates = stated_links(utterance)
        if not candidates:
            return self.line("link_needed")
        available = [
            key for key in candidates if self.facts.issuperset(CASE["connections"][key]["requires"])
        ]
        if not available:
            return self.line("link_locked")
        key = next((key for key in available if key not in self.connections), None)
        if key is None:
            return self.line("link_duplicate")
        self.connections.add(key)
        connection = CASE["connections"][key]
        sms = self.claim_sms(key, connection["sms"]) if "sms" in connection else None
        return Outcome(connection["line"], sms=sms)

    def accuse(self, behind_the_glass: str, trust_devraj: bool, utterance: str) -> Outcome:
        if self.ending:
            return self.line("ended")
        text = normalize(utterance)
        who = normalize(behind_the_glass)
        expressed_trust = has(TRUST, text)
        expressed_distrust = has(DISTRUST, text)
        revising_trust = (self.pending and self.pending.behind_the_glass == who
                          and (expressed_trust or expressed_distrust))
        if (not who or (not revising_trust and not has(rf"\b{re.escape(who)}\b", text))
                or has(UNCERTAIN_QUESTION, text)
                or has(rf"\b(?:not|isn't|wasn't|rather than|instead of) {re.escape(who)}\b", text)):
            return self.line("accuse_needed")
        trusts = trust_devraj and expressed_trust and not expressed_distrust
        self.pending = Accusation(who, trusts)
        return self.line("confirm")

    def confirm(self, utterance: str) -> Outcome:
        if self.ending:
            return self.line("ended")
        if self.pending is None:
            return self.line("confirm_missing")
        text = normalize(utterance)
        if has(NO, text):
            self.pending = None
            return self.line("confirm_no")
        # A negated yes ("I do not", "Yes, but I don't trust him") is asked again, never locked in.
        if not re.match(rf"^{YES}\b", text) or has(NEGATION, text):
            return self.line("confirm_unclear")
        accusation = self.pending
        self.pending = None
        named_ananya = accusation.behind_the_glass == "ananya"
        if named_ananya and accusation.trust_devraj and self.connections.issuperset(ENDING_A_LINKS):
            self.ending = "A"
        elif named_ananya and "ananya_in_walls" in self.connections:
            self.ending = "B"
        else:
            self.ending = "C"
        ending = CASE["endings"][self.ending]
        sms = self.claim_sms("ending_A", ending["sms"]) if self.ending == "A" else None
        return Outcome(ending["line"], ending_audio=ending["audio"], sms=sms)
