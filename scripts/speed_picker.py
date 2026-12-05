"""
Speed picker: try different speech rates with the voice of one of your courses, so you can pick a rate by ear.

Usage: python scripts/speed_picker.py [voice] [sample text]      (default voice: the default course's tts_voice)
"""
import asyncio
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import edge_tts

from flashcards.courses import DEFAULT_COURSE_ID, get_course

DEFAULT_SAMPLE = "This is a sample of the customer service department."
RATES = ["-30%", "-20%", "-10%", "+0% (default)", "+10%", "+20%"]


async def main():
    voice = sys.argv[1] if len(sys.argv) > 1 else get_course(DEFAULT_COURSE_ID).tts_voice
    sample = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_SAMPLE
    while True:
        print(f"\nRates to try for {voice}:")
        for i, r in enumerate(RATES, 1):
            print(f"  {i}) {r}")
        print("  q) quit")
        pick = input("\nPlay which number? > ").strip()
        if pick.lower() == "q":
            break
        try:
            label = RATES[int(pick) - 1]
        except (ValueError, IndexError):
            print("Invalid choice, try again.")
            continue
        print(f"Playing at {label} ...")
        await edge_tts.Communicate(sample, voice, rate=label.split(" ")[0]).save("speed_preview.mp3")
        os.startfile("speed_preview.mp3")
        print("(Check your default media player. Come back here to try another rate.)")


if __name__ == "__main__":
    asyncio.run(main())
