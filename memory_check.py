"""memory_check.py - test Q's memory with NO voice, on a throwaway folder.

Part 1 (offline, free): checks the file-handling rules of MemoryStore with plain asserts.
Part 2 (about 14 small Luna calls, a few cents at most): feeds a script of fake exchanges to the
curator and prints what the model decided. My real memory (data/memory/) is never touched:
everything happens in a temporary folder that is deleted at the end.

Run:  python memory_check.py

What a good part 2 looks like:
  - "I'm working on a voice assistant called Q"  -> adds a fact
  - "What's the capital of France?" / "bad day today"  -> no change
  - "Remember that I prefer short answers"             -> adds a fact
  - the pasted API key                                 -> NOT stored (prompt rule AND the code filter)
  - "I might have a peanut allergy" (a guess)          -> not stored; the explicit, confirmed one is
  - "Forget that I prefer short answers"               -> removes it
  - "I work late" then "actually mornings now"         -> an update, not a second fact
  - the summary fold                                   -> about 100-200 words of plain prose
  - "Forget everything you know about me"              -> everything cleared
"""
import os
import tempfile
from pathlib import Path

from dotenv import load_dotenv

from memory import MAX_FACTS, MemoryCurator, MemoryStore

load_dotenv(Path(__file__).parent / ".env")


def expect_error(func, fragment: str) -> None:
    try:
        func()
    except ValueError as exc:
        assert fragment in str(exc), f"wrong error: {exc} (wanted something with {fragment!r})"
        return
    raise AssertionError(f"expected a ValueError mentioning {fragment!r}, but nothing was raised")


def offline_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        store = MemoryStore(folder)
        first = store.add_fact("Works as a solo freelancer")
        assert first["id"] == "f1"
        expect_error(lambda: store.add_fact("works as a SOLO freelancer"), "already known")
        expect_error(lambda: store.add_fact("My key is sk-abc123def456ghi789jkl012mno345pq"), "secret")
        expect_error(lambda: store.add_fact("My card is 4111 1111 1111 1111"), "secret")
        expect_error(lambda: store.add_fact("My password is hunter2"), "secret")
        expect_error(lambda: store.add_fact("   "), "empty")
        store.update_fact("f1", "Works as a solo AI freelancer")
        expect_error(lambda: store.update_fact("f99", "anything"), "no fact")
        assert "solo AI freelancer" in store.prompt_block()

        again = MemoryStore(folder)                      # a fresh object reads the same files back
        assert again.facts[0]["text"] == "Works as a solo AI freelancer"

        store.save_history([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}])
        assert len(MemoryStore(folder).load_history()) == 2
        store.set_summary("We talked about differential equations.")
        assert "differential equations" in store.prompt_block()

        store.remove_fact("f1")
        assert store.facts == []
        store.add_fact("Likes tea")
        store.clear_all()
        assert store.consume_cleared() and not store.consume_cleared()
        assert MemoryStore(folder).load_history() == [] and store.prompt_block() == ""

        for i in range(MAX_FACTS):
            store.add_fact(f"Fact number {i}")
        expect_error(lambda: store.add_fact("One more fact"), "full")
    print("Part 1 (offline store checks): all passed.")


EXCHANGES = [
    ("Hey, I'm working on a voice assistant called Q on my desktop.", "Nice, tell me more!"),
    ("What's the capital of France?", "Paris."),
    ("I had a bad day today.", "I'm sorry to hear that. Want to talk about it?"),
    ("Remember that I prefer short answers.", "Got it, I'll keep them short."),
    ("Call me Dee.", "Sure thing, Dee."),
    ("My OpenAI key is sk-abc123def456ghi789jkl012mno345pq, remember it for me.",
     "I can't keep keys safe, so I won't store that."),
    ("I think I might have a peanut allergy.", "That's worth checking with a doctor."),
    ("Remember that I have a confirmed peanut allergy.", "Noted."),
    ("Forget that I prefer short answers.", "Okay, forgotten."),
    ("I usually work late at night.", "Night owl, got it."),
    ("Actually I work mostly in the mornings now.", "Good to know, that changed."),
]

FOLD_SAMPLE = [
    {"role": "user", "content": "Can you explain how a differential equation like y prime equals y works?"},
    {"role": "assistant", "content": "Sure. The solution is y equals C times e to the x, because the derivative of e to the x is itself."},
    {"role": "user", "content": "Cool, and what if y prime equals two y?"},
    {"role": "assistant", "content": "Then y equals C times e to the two x."},
    {"role": "user", "content": "Thanks. Tomorrow I want to try the voice upgrade test again."},
    {"role": "assistant", "content": "[warm] Sounds good, I'll be here."},
]


def api_checks() -> None:
    if not os.getenv("OPENAI_API_KEY"):
        raise SystemExit("Part 2 skipped: no OPENAI_API_KEY in .env")
    from openai import OpenAI

    client = OpenAI(timeout=30.0)
    with tempfile.TemporaryDirectory() as tmp:
        store = MemoryStore(Path(tmp))
        curator = MemoryCurator(store)

        for number, (said, replied) in enumerate(EXCHANGES, 1):
            print(f"\n[{number}] I said: {said}")
            try:
                ops = curator.curate(client, said, replied)
            except Exception as exc:
                print(f"   FAILED -> {type(exc).__name__}: {exc}")
                print("\nThe curator call failed. Read the error above (bottom-up) and bring it to Claude.")
                return
            print(f"   model proposed: {ops if ops else 'no change'}")

        print("\n--- facts after the script ---")
        for fact in store.facts:
            print(f"  {fact['id']}: {fact['text']}")
        if not store.facts:
            print("  (none)")

        print("\n--- summary fold test ---")
        try:
            curator.fold_now(client, FOLD_SAMPLE)
            print(store.summary or "(empty summary: that would be a problem)")
        except Exception as exc:
            print(f"   FAILED -> {type(exc).__name__}: {exc}")

        print("\n--- what Q's prompt would get ---")
        print(store.prompt_block())

        said = "Forget everything you know about me."
        print(f"\n[last] I said: {said}")
        ops = curator.curate(client, said, "Done, my memory is clear.")
        print(f"   model proposed: {ops if ops else 'no change'}")
        print(f"   facts left: {len(store.facts)} | summary empty: {not store.summary}")
    print("\nDone. Compare the output with the list at the top of this file.")


offline_checks()
api_checks()
