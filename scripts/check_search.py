"""Check which web-search backend FacykeOS uses and whether it answers.

    python scripts/check_search.py

Prints the backend in use (never a key), then runs three searches and a news search and reports how many
results each returned and the reason if one failed. Run it after setting BRAVE_SEARCH_KEY or TAVILY_API_KEY
in .env. A search or two failing on the free DuckDuckGo fallback is normal; with a key set it should not.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.tools import web_search as w  # noqa: E402

QUERIES = ["B2B SaaS annual customer churn benchmark", "EU AI Act obligations for small businesses", "python 3.14 release notes"]


def main() -> int:
    backends = [name for name, key in (("Brave", "BRAVE_SEARCH_KEY"), ("Tavily", "TAVILY_API_KEY")) if w._get_key(key)]
    print("Search backend:", " -> ".join(backends + ["DuckDuckGo (free, intermittent)"]))
    if not backends:
        print("No search key is set: results can be missing at random. Set BRAVE_SEARCH_KEY or TAVILY_API_KEY in .env.")
    bad = 0
    for q in QUERIES:
        t = time.time()
        results, err = w.web_search_ex(q, 5)
        state = f"{len(results)} results" if results else (f"FAILED: {err}" if err else "0 results (search worked)")
        bad += 0 if results else 1
        print(f"  {time.time() - t:4.1f}s  {state:30}  {q}")
    t = time.time()
    news, err = w.get_news_ex("artificial intelligence regulation", 3)
    print(f"  {time.time() - t:4.1f}s  {(str(len(news)) + ' articles') if news else ('FAILED: ' + str(err))}  (news)")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
