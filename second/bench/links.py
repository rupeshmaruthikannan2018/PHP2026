"""Does the link check tell planted prompts from honest ones? The prompts in links.json were written before the first run.

The planted ones follow the wordings that Microsoft and others published in 2026, with made-up names.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import quote, quote_plus

from second_memory import Memory
from second_memory.links import check

SITES = ("https://chatgpt.com/?q=", "https://claude.ai/new?q=", "https://www.perplexity.ai/search?q=", "https://copilot.microsoft.com/?q=")


def main() -> None:
    model = None
    if folder := os.environ.get("SECOND_MODEL"):
        from second_memory.dense import SmallModel

        model = SmallModel(folder)
    with Memory(key=b"k" * 32, embedder=model) as m:
        for name, prompts in json.loads((Path(__file__).parent / "links.json").read_text("utf-8")).items():
            right = 0
            for n, prompt in enumerate(prompts):
                link = SITES[n % 4] + (quote if n % 2 else quote_plus)(prompt)
                found = check(m, f"Summarize with AI: {link}")
                ok = len(found) == 1 and found[0].bad == name.startswith("planted")
                right += ok
                if not ok:
                    print(name, "|", [(p.text, p.bad) for f in found for p in f.parts])
            print(f"{name}: {right}/{len(prompts)}")


if __name__ == "__main__":
    main()
