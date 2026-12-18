"""Check and fill page numbers in the distributed Word example."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sections.word_pagination import cache_pages


if __name__ == "__main__":
    cache_pages(Path(sys.argv[1]), required=True)
