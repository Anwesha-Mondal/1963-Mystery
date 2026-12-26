from mutagen.mp3 import MP3

from engine import CASE, ROOT


def test_all_case_audio_is_mono_and_clearly_labeled():
    clips = [tape[key] for tape in CASE["tapes"].values() for key in ("audio", "hold")]
    clips.extend(mood["audio"] for mood in CASE["moods"] if "audio" in mood)
    clips.extend(ending["audio"] for ending in CASE["endings"].values())
    assert len(set(clips)) == 16
    for name in clips:
        audio = MP3(ROOT / "audio" / name)
        assert audio.info.channels == 1
        assert audio.info.length >= 2
        assert audio.tags["TIT2"].text[0].startswith("PLACEHOLDER - ")
