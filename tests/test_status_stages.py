import re
from pathlib import Path

from flashcards import dashboard


def test_every_stage_the_pipeline_reports_is_on_the_status_page():
    src = Path(dashboard.__file__).parent
    reported = {n for p in src.glob("*.py") for n in re.findall(r'stage_done\("([^"]+)"', p.read_text(encoding="utf-8"))}
    shown = {n for _, names in dashboard.STAGES for n in names}
    assert reported <= shown, reported - shown
