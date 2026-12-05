"""
Course profiles: everything that's specific to one course's content and
teaching style lives here, not in the pipeline code. Adding a new course
means adding a new profile, not modifying transcript/extractor/anki/pipeline.

Three input modes exist because the courses' source material differs:
- "captions": pull YouTube's auto-generated captions as text (fast, free,
  works when the channel's captions are usable -- see example_captions.py).
- "audio": no usable captions exist, so we send the raw audio directly to
  Gemini (which accepts audio input) and let it transcribe+extract in one
  call -- see example_audio.py. Confirmed to work well even with Arabic/target-language
  code-switching in live testing.
- "audio_transcript": the captions exist but garble the language being taught
  (YouTube hears Arabic speech and writes the target language badly), so the lesson
  audio is first transcribed by Gemini into a verified, timestamped text
  (audio_transcript.py) and extraction then runs on that text exactly as it
  does for captions -- keeping every text-based check (grounding, completeness,
  repair) available. See example_course.py.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass
class CourseProfile:
    id: str
    deck_name: str
    input_mode: Literal["captions", "audio", "audio_transcript"]
    system_prompt: str
    note_type: str = "Basic"
    tts_voice: str = ""  # exact edge-tts voice name, e.g. "en-US-BrianNeural"; empty = no TTS
    caption_langs: tuple[str, ...] = ("ar-orig", "ar")  # only used if input_mode == "captions"
    gemini_models: tuple[str, ...] = ()  # empty = use extractor.py's default chain
    extract_story: bool = False  # if True, ask Gemini for the lesson's full story text
                                   # and push it as a standalone context card, created
                                   # before the vocab cards so it appears first for review.
                                   # Opt-in per course -- only makes sense for a course
                                   # whose prompt actually has a "story" section concept.
    proofread_terms: bool = False  # also let it fix wrongly split English terms (see example_course.py)
    ground_meanings: bool = False  # text-input courses (captions / audio_transcript): require each vocab `meaning` to be
                                   # a verified excerpt of the instructor's own words (grounding.py).
    track_lessons: bool = False  # if True, every card gets vid_<id> / lesson_NN / cycle_K tags
                                   # (lesson order = YouTube upload time, see archive.py) so a
                                   # study method built around fixed-size lesson cycles works.
    extract_rules: bool = False  # if True, ask Gemini to also extract grammar-rule content
                                   # (the material a course's "deep dive" section normally
                                   # discards) and merge it into one cumulative per-rule
                                   # review card, updated across lessons over time rather
                                   # than duplicated. See rule_merge.py.
    sectioned: bool = False  # if True: the lesson is extracted by single_extract.py (one whole-lesson call, then the completion pass)
                                   # instead of the extractor.py path and its completeness/coverage/proofread/verify stages

    announced_sections: tuple[tuple[str, str], ...] = ()  # (output, the section's name as the instructor says it aloud):
                                   # a transcript that announces a section must have produced that output, see
                                   # extractor.structure_problem(); empty = no such check
    candidate_rules: str = ""  # the criteria the model applies to EVERY candidate word the code finds (coverage.py);
                              # empty = the course does not use candidate coverage

    @property
    def text_input(self) -> bool:
        """True when extraction runs on a transcript TEXT (captions or a transcript made from the
        audio) rather than on the raw audio file."""
        return self.input_mode in ("captions", "audio_transcript")


from .example_audio import PROFILE as EXAMPLE_AUDIO
from .example_captions import PROFILE as EXAMPLE_CAPTIONS
from .example_course import PROFILE as EXAMPLE_COURSE

COURSES: dict[str, CourseProfile] = {
    EXAMPLE_COURSE.id: EXAMPLE_COURSE,
    EXAMPLE_AUDIO.id: EXAMPLE_AUDIO,
    EXAMPLE_CAPTIONS.id: EXAMPLE_CAPTIONS,
}


# The course used when none is named (bookmarklet URL without ?course=, CLI without a course id, the scheduled scripts).
DEFAULT_COURSE_ID = EXAMPLE_COURSE.id


def get_course(course_id: str) -> CourseProfile:
    try:
        return COURSES[course_id]
    except KeyError:
        raise ValueError(
            f"Unknown course '{course_id}'. Available: {list(COURSES)}"
        )
