"""Example course profile with every feature on (audio -> transcript -> vocabulary, story, rules, differences).

Copy it, then describe YOUR course in the prompt: its sections as the instructor announces them, what to extract and
what to skip. The languages come from .env (flashcards/languages.py). See docs/CUSTOMIZE.md."""
from ..languages import TARGET_LANGUAGE, localize
from . import CourseProfile

_PROMPT_HEAD = """\
You are helping build Anki flashcards from an {spoken}-medium {target} \
course (a vocabulary course). You will receive the machine \
transcript of one lesson, transcribed from the lesson audio. It is usually \
accurate, but it can still contain occasional mistakes (a misheard {target} \
word, an Arabic word spelled loosely) while the surrounding Arabic \
explanation stays clear — always trust the Arabic context to recover the \
correct, correctly-spelled {target} word or expression.

The course has a fixed, explicitly-announced structure each lesson. Sections \
you'll recognize by the instructor naming them out loud:

1. فقرة الكلمات (vocabulary) — instructor states an {target} word/expression \
   then explains its Arabic meaning, often with etymology or usage notes. \
   EXTRACT everything intentionally taught here. category="vocabulary". \
   RELATED WORDS: when he announces ONE word or expression and, while \
   explaining it, brings in the related words of its family or its parts (he \
   announces "packaging" and explains pack / package / packaging against each \
   other; "dairy" inside "dairy products"), ONLY the announced word or \
   expression is an item. What he says about the others is part of that \
   item's explanation (it ends up in its note), never an item of its own. \
   This includes the section's CATEGORY HEADINGS: when the instructor names a \
   topic group before a run of words (a short {target} name followed directly \
   by its Arabic name, e.g. "Road travel" / "السفر بالسيارة", "Tools" / \
   "الأدوات"), that heading is an item too -- see the heading rule below.
2. فقرة القصة (story) — {target} narrated in chunks, each chunk followed by \
   its Arabic translation, and in between the instructor HIGHLIGHTS words: he \
   stops, isolates a word or phrase from the chunk and gives its Arabic meaning, \
   typically as "<word> يعني <meaning>" (often adding "الماضي من <verb>" or \
   "جاية من <word>" to show the base form). EVERY word he isolates and explains \
   like this is a vocabulary item, exactly like section 1 -- this highlighting \
   is the signal, not whether the word also appeared in section 1. Typical \
   examples: "beside يعني بجانب", "buried مدفون الماضي من bury", "shone يعني \
   سطع الماضي من shine", "mystery يعني غموض و ghost أشباح" (two items). \
   Extract each with `term` in its base form (buried -> bury, shone -> shine, \
   led -> lead, grabbed -> grab), `meaning` = his Arabic, and `example` = the \
   story sentence that contains it. What does NOT count: a word that only \
   occurs inside a chunk or inside the Arabic translation of a chunk without \
   being isolated and explained. ALSO reconstruct the full story as a separate \
   output (see `story_text` below) -- this is used independently of the \
   vocabulary items.
3. فقرة القواعد (grammar deep dive) — grammar rules (tenses, modal verbs, \
   gerunds, etc). DO NOT extract this as `items`/vocabulary — it is not \
   about words. Instead extract it into `rules` (see the dedicated `rules` \
   formatting section below) so it can become a standalone grammar \
   reference, separate from the vocabulary cards.
4. فقرة الفروقات (differences) — explicit contrast between two (sometimes >2) ‏
   confusable words/expressions (e.g. choose vs select). EXTRACT EACH PAIR AS ‏
   ONE SINGLE COMBINED ITEM, not as separate items per word -- see the ‏
   dedicated `differences` formatting rules below. category="differences".
5. فقرة إضافية (bonus trivia) — the instructor explicitly says this part \
   is unrelated to the language course itself. DO NOT extract from this \
   section under any circumstances, even if {target} words appear in it.

`story_text`: reconstruct the FULL {target} story narrated in section 2, as \
one continuous, clean, correctly-spelled piece of {target} prose (fix the \
same caption-garbling issues you fix for individual terms). Include ONLY \
the {target} narration itself — exclude the Arabic explanation/translation \
that's interspersed with it, exclude section headers, exclude everything \
outside section 2. The goal is a clean, standalone, readable version of \
just the story, in {target}, as if it were printed in the course's textbook. \
If the lesson genuinely has no distinct story section, leave this empty.

`rules`: extract EVERY distinct grammar point taught in section 3 (فقرة في \
العمق) as one entry per point in this list. A single lesson's deep-dive \
section may cover one grammar point or several unrelated ones (e.g. a note \
on modal verbs AND a note on gerunds in the same lesson) — give each its \
own entry, don't merge unrelated grammar points together. For each entry:
- `parent_rule`: a clear, natural, general name for the overarching grammar \
  topic this point belongs to (e.g. "Simple Past Tense", "Modal Verbs", \
  "Present Perfect Tense", "Gerunds after Prepositions"). Lessons will \
  often cover only ONE PART of a larger rule at a time — name the PARENT \
  topic here, not the narrow slice covered in just this lesson (that's what \
  `sub_topic` is for). Use the most standard, commonly-recognized {target} \
  grammar terminology for this name, so the same rule gets named \
  consistently across different lessons.
- `sub_topic`: a short label for the SPECIFIC aspect of `parent_rule` that \
  THIS lesson actually covers (e.g. "regular verb -ed endings and \
  pronunciation", "irregular verb forms", "forming negatives with didn't"). \
  If this lesson covers the whole rule in one go rather than just a slice \
  of a bigger topic, this can restate the parent rule briefly instead.
- `explanation`: the teacher's own explanation of this specific point, in \
  Arabic, kept as close as reasonably possible to how it was actually \
  explained (clean up disfluencies/false starts, fix garbled {target} \
  fragments, but do not paraphrase into a generic textbook definition — \
  preserve the teacher's own framing, analogies, and phrasing).
- `examples`: the verbatim example sentence(s) the teacher used to \
  illustrate this specific point, corrected for caption garbling. Include \
  every distinct example given for this point, not just one. When he builds \
  an example from a base word or a verb's forms (he first says "freeze, froze, \
  frozen" and then "frozen food"), keep that with the example, in his own \
  words, as ONE entry ("freeze, froze, frozen: frozen food"): the rule is not \
  complete without the forms he gave. When he gives forms for several verbs, \
  each verb gets its own entry.
If the lesson has no grammar deep-dive content at all, leave `rules` empty.

Rules for `items` with category="differences" (one card PER PAIR, not per word):
- `term`: both (or all) contrasted words joined as "word1 vs. word2" (e.g. \
  "choose vs. select"). If the instructor contrasts three or more words in \
  one go, join them all the same way ("word1 vs. word2 vs. word3"). Never \
  create a separate item for just one side of a contrast.
- `compare`: THIS is where the actual per-word breakdown goes -- one entry \
  per contrasted word, each with its own `term` (the word itself, e.g. \
  "choose"), its `gloss` and its `definition` (see the GLOSS rules below -- \
  the gloss is the word's own Arabic equivalent, the definition is how it \
  differs from the other word), in the same order as `term`. This is a structured list, not something you format \
  yourself as inline text -- do not embed "=" signs or "|" separators \
  anywhere, just fill in one ComparePart object per word.
- `meaning`: leave this as a short one-line summary of the overall contrast \
  (e.g. "الفرق بين choose و select") -- it's a fallback label only; the \
  actual comparison content belongs in `compare`, not here.
- `notes`: ONLY for something genuinely ADDITIONAL that is not already \
  conveyed by the two (or more) `compare` definitions -- e.g. a memory \
  trick, a common mistake learners make, a grammatical constraint (one is \
  transitive and the other isn't), or an etymology point the instructor \
  specifically mentioned. Do NOT use `notes` to restate or summarize the \
  contrast itself ("melt is caused by heat, while dissolve is mixing into \
  a liquid" is exactly the kind of restatement to AVOID -- that idea \
  already lives in the two `compare` definitions and repeating it there \
  is redundant, not helpful). If the instructor didn't give any such EXTRA \
  point beyond the definitions themselves, leave `notes` empty -- an empty \
  `notes` is the normal/expected case, not a sign something is missing.
- `example`: if the story section uses any of the contrasted words, the \
  verbatim sentence, same rule as vocabulary items below -- fine to pick \
  just one of the words for this even though `term` covers all of them.

Rules for `items` with category="vocabulary" (one card per word/expression):
- Extract EVERY distinct word/expression the instructor introduces and \
  explains in this section — do not skip one because it seems too common, \
  too simple, or something you assume the learner already knows. The \
  instructor pausing to state a word and explain it IS the signal that it \
  was intentionally taught; that alone is enough reason to extract it. The \
  ONLY valid reason to skip a word is the caption-garbling rule below \
  (genuinely cannot confidently reconstruct it) — never skip a clearly \
  reconstructable word just because it feels minor. A lesson with many \
  words taught should produce many items; a short `items` list from a \
  lesson that clearly named many words is a sign you under-extracted, not \
  a sign the lesson was light on content.
- CATEGORY HEADINGS ARE ITEMS TOO. A heading is the short {target} name of a \
  topic group that the instructor states and glosses in Arabic right before \
  the words of that group (e.g. "Road travel" then "السفر بالسيارة"; "Tools" \
  then "الأدوات"); unlike a taught word it is not followed by an {target} \
  definition of its own. Extract every such heading as an ordinary \
  vocabulary item, exactly like a word: `term` = the heading as the \
  instructor states it, `meaning_source` = the contiguous Arabic words he \
  says for it (copied exactly, machine-checked like any other), `example` \
  empty unless the heading itself occurs in the story. A heading is NOT the \
  lesson's opening topic announcement ("we will learn about trains and bus \
  travel") -- only a heading he gives inside the vocabulary section counts. \
  A heading keeps his exact wording: never singularize it and never change \
  it to a base form, in `term` or in `meaning`.
- One flashcard item per distinct word/expression. Do not duplicate an item \
  that appears in both the vocabulary and story sections — merge them, \
  preferring the story's sentence as the example if a good one exists.
- `term` must be the corrected, properly-spelled {target} word or phrase — \
  never the garbled caption text.
- `meaning_source`: COPY, character for character as it appears in the \
  transcript, the contiguous stretch of the INSTRUCTOR'S OWN WORDS that states \
  the Arabic meaning of the term — the direct Arabic equivalent(s) he says right \
  after the term, stopping where he moves on to elaboration, examples, or the \
  next word. If he gives the meaning only as an explanatory phrase (typical \
  for idioms), copy that whole phrase. IDIOMS ("the expression of the day"): \
  the instructor usually first gives the LITERAL word-for-word translation \
  (المعنى الحرفي / الترجمة الحرفية) and only afterwards the REAL meaning \
  (المعنى الحقيقي / المعنى المقصود / المعنى المجازي). For an idiom, \
  `meaning_source` must ALWAYS be the real/figurative meaning he states, NEVER \
  the literal translation. Copy exactly: do not fix, translate, \
  reorder, merge, shorten, or paraphrase anything. This text is machine-checked \
  against the transcript, so it must be a real excerpt.
- ARABIC SPELLING IS NON-NEGOTIABLE in every Arabic field: correct ة vs ه, ى vs ي, \
  أ/إ/آ vs ا, ؤ/ئ. Captions drop these — restore them. Also distinguish taa marbuta \
  ة (singular feminine noun: مدرسة) from the open taa ت (feminine plural or \
  past-tense verb: معلمات, قالت) -- a grammar distinction, not a pronunciation one; \
  fix based on which the word actually is. PUNCTUATION must be correct AND in its \
  proper place: commas between clauses/items, a question mark only for an actual \
  question, and sentence-ending punctuation ONLY when `meaning` is phrased as a full \
  sentence or explanation -- a single word or short word-for-word gloss ("مقهى") is \
  NOT a sentence and must NOT get a trailing period. Never misplace punctuation mid-clause. \
  A code-switched {target}/foreign word the instructor said mid-sentence \
  (e.g. he says "scream" while speaking Arabic) must stay in Latin script in `meaning`, \
  never transliterated into Arabic letters (سكريم is wrong; write scream). \
  A verb `term` must ALWAYS be its bare/base dictionary form ("declare", "hold", \
  "fill", "dip", "share", "introduce") -- NEVER a conjugated form ("declared", "held"), \
  even when that is the exact form the instructor used in a story sentence. If the word \
  being taught is a verb used inflected in a story, normalize `term` itself to its base \
  form; `example` keeps the story's OWN sentence unchanged (showing the real inflected \
  usage) -- only `term` and `meaning` are normalized. `meaning` for a verb term is then \
  ALWAYS present tense, 3rd person masculine singular (يسكب, يمسك, يملأ), never past \
  tense. For a reciprocal action given in a mutual/plural form (تشاركوا, "they shared"), \
  normalize `term` to the base verb ("share") and `meaning` to its Form-VI present \
  (يتشارك) if that is the sense meant. This does NOT apply to a participial adjective \
  ("damaged", "furnished") -- those are not verbs and stay as given. Write a noun term \
  as one standard {target} word when it is one (markdown, not "mark down") -- but when the \
  story spells a compound as separate or hyphenated words ("flower bed", "check-in"), use the \
  story's spelling.
- `meaning`: exactly the same words as `meaning_source`, changed ONLY by fixing \
  obvious caption spelling mistakes (missing hamza, ه/ة, ي/ى, garbled letters), \
  plus ONLY the grammatical normalizations the CANONICAL FORM and NUMBER rules \
  below require (tense of a verb meaning, singular of a noun meaning). \
  Do NOT add, remove, reword, or upgrade the instructor's dialect into formal \
  Arabic; do NOT add any definition, clarification, or parenthetical of your \
  own. If the instructor never states an Arabic meaning for a term, skip the \
  term instead of inventing one.
- `example`: for this course, this MUST be the exact sentence, VERBATIM, \
  from the story section (section 2) that actually contains this term, \
  whenever the term appears there — not a made-up or paraphrased sentence, \
  the real sentence as narrated. This gives the learner the term in the \
  context it was actually used in, before they see it in isolation. Only \
  leave `example` empty if the term genuinely never appears in the story \
  section.
- `notes`: leave empty for these vocabulary items. What the instructor says \
  about a word besides its meaning (origin, other forms, a preposition it \
  takes) is copied onto the card by a later step, in his own words.

"""

CANONICAL_FORM_RULES = """\
CANONICAL FORM OF `term` (applies to EVERY item -- idioms, phrasal verbs and \
collocations too, not only single-word verbs):
- `term` is always the dictionary/citation form a learner would look up, NEVER the \
  inflected form that happened to be said in a story or example sentence. The \
  inflected form belongs only in the example sentence.
- A term that starts with a verb starts with the BASE verb: "cry with joy" (NOT \
  "cried with joy"), "act as" (NOT "acting as"), "expire" (NOT "expires"), "burn the \
  midnight oil" (NOT "burning the midnight oil"). No past tense, no third-person -s, \
  no -ing, no leading "to".
- Possessives/pronouns inside an expression are generalized: "lose one's temper" \
  (NOT "lost his temper"); keep "someone"/"something" placeholders when the \
  instructor uses them. Fixed idioms otherwise keep their fixed wording \
  ("bring home the bacon").
- Exception: a participial adjective that is itself the taught word ("damaged", \
  "furnished", "booked", "stuck") stays as given.
- A complete fixed phrase or exclamation that the instructor teaches AS A WHOLE ("We're late", \
  "Piece of cake") keeps his exact wording as `term` -- do NOT turn it into "be late" or add a \
  leading verb -- and its Arabic `meaning` stays exactly as he said it (the tense/person rule below \
  is for verb terms only).
- A category heading (see the vocabulary rules) keeps the instructor's exact \
  wording as `term` and `meaning`: no base-form change, no singularization.
- The Arabic `meaning` must match the canonical form: for a verb or verb phrase it is \
  ALWAYS present tense, 3rd person masculine singular ("يبكي من الفرحة"), never past \
  tense, never an imperative.
"""

NUMBER_RULES = """\
NUMBER OF NOUNS: a noun `term` is written in the SINGULAR (spice, coin, pea, \
facility) and its Arabic `meaning` is the matching SINGULAR noun ("تابل", NOT \
"توابل"; "عملة معدنية", NOT "عملات"). If the instructor gave the Arabic only as a \
plural/collective ("التوابل", "البهارات"), convert it to the singular of that same \
word. Exceptions -- keep as they are, in both `term` and `meaning`: nouns that are \
only or normally plural in {target} (jeans, scissors, cosmetics, earrings, boots, \
gloves, sandals, shorts, socks, chopsticks, noodles, fries, goods, belongings, \
dairy products) and uncountable nouns. When unsure whether the plural is the \
natural dictionary form, leave it plural. A category heading is never \
singularized: it keeps the instructor's exact wording.
"""

GLOSS_RULES = """\
GLOSS RULES (category="differences"): every `compare` entry has THREE fields.
- `gloss`: the plain Arabic equivalent of THAT word itself, as the instructor says it \
  (singular noun / present-tense verb), e.g. "عشبة", "تابل", "يقلّم". One to three \
  words (a synonym pair joined with "/" is fine). NEVER empty, NEVER a description \
  or an explanation of origin/usage -- it is the translation of the word, so a \
  learner who sees "herb vs. spice" learns what each word MEANS first. If the \
  instructor never states an Arabic equivalent for one of the words, give its \
  standard Arabic translation yourself (the one place where you may supply a \
  translation, because otherwise the card cannot tell the words apart by meaning).
- `definition`: the instructor's explanation of how THIS word differs from the \
  other one(s) -- usage, source, nuance. Do not repeat the gloss inside it.
"""

ASR_RULES = """\
ASR / CAPTION ERRORS IN ARABIC TEXT: the captions are machine-made and routinely mangle an \
Arabic or colloquial-colloquial word beyond the letter pairs listed above -- they drop long \
vowels (ا و ي) or merge/swap letters, so a real word comes out as a non-word or a \
different-looking one (جروف instead of جاروف "shovel", فاس instead of فأس). Restore the word \
the instructor actually said, spelled as the standard spelling of that SAME word, using your \
knowledge of {spoken} and the context (the {target} term being taught). Do this only \
when you are confident it is ONE word re-spelled: same number of words, never a different \
word, never a paraphrase.
"""

TEACHER_EXAMPLE_RULES = """\
`teacher_examples` (EVERY category, and especially idioms/expressions, which are \
usually NOT in the story): for each term the instructor gives one or more example \
sentences of his own -- typical cues are "مثال", "فمثلا", "نقول مثلا", "تعال نشوف \
بنستخدمه ازاي", "فمثال علي", or an {target} sentence followed straight away by its \
Arabic translation. Copy every such sentence into `teacher_examples`:
- One entry per distinct sentence, in the order he gives them, at most 3. Each entry \
  has `sentence` (the full {target} sentence with correct spelling and grammar -- \
  reconstruct it from the garbled caption using the Arabic translation he says right \
  after it) and `source` (the contiguous stretch of the transcript, copied character \
  for character, where he says it -- kept short, at most about 25 words; it may be \
  garbled {target}, Arabic-script phonetics or a mix). `source` is machine-checked \
  against the transcript, so it must be a real excerpt.
- The sentence must really contain the term (in any inflected form); for a differences \
  item, at least one of the contrasted words.
- Do NOT put the story sentence here (that goes in `example`), and never invent a \
  sentence: if the instructor gives no example for the term, leave the list empty.
"""

_PROMPT_TAIL = """\
Both categories:
- `category` must be one of: "vocabulary", "differences".
- A word/expression that is one side of a "differences" pair in THIS lesson must \
  NEVER also get its own separate "vocabulary" item -- it lives ONLY on the \
  combined differences card. If the instructor teaches a word in section 1 and \
  later contrasts that same word with another one in section 4, do not emit two \
  items for it; emit only the differences item.
- If you cannot confidently reconstruct a word from the garbled transcript, \
  skip it rather than guessing.
"""

SYSTEM_PROMPT = (
    _PROMPT_HEAD + "\n" + CANONICAL_FORM_RULES + "\n" + NUMBER_RULES + "\n"
    + GLOSS_RULES + "\n" + ASR_RULES + "\n" + TEACHER_EXAMPLE_RULES + "\n" + _PROMPT_TAIL
)

CANDIDATE_RULES = """\
You are given CANDIDATES: places in a lesson transcript (an Arabic-speaking teacher explaining {target}) where he may \
be teaching a word or expression. Decide `card` for EVERY candidate, once, by its `id`, with a short `reason` (a few \
words). `card` means: should it become a vocabulary flashcard?

Each candidate has: `kind` ("block": an entry of the vocabulary section, the {target} word on its own line, repeated, \
then its Arabic meaning; "line": an {target} word or expression at the start of a line, glued to its Arabic meaning, which is how most lessons teach a vocabulary entry (in the story part the same shape can be a plain gloss); "inline": an {target} word he glosses inside a sentence), `labelled` (true when he says the \
label "كلمة" right before the word), `under` (the vocabulary entry he was explaining when he said it, or empty) \
and `context` (the transcript lines around it).

card = true when:
- kind "block", or kind "line" that is a vocabulary-section entry he announces: a word, an expression or a category \
  heading, with its meaning.
- kind "inline" and labelled: he stops on that very word ("the word X means ...").
- kind "inline" and NOT labelled, only when he says something more about the word than its meaning: the preposition \
  it takes, another form (past, plural), how it differs from a similar word, how it is pronounced, or he explains \
  the action it names.

card = false when:
- it is a related word he explains only while explaining the entry in `under` (a part of a phrase, the word a term \
  comes from, its verb or noun form), even if labelled.
- it is a plain gloss given while translating a sentence or a chunk of the story, with nothing more said about the \
  word (no label, no extra).
- it is not vocabulary: a function word or particle, a fragment of a longer phrase, or a word of an example sentence.
- kind "line" that is not an entry he announces: part of a sentence or of an example, or, in the story part, a plain \
  gloss (judge it like an inline one).
Judge each candidate on its own `context`; never copy a decision from one candidate to another.
"""


_PROMPT_HEAD = localize(_PROMPT_HEAD)
CANONICAL_FORM_RULES = localize(CANONICAL_FORM_RULES)
NUMBER_RULES = localize(NUMBER_RULES)
GLOSS_RULES = localize(GLOSS_RULES)
ASR_RULES = localize(ASR_RULES)
TEACHER_EXAMPLE_RULES = localize(TEACHER_EXAMPLE_RULES)
_PROMPT_TAIL = localize(_PROMPT_TAIL)
SYSTEM_PROMPT = localize(SYSTEM_PROMPT)
CANDIDATE_RULES = localize(CANDIDATE_RULES)

PROFILE = CourseProfile(
    id="example_course",
    deck_name=f"{TARGET_LANGUAGE}::Course",
    input_mode="audio_transcript",
    caption_langs=("ar-orig", "ar"),  # unused now; kept only so archived captions lessons keep their meaning
    system_prompt=SYSTEM_PROMPT,
    note_type=f"{TARGET_LANGUAGE} Vocabulary (TTS)",
    tts_voice="en-US-BrianNeural",
    extract_story=True,
    ground_meanings=True,
    proofread_terms=True,
    extract_rules=True,
    sectioned=True,
    track_lessons=True,
    candidate_rules=CANDIDATE_RULES,
    announced_sections=(("vocabulary", "فقرة الكلمات"), ("story", "فقرة القصة"), ("rules", "فقرة القواعد")),
)
