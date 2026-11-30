"""Offline checks for the prompt-coherence changes (no model call, no Anki)."""
import pathlib, re, sys, types as _t
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from flashcards import completion, recall, single_extract as se, taught
from flashcards.extractor import VocabItem, ExtractionOutcome
from flashcards.termkey import covered_by, terms_match

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

# --- covered_by
check("joined card covers its second expression", covered_by("rush", "hurry / rush"))
check("joined card covers its first expression", covered_by("hurry", "hurry / rush"))
check("joined card covers an inflected part", covered_by("hurried", "hurry / rush"))
check("joined missed term is covered by a single card", covered_by("hurry / rush", "rush"))
check("an unrelated word is not covered", not covered_by("scan", "hurry / rush"))
check("a longer phrase is not covered by its first word", not covered_by("hurry up", "hurry"))
check("terms_match itself is unchanged (whole terms only)", not terms_match("rush", "hurry / rush"))
check("empty is never covered", not covered_by("", "x") and not covered_by("x", ""))

# --- prompts: the shared definition and exclusions reach every prompt that needs them
for nm, p in (("SYSTEM", se.SYSTEM), ("RECALL_SYSTEM", recall.RECALL_SYSTEM)):
    check(nm + " has STORY_ATTENTION", taught.STORY_ATTENTION in p)
    check(nm + " has the function-word exclusion", taught.NOT_ENTRY_FUNCTION in p)
    check(nm + " has the comparison exclusion", taught.COMPARISON_HEAD in p and taught.COMPARISON_TAIL in p)
check("SYSTEM tells the model how a joined term is written", 'joined with " / "' in se.SYSTEM)
check("SYSTEM handles [unclear]", "marks [unclear]" in se.SYSTEM)
check("SYSTEM still has 0 Arabic letters", not re.search("[\u0600-\u06FF]", se.SYSTEM))
check("SYSTEM keeps the example mark", "\u00bb" in se.SYSTEM)
desc = se.Lesson.model_json_schema()["properties"]["story_title"]["description"]
check("story_title description matches SYSTEM (2-6 words, passage title, never lesson/rule)", "two to six words" in desc and "part of the passage" in desc and "grammar rule" in desc)

check("addendum mentions the STORY section", "STORY section" in completion.COMPLETION_ADDENDUM)

# --- completion with a fake model: what is sent, and what is added
seen = {}
def fake_ask(client, models, system, text, log):
    seen["text"], seen["system"] = text, system
    return "m1", completion.Completion(words=seen["answer"])
def run(items, story, missed, answer):
    seen["answer"] = answer
    completion.make_client = lambda: None
    completion._ask = fake_ask
    recall.check_recall = lambda *a, **k: recall.RecallReport(missed=missed, lines={m[0]: "line " + m[0] for m in missed}, model="m1")
    out = ExtractionOutcome(items=list(items), model_used="m1", story_text=story)
    rep = completion.complete_outcome(None, out, "line one\nline two", log=lambda *_: None, models=["m1"])
    return out, rep
W = lambda t: completion.Word(term=t, meaning="\u0645\u0639\u0646\u0649", note="", examples=[])
V = lambda t: VocabItem(term=t, meaning="\u0645\u0639\u0646\u0649", category="vocabulary")

out, rep = run([V("bargain")], "Ali walked in.\n\nHe hurried out.", [("scan", "r")], [W("scan")])
check("the story is sent to the completion call", "STORY (already written" in seen["text"] and "He hurried out." in seen["text"])
check("the story comes before the transcript", seen["text"].index("STORY (") < seen["text"].index("TRANSCRIPT:"))
check("a genuinely missing word is added", rep.added == ["scan"] and [i.term for i in out.items].count("scan") == 1)

out, rep = run([V("bargain")], "", [("scan", "r")], [W("scan")])
check("no story -> no STORY block", "STORY (" not in seen["text"])

out, rep = run([V("hurry / rush")], "S", [("rush", "r")], [W("rush")])
check("a word covered by a joined card is not added twice", rep.added == [] and len(out.items) == 1)

# every environment variable the code reads is documented in .env.example, and so is every key set in .env
_root = pathlib.Path(__file__).resolve().parent.parent
_ENV_READ = re.compile(r'(?:environ(?:\.get|\.pop)?|getenv)\(\s*"([A-Z][A-Z0-9_]+)"|environ\[\s*"([A-Z][A-Z0-9_]+)"\]')
_read = {a or b for f in [*(_root / "src").rglob("*.py"), *(_root / "scripts").glob("*.py")]
         for a, b in _ENV_READ.findall(f.read_text(encoding="utf-8-sig"))} - {"APPDATA", "LOCALAPPDATA"}   # Windows's own, not ours
_documented = set(re.findall(r"^\s*#?\s*([A-Z][A-Z0-9_]+)=", (_root / ".env.example").read_text(encoding="utf-8-sig"), re.M))
_in_env = set(re.findall(r"^\s*([A-Z][A-Z0-9_]+)=", (_root / ".env").read_text(encoding="utf-8-sig"), re.M)) if (_root / ".env").exists() else set()
check(f"every environment variable the code reads is documented in .env.example (missing: {sorted(_read - _documented)})", _read <= _documented)
check(f"every key set in .env is documented in .env.example (missing: {sorted(_in_env - _documented)})", _in_env <= _documented)

# one source of truth: no course id and no lesson -> cycle arithmetic written out anywhere except where it lives
import ast
from flashcards.courses import COURSES
_code = [*(p for p in (_root / "src").rglob("*.py") if "courses" not in p.relative_to(_root).parts), *(_root / "scripts").glob("*.py")]
_trees = {f: ast.parse(f.read_text(encoding="utf-8-sig")) for f in _code}
_ids = sorted(f"{f.name}:{n.lineno}" for f, t in _trees.items() for n in ast.walk(t)
              if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in COURSES)
check(f"no course id is written out in src/ or scripts/ -- use DEFAULT_COURSE_ID or get_course ({_ids})", not _ids)
_is_cycle_size = lambda s: (isinstance(s, ast.Attribute) and s.attr == "CYCLE_SIZE") or (isinstance(s, ast.Name) and s.id == "CYCLE_SIZE")
_math = sorted(f"{f.name}:{n.lineno}" for f, t in _trees.items() if f.name != "archive.py" for n in ast.walk(t)
               if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.FloorDiv, ast.Mod, ast.Mult)) and (_is_cycle_size(n.left) or _is_cycle_size(n.right)))
check(f"the lesson/cycle arithmetic lives only in archive.py -- use cycle_of / cycle_lessons / ends_cycle / completed_cycles ({_math})", not _math)

# nothing a test runs may leave traces in the real data/, logs/ or backups/: every module-level path under them, and every module
# holding one under its own name, is redirected by tests/conftest.py. A path added to the source and missing there fails here.
_pathish = re.compile(r"(^|_)(DIR|PATH|FILE|ROOT)$")
_pkg = {f.stem: ast.parse(f.read_text(encoding="utf-8-sig")) for f in (_root / "src" / "flashcards").glob("*.py")}
_names = lambda node: {x.id for x in ast.walk(node) if isinstance(x, ast.Name)} | {x.attr for x in ast.walk(node) if isinstance(x, ast.Attribute)}
_assigned = [(m, t.id, n.value) for m, tree in _pkg.items() for n in tree.body if isinstance(n, ast.Assign)
             for t in n.targets if isinstance(t, ast.Name) and t.id.isupper() and _pathish.search(t.id)]
_under_project = lambda v: any(isinstance(c, ast.Constant) and c.value in ("data", "logs", "backups") for c in ast.walk(v))
_origins = {name for _, name, v in _assigned if _under_project(v)}
_real_paths = {(m, name) for m, name, v in _assigned if _under_project(v) or _names(v) & _origins}
_real_paths |= {(m, a.name) for m, tree in _pkg.items() for n in tree.body if isinstance(n, ast.ImportFrom) for a in n.names if a.name in _origins}
_table = next(ast.literal_eval(n.value) for n in ast.parse((_root / "tests" / "conftest.py").read_text(encoding="utf-8-sig")).body
              if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "ISOLATED_PATHS" for t in n.targets))
_isolated = {(m, name) for m, name, _ in _table}
check(f"every path under data/, logs/ or backups/ is isolated in tests/conftest.py (missing: {sorted(_real_paths - _isolated)}; stale: {sorted(_isolated - _real_paths)})",
      _real_paths == _isolated)

print("\nFAILED: %d" % len(fails) if fails else "\nALL PASS")
sys.exit(1 if fails else 0)