"""One definition of what counts as taught in the Story. The extraction prompt and the recall check both read it from here,
so the two can never drift apart."""

STORY_ATTENTION = (
    "explains the word, compares it, points out a form, a preposition or a usage, re-explains it in other words "
    "than the one equivalent (what it looks like, what it does, what it is for), or tells the learner to remember it"
)

# What is NOT a word entry, said once for the extraction prompt and the recall check (they used to say it separately,
# and the recall check did not say it at all).
NOT_ENTRY_FUNCTION = "A grammar remark he makes in the Story about how a function word (an article, for example) is used is not an entry."
COMPARISON_HEAD = "A comparison he gives as one passage"
COMPARISON_TAIL = "is not also split into one entry per word; entries for the words of a comparison exist only for words he taught as vocabulary items in their own right."

