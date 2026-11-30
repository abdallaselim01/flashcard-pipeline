"""Offline checks for the trace-logging additions (fake model, temp folders, an ephemeral-port listener; no real API/Anki)."""
import atexit, io, json, os, pathlib, re, shutil, sys, tempfile, threading, time, types as _t, urllib.request
os.environ.setdefault("GEMINI_API_KEY", "test-key")   # the gateway refuses to run without a key; no call leaves the process
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from flashcards import audit, completion, listener as L, recall
from flashcards.extractor import ExtractionOutcome, VocabItem

fails = []
def _tmp():
    """A temp folder that is removed when the script ends (it used to be left in %TEMP% on every run)."""
    d = pathlib.Path(tempfile.mkdtemp())
    atexit.register(shutil.rmtree, d, True)
    return d
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond: fails.append(name)
def events(d):
    return [json.loads(x) for x in (d / "events.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
def V(t): return VocabItem(term=t, meaning="\u0645\u0639\u0646\u0649", category="vocabulary")

# ---- recall: the mechanical filter is now recorded (kept / dropped + which card covered it)
class FakeModels:
    def generate_content(self, **k):
        return _t.SimpleNamespace(parsed=recall.Recall(missed=[
            recall.Missed(term="rush", line="l1", reason="r1"), recall.Missed(term="scan", line="l2", reason="r2")]), text="")
class FakeClient: models = FakeModels()
tmp = _tmp()
audit.init(tmp / "run1", course="t")
recall.make_client = lambda: FakeClient()
rep = recall.check_recall("line one\nline two", [V("hurry / rush"), V("bargain")], models=["m1"], log=lambda *_: None)
ev = [e for e in events(tmp / "run1") if e["event"] == "recall_filtered"]
check("recall result is unchanged (only the uncovered word is missed)", [t for t, _ in rep.missed] == ["scan"])
check("recall_filtered event written once", len(ev) == 1)
check("event lists the kept word", ev and ev[0]["kept"] == ["scan"] and ev[0]["raw"] == 2)
check("event says which card covered the dropped word", ev and ev[0]["dropped"] == [{"term": "rush", "covered_by_card": "hurry / rush"}])
audit._reset()

# ---- completion: every exit and every decision leaves a trace
W = lambda t, m="\u0645\u0639\u0646\u0649": completion.Word(term=t, meaning=m, note="", examples=[])
def run(items, missed, answer=None, ask_fails=False, recall_error=""):
    d = _tmp(); audit.init(d, course="t")
    recall.check_recall = lambda *a, **k: recall.RecallReport(missed=missed, lines={m[0]: "line " + m[0] for m in missed}, model="m1", error=recall_error)
    completion.make_client = lambda: None
    def ask(*a, **k):
        if ask_fails: raise RuntimeError("503 busy")
        return "m1", completion.Completion(words=answer)
    completion._ask = ask
    out = ExtractionOutcome(items=list(items), model_used="m1", story_text="S")
    rep = completion.complete_outcome(None, out, "a\nb", log=lambda *_: None, models=["m1"])
    ev = events(d); audit._reset()
    return rep, ev
rep, ev = run([V("bargain")], [("scan", "r"), ("rush", "r"), ("blank", "r")], [W("scan"), W("rush"), W("blank", "")] )
done = [e for e in ev if e["event"] == "completion_done"]
check("completion_done carries the term names", done and done[0]["missing_terms"] == ["scan", "rush", "blank"] and done[0]["added_terms"] == ["scan", "rush"] and done[0]["left_out_terms"] == ["blank"])
rep, ev = run([V("hurry / rush")], [("rush", "r")], [W("rush")])
done = [e for e in ev if e["event"] == "completion_done"]
check("a word the code ignored is listed with the reason and the covering card", done and done[0]["ignored"] == [{"term": "rush", "why": "a card already accounts for it", "card": "hurry / rush"}] and rep.added == [])
rep, ev = run([V("a")], [("scan", "r")], ask_fails=True)
sk = [e for e in ev if e["event"] == "completion_skipped"]
check("model failure -> completion_skipped with the missing terms", sk and sk[0]["reason"] == "no model answered" and sk[0]["missing"] == ["scan"])
rep, ev = run([V("a")], [])
check("nothing missing -> completion_skipped says so", [e["reason"] for e in ev if e["event"] == "completion_skipped"] == ["the recall check found no taught word without a card"])
rep, ev = run([V("a")], [], recall_error="boom")
check("recall could not run -> completion_skipped says so", [e["reason"] for e in ev if e["event"] == "completion_skipped"] == ["the recall check could not run"])

# ---- listener: timestamps and the event trail
L.EVENTS_PATH = tmp / "listener_events.jsonl"
L._ev("probe", a=1)
rec = json.loads(L.EVENTS_PATH.read_text(encoding="utf-8").splitlines()[0])
check("_ev writes at/pid/event/data", set(("at", "pid", "event", "a")) <= set(rec) and rec["event"] == "probe" and rec["a"] == 1)
buf = io.StringIO(); s = L._Stamped(buf)
print("first", file=s); print("two\nlines", file=s); s.write("part"); s.write("ial\n"); print("", file=s); print("\u0639\u0631\u0628\u064a", file=s)
lines = buf.getvalue().split("\n")
stamp = re.compile(r"^\[\d\d-\d\d \d\d:\d\d:\d\d\] ")
check("every non-empty line is stamped exactly once", all(stamp.match(x) and not stamp.match(stamp.sub("", x, 1)) for x in lines if x.strip()))
check("a line written in two pieces is stamped once", any(x.endswith("partial") and len(stamp.findall(x)) == 1 for x in lines))
check("blank lines stay blank", "" in lines[:-1])
check("the wrapper still behaves like a stream (attribute passthrough)", s.writable() is True)
check("_ev never raises on an unwritable path", (setattr(L, "EVENTS_PATH", tmp / "listener_events.jsonl" / "nope" / "x.jsonl"), L._ev("x"), True)[-1])
L.EVENTS_PATH = tmp / "listener_events.jsonl"

# press -> queue -> run_start/run_end, on an ephemeral port with a fake pipeline (the real listener on 8934 is untouched)
L.process_lesson = lambda url, course: _t.SimpleNamespace(ok=True, message="done")
L.send_toast = lambda *a, **k: None
srv = L.ThreadingHTTPServer(("127.0.0.1", 0), L.Handler); port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
def get(q): return urllib.request.urlopen(f"http://127.0.0.1:{port}{q}", timeout=5).read().decode()
get("/process?url=https://www.youtube.com/watch?v=AAAAAAAAAAA")
for _ in range(50):
    if any(json.loads(x)["event"] == "run_end" for x in L.EVENTS_PATH.read_text(encoding="utf-8").splitlines()): break
    time.sleep(0.1)
try: get("/process")
except Exception: pass
srv.shutdown()
evs = [json.loads(x) for x in L.EVENTS_PATH.read_text(encoding="utf-8").splitlines()]
kinds = [e["event"] for e in evs]
check("a press is recorded with its result", any(e["event"] == "press" and e["result"] == "queued" and e["position"] == 1 for e in evs))
check("run_start then run_end (ok) are recorded", "run_start" in kinds and any(e["event"] == "run_end" and e["ok"] is True for e in evs) and kinds.index("run_start") < kinds.index("run_end"))
check("a press without url is recorded as rejected", any(e["event"] == "press_rejected" for e in evs))
print("\nFAILED: %d" % len(fails) if fails else "\nALL PASS"); sys.exit(1 if fails else 0)