"""Build script generating assets/dictionary_120k.db (140k+ English headwords)."""

from __future__ import annotations

import sqlite3
import tempfile
import zlib
from pathlib import Path

import nltk


DB_OUTPUT_PATH = Path(__file__).resolve().parent / "dictionary_120k.db"

POS_LABELS: dict[str, str] = {
    "n": "noun",
    "v": "verb",
    "a": "adj",
    "s": "adj",
    "r": "adv",
}


def build_dictionary_db(output_path: Path = DB_OUTPUT_PATH) -> int:
    """Build compressed SQLite dictionary from WordNet with 120,000+ headwords."""
    nltk_dir = Path(tempfile.gettempdir()) / "smartdesk_nltk"
    if not (nltk_dir / "corpora" / "wordnet").exists() and not (nltk_dir / "corpora" / "wordnet.zip").exists():
        nltk.download("wordnet", download_dir=str(nltk_dir), quiet=True)
    if str(nltk_dir) not in nltk.data.path:
        nltk.data.path.insert(0, str(nltk_dir))

    from nltk.corpus import wordnet as wn  # noqa: PLC0415

    # Map lowercase word -> (canonical_headword, primary_pos, list of (pos, concise_def))
    entries: dict[str, tuple[str, str, list[str]]] = {}

    for synset in wn.all_synsets():
        pos_label = POS_LABELS.get(synset.pos(), synset.pos())
        raw_def = synset.definition().strip()
        if not raw_def:
            continue
        for lemma in synset.lemmas():
            headword = lemma.name().replace("_", " ").strip()
            if not headword:
                continue
            key = headword.lower()
            bucket = entries.get(key)
            formatted_def = f"({pos_label}) {raw_def}"
            if bucket is None:
                entries[key] = (headword, pos_label, [formatted_def])
            else:
                defs = bucket[2]
                if len(defs) < 4 and formatted_def not in defs:
                    defs.append(formatted_def)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()

    conn = sqlite3.connect(str(output_path))
    try:
        conn.execute("PRAGMA journal_mode=OFF;")
        conn.execute("PRAGMA synchronous=OFF;")
        conn.execute("PRAGMA page_size=4096;")
        conn.execute(
            """
            CREATE TABLE entries (
                word TEXT PRIMARY KEY,
                headword TEXT NOT NULL,
                pos TEXT NOT NULL,
                def_zlib BLOB NOT NULL
            ) WITHOUT ROWID;
            """
        )

        rows = [
            (
                key,
                headword,
                pos_label,
                zlib.compress("; ".join(defs).encode("utf-8"), level=6),
            )
            for key, (headword, pos_label, defs) in entries.items()
        ]
        conn.executemany(
            "INSERT INTO entries (word, headword, pos, def_zlib) VALUES (?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        conn.execute("VACUUM;")
    finally:
        conn.close()

    return len(entries)


if __name__ == "__main__":
    total = build_dictionary_db()
    size_mb = DB_OUTPUT_PATH.stat().st_size / (1024 * 1024)
    print(f"Built {DB_OUTPUT_PATH} with {total} headwords ({size_mb:.2f} MB)")
