# Configuration

There are two files. `.env` holds secrets and language choices (copy it from `.env.example`, where each key is described).
`settings.json` holds the operational numbers.

## settings.json

Edit a value and save. The listener restarts itself once no lesson is running; scheduled jobs read the file when they start.
An unknown, missing or out-of-range key is refused with a message that names it, and a running listener keeps its previous
values until the file is fixed.

| Key | Default | What it controls |
| --- | --- | --- |
| `arabic_check.max_words` | 3 | Longest word-for-word replacement the language check may make |
| `lessons.cycle_size` | 6 | New lessons before each review day |
| `coverage.batch` | 40 | Candidates per coverage decision call |
| `coverage.rounds` | 3 | Asks per coverage step before giving up on unanswered items |
| `extraction.completeness_rounds` | 2 | Extra passes that look for taught words with no card |
| `gateway.rate_limit_max_wait_seconds` | 90 | A rate limit that reopens within this is waited out |
| `gateway.overload_pause_seconds` | 2.0 | Pause between two passes of an overloaded model chain |
| `gateway.bad_output_passes` | 3 | Whole passes of unusable output before the error is raised |
| `gateway.xhigh_attempts` | 2 | Attempts at the highest thinking level before stepping down |
| `cards.max_teacher_examples` | 3 | Teacher examples kept per card |
| `listener.code_check_interval_seconds` | 10 | How often the listener looks for changed code or settings |
| `listener.retry_check_interval_seconds` | 60 | How often the listener checks for lessons to retry |
| `models.min_cooldown_seconds` | 5 | Shortest cool-down after a rate-limit answer |
| `models.request_timeout_ms` | 1200000 | Time limit for one model call (milliseconds) |
| `meaning_repair.rounds` | 2 | Rounds of repairing missing meanings |
| `meaning_repair.batch` | 40 | Cards per meaning-repair call |
| `proofread.batch_size` | 25 | Cards per proofreading call |
| `review.patterns_per_cycle` | 3 | Grammar patterns practised in each review sheet |
| `review.max_reminders` | 5 | Reminders sent for a review that is not marked done |
| `runlock.timeout_seconds` | 3600.0 | How long a job waits for another job to finish |
