"""wipe.py: a wipe backs up first, deletes only this course's notes and audio, and never passes a half-done wipe off as done."""
import pathlib
import re
from unittest.mock import patch

from flashcards import wipe
from flashcards.courses import get_course

COURSE = get_course("example_course")
NOTES = {1: f"{COURSE.deck_name}::Vocabulary", 2: f"{COURSE.deck_name}::Stories",
         3: "English::Other-Deck", 4: "English::Beginner"}
MEDIA = ["example_course_laugh.mp3", "example_audio_x.mp3", "example_audio_x.mp3", "example_course_pic.png"]


class _Anki:
    def __init__(self, export_ok=True, delete_works=True):
        self.notes, self.media = dict(NOTES), list(MEDIA)
        self.export_ok, self.delete_works = export_ok, delete_works

    def invoke(self, action, **p):
        if action == "findNotes":
            deck = re.match(r'"deck:([^"]+)"', p["query"]).group(1)
            return [i for i, d in self.notes.items() if d == deck or d.startswith(deck + "::")]
        if action == "exportPackage":
            if self.export_ok:
                pathlib.Path(p["path"]).write_bytes(b"apkg")
            return self.export_ok
        if action == "deleteNotes":
            for i in p["notes"] if self.delete_works else []:
                self.notes.pop(i, None)
            return None
        if action == "getMediaFilesNames":
            return [m for m in self.media if m.startswith(p["pattern"].rstrip("*"))]
        if action == "deleteMediaFile":
            self.media.remove(p["filename"])
            return None
        raise AssertionError(action)


def _wipe(fake, tmp_path):
    with patch.object(wipe, "_invoke", fake.invoke), patch.object(wipe, "backup_collection", lambda **k: None), \
            patch.object(wipe, "BACKUPS_ROOT", tmp_path), patch.dict(wipe.COURSES, {"example_course_x": COURSE}):   # a course whose id starts with this one's
        return wipe.wipe_course(COURSE, log=lambda *_: None)


def test_only_this_courses_notes_and_audio_go_and_the_backup_exists_first(tmp_path):
    fake = _Anki()
    done = _wipe(fake, tmp_path)
    assert done["notes"] == 2 and done["audio"] == 1
    assert sorted(fake.notes) == [3, 4]                                         # the test course and the other course stay
    assert fake.media == ["example_audio_x.mp3", "example_audio_x.mp3", "example_course_pic.png"]
    assert (pathlib.Path(done["backup"]) / "English__Course.apkg").stat().st_size > 0


def test_a_failed_backup_deletes_nothing(tmp_path):
    fake = _Anki(export_ok=False)
    try:
        _wipe(fake, tmp_path)
    except RuntimeError as e:
        assert "nothing was deleted" in str(e)
    else:
        raise AssertionError("a failed backup must stop the wipe")
    assert sorted(fake.notes) == [1, 2, 3, 4] and len(fake.media) == 4


def test_a_wipe_that_leaves_cards_behind_is_reported_not_swallowed(tmp_path):
    try:
        _wipe(_Anki(delete_works=False), tmp_path)
    except RuntimeError as e:
        assert "Wipe incomplete" in str(e)
    else:
        raise AssertionError("an incomplete wipe must raise")
