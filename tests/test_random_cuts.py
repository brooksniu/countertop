"""Random parts cut out of random prompts. What is not marked must always be left."""

import random
from pathlib import Path

import pytest
from test_page import finger, screen  # noqa: F401

CUTS = (Path(__file__).parent / "pretend_prompt.js").read_text()


def prompt(dice, untidy):
    """Words, chips, Chinese and words too long for a line, with odd spaces if it is untidy."""
    gaps = [[" "]] * 9 + [["\n"]]
    if untidy:
        gaps += [[" ", " "], ["\n"], [" ", "\n"], ["\n", "\n"]]
    items = []
    for _ in range(dice.randrange(8, 24)):
        items += dice.choice(gaps) if items else []
        kind = dice.random()
        if kind < 0.06:
            items += ["[Image #1]"]
        elif kind < 0.12:
            items += [chr(dice.randrange(0x4E00, 0x4F00)) for _ in range(dice.randrange(1, 9))]
        else:
            most = 60 if kind < 0.15 else 9
            items += [dice.choice("abcdefghi/-") for _ in range(dice.randrange(1, most))]
    return items


def word(items, at):
    first = last = at
    while first and items[first - 1].strip():
        first -= 1
    while last + 1 < len(items) and items[last + 1].strip():
        last += 1
    return first, last


def some_cut(dice, kind):
    items = prompt(dice, kind != "tidy")
    letters = [n for n, item in enumerate(items) if item.strip()]
    first, last = sorted(dice.choices(letters, k=2))
    if dice.random() < 0.6:  # mostly a word, as when a finger is held on it
        first, last = word(items, last)
    at = dice.randrange(len(items) + 1)
    if kind == "after another":  # the cursor is where a word was just cut
        gone = word(items, dice.choice(letters))
        if gone[0] <= last and first <= gone[1]:
            return None
        size = gone[1] - gone[0] + 1
        del items[gone[0] : gone[1] + 1]
        at = gone[0]
        if first > at:
            first, last = first - size, last - size
    case = {"items": items, "at": at, "first": first, "last": last}
    case |= {"cols": dice.choice([44, 50, 51]), "delay": dice.randrange(5, 120)}
    pauses = {"breaks": (0, 0, 70, 150, 300, 700, 1200), "long breaks": (0, 0, 1600, 2500)}
    case["breaks"] = [dice.choice(pauses.get(kind, (0,))) for _ in range(5)]
    # Typed by the server or on another screen. Its arrow keys could still lead a cut astray.
    keys = dice.choice([[" "], ["z"], ["[Image #2]"], ["o", "k"]])
    case["stray"] = {"after": dice.randrange(700), "keys": keys} if kind == "disturbed" else None
    return case


@pytest.mark.parametrize(
    "kind", ["tidy", "untidy", "after another", "breaks", "long breaks", "disturbed"]
)
async def test_only_the_marked_part_goes(screen, kind):  # noqa: F811
    dice = random.Random(kind)
    cases = [case for _ in range(90) if (case := some_cut(dice, kind))]
    page = await screen(1300, 800)
    page.set_default_timeout(60000)
    refused = 0
    for case, cut in zip(cases, await page.evaluate(CUTS, cases), strict=True):
        items, first, last = case["items"], case["first"], case["last"]
        marked = "".join(items[first : last + 1])
        rest = "".join(items[:first] + items[last + 1 :])
        left = cut["left"]
        if case["stray"]:  # what was typed meanwhile may be anywhere
            extra = "".join(case["stray"]["keys"])
            left = next(
                (
                    left[:n] + left[n + len(extra) :]
                    for n in range(len(left))
                    if left.startswith(extra, n)
                    and left[:n] + left[n + len(extra) :] in (rest, cut["before"])
                ),
                left,
            )
        assert left == (cut["before"] if cut["told"] else rest), (cut, case)
        # Whether a full line also ended there, or had spaces behind it, is not on the screen.
        assert "".join(cut["copied"].split()) == "".join(marked.split()), (cut, case)
        refused += bool(cut["told"])
    # Refusing is right when something else was typed, and rare otherwise.
    assert refused <= len(cases) * {"disturbed": 1, "long breaks": 1, "breaks": 0.5}.get(kind, 0.03)
