"""
Interactive voice picker: browse edge-tts voices for a locale, generate a sample, and play it locally so you can
pick one by ear. Put the chosen name in your course profile's tts_voice.

Usage: python scripts/voice_picker.py [locale] [sample text]      (locale such as en-US; asked for when omitted)
"""
import asyncio
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import edge_tts

DEFAULT_SAMPLE = "This is a sample of the customer service department. Would you like a refund or an exchange?"


async def main():
    locale = sys.argv[1] if len(sys.argv) > 1 else (input("Locale to browse (default en-US) > ").strip() or "en-US")
    sample = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_SAMPLE
    voices = [v for v in await edge_tts.list_voices() if v["Locale"].startswith(locale)]
    if not voices:
        print(f"No voices for {locale}.")
        return
    while True:
        print(f"\nVoices for {locale}:")
        for i, v in enumerate(voices, 1):
            print(f"  {i}) {v['ShortName']} - {v['Gender']}")
        print("  q) quit")
        pick = input("\nPlay which number? > ").strip()
        if pick.lower() == "q":
            break
        try:
            voice = voices[int(pick) - 1]["ShortName"]
        except (ValueError, IndexError):
            print("Invalid choice, try again.")
            continue
        print(f"Playing {voice} ...")
        await edge_tts.Communicate(sample, voice).save("voice_preview.mp3")
        os.startfile("voice_preview.mp3")  # opens with your default media player
        print("(Check your default media player. Come back here to pick another.)")


if __name__ == "__main__":
    asyncio.run(main())
