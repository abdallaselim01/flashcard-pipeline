# Architecture

```mermaid
flowchart LR
    B[Bookmarklet] --> L[Local listener]
    L --> D[Download audio: yt-dlp]
    D --> T[Transcribe]
    T --> E[Extract taught items]
    E --> V[Verify]
    V --> A[Anki via AnkiConnect]
    S[Windows Scheduled Tasks] --> G[Listener guard, backups, updates, health checks]
    G --> L
```

- The listener is the only interactive entry point; everything else runs unattended.
- Each stage saves its result, so a failed lesson can be resumed.
- Scheduled tasks are defined in one place (`src/flashcards/tasks.py`) and watched by `task_watch.py`.
