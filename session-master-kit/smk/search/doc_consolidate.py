#!/usr/bin/env python3
"""Suggest consolidation of overlapping Markdown passages using warmed local vectors only."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
from itertools import combinations
import json
import operator
import os
from pathlib import Path
import re
import sqlite3
import sys
import time


def _guide(path):
    """Restrict inbox links to ordinary, current Markdown guides under docs."""
    if not re.fullmatch(r"docs/(?:[\w-]+/)*[\w-]+\.md", path):
        return False
    p = Path(path.lower())
    if set(p.parts) & {"agent-status", "archive", "archives", "decisions", "generated", "history",
                       "logs", "memory", "reports", "rules", "status", "templates"}:
        return False
    return p.stem not in {"changelog", "decisions", "handover", "hard-rules", "index", "open-questions",
                          "open-tasks", "readme", "status", "tasks", "template"}


def _current_files(db, root, eligible):
    """Reject indexes for another checkout and files changed since their last indexing."""
    row = db.execute("SELECT v FROM meta WHERE k='root'").fetchone()
    if not row or Path(row[0]).resolve() != root:
        raise ValueError("wrong project")
    current = set()
    for path, mtime, size in db.execute("SELECT path,mtime,size FROM files"):
        if not _guide(path) or (eligible and not eligible(path)):
            continue
        source = root / path
        try:
            if source.resolve() != source or not source.is_file():
                continue
            st = source.stat()
        except (OSError, RuntimeError):
            continue
        if st.st_mtime == mtime and st.st_size == size:
            current.add(path)
    return current


def _subject(passage):
    """Use only a short label from a heading. No Markdown, commands, or additional lines."""
    title = passage.partition("\n")[0].rsplit(" > ", 1)[-1].split("(", 1)[0].strip()
    return title if re.fullmatch(r"[\w][\w -]{1,39}", title) else "Shared guidance"


def _suggestions(rows, deadline, excluded=frozenset()):
    """Shortlist shared phrases before comparing vectors. Avoid same-file and linked passages."""
    postings = defaultdict(list)
    sections = []
    edges = defaultdict(dict)
    for path, line, passage, vector, norm in sorted(rows, key=lambda row: row[:3]):
        if time.monotonic() >= deadline:
            raise TimeoutError()
        _, _, body = passage.partition("\n")
        body = re.sub(r"^#+ .*(?:\n|$)", "", body, count=1)
        if body.lstrip().startswith(("|", "~~~", "```")):
            continue
        words = re.findall(r"[^\W\d_]\w+", body.lower())
        terms = {w for w in words if len(w) >= 4}
        if len(terms) < 12:
            continue
        phrases = set(zip(words, words[1:], words[2:], words[3:]))
        # Discount boilerplate. Four shared four-word phrases and substantial vocabulary
        # overlap distinguish repeated advice from a similar subject or heading alone.
        counts = Counter(i for phrase in phrases if len(postings[phrase]) < 32 for i in postings[phrase])
        for i, shared in counts.items():
            if shared < 4:
                continue
            other, start, text, tokens, vec, length = sections[i]
            # Rows are sorted by path, so the earlier document comes first in the pair.
            if path == other or (other, path) in excluded:
                continue
            if Path(path).name in text or Path(other).name in passage:
                continue
            overlap = len(terms & tokens) / min(len(terms), len(tokens))
            if overlap < .40 or len(vector) != len(vec):
                continue
            score = sum(map(operator.mul, vector, vec)) / (norm * length)
            if score >= .76:
                edges[i][len(sections)] = edges[len(sections)][i] = (score, shared)
        for phrase in phrases:
            postings[phrase].append(len(sections))
        sections.append((path, line, passage, terms, vector, norm))

    return _groups(sections, edges, deadline)


def _groups(sections, edges, deadline):
    """Build bounded groups from strongest edges. Every pair must match on those exact sections."""
    groups = {}
    for i in edges:
        for j in edges[i]:
            if j <= i:
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError()
            group = [i, j]
            common = edges[i].keys() & edges[j].keys()
            while common and len(group) < 5:
                # Prefer the addition with the strongest weakest edge, with stable input order on ties.
                member = max(common, key=lambda k: (min(edges[k][g] for g in group), -k))
                group.append(member)
                common.intersection_update(edges[member])
            ids = tuple(sorted(group))
            evidence = [edges[a][b] for a, b in combinations(ids, 2)]
            groups[ids] = (min(score for score, _ in evidence), min(count for _, count in evidence))

    chosen = []
    used = set()
    for ids in sorted(groups, key=lambda g: (-len(g), -groups[g][0], -groups[g][1], g)):
        group = [sections[i][:3] for i in ids]
        if any(path in used for path, _, _ in group):
            continue
        # Inserting unrelated lines above a match must not cause a repeat notification.
        key = [(path, " ".join(text.split())) for path, _, text in group]
        fingerprint = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        refs = ", ".join(f"{path}:{line}" for path, line, _ in group)
        score, shared = groups[ids]
        summary = (f"{_subject(group[0][2])}. Compare {refs} "
                   f"(minimum cosine {score:.2f}, at least {shared} shared four-word phrases per pair).")
        chosen.append({"id": fingerprint, "summary": summary,
                       "text": summary + " Consolidate only verified duplicates. Preserve all unique guidance, "
                       "examples, caveats and exceptions. Flag conflicts for review."})
        used.update(path for path, _, _ in group)
        if len(chosen) == 30:
            break
    return chosen


def _unavailable():
    """Initial result, also returned on a missing kit or unreadable index."""
    return dict(status="unavailable", files=0, sections=0, embedded=0, suggestions=[],
                reason="Cannot read the current project's docs index, settings or embedding cache.")


def scan(project, config, state, *, rag=None, eligible=None):
    """Reuse the read-only content join and loopback model identity check. No new embeddings."""
    from smk.project import folders
    from smk.search import doc_hybrid, helper_llm, paths
    from smk.search.doc_exclusions import load_pairs
    report = _unavailable()
    try:
        excluded = load_pairs(state)
    except (OSError, ValueError):
        report["reason"] = "Cannot read document pair exclusions."
        return report
    deadline = time.monotonic() + 5
    try:
        root = Path(project).resolve()
        rag = rag or folders.index_folder(str(root), state)
        index = Path(paths.indexes(str(root), config, rag)["doc"])
        with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True, timeout=.5)) as db:
            db.execute("BEGIN")
            files = _current_files(db, root, eligible)
            report["files"] = len(files)
            report["sections"] = sum(n for p, n in db.execute("SELECT path,count(*) FROM chunks GROUP BY path") if p in files)
            prepared = doc_hybrid.prepare(db, project=str(root), config=config, state=state) if files else None
        if prepared and prepared[1].partition("@")[2]:
            cached = [(p, line, helper_llm.doc_chunk_text(head, text), vector, norm)
                      for (p, line, _, head, text), vector, norm in prepared[2] if p in files]
            report["embedded"] = len(cached)
            if len({p for p, *_ in cached}) >= 2:
                report.update(status="ok", suggestions=_suggestions(cached, deadline, excluded))
                del report["reason"]
                return report
        report["reason"] = "Need semantic search for docs switched on, a local model and current cached embeddings for at least two guides."
    except (OSError, ValueError, sqlite3.Error):
        pass
    return report


def main(project=None, eligible=None):
    """Read settings from the installed kit and print a human-readable or JSON report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print the report for the task loop")
    args = parser.parse_args()
    root = project or Path(__file__).resolve().parents[3]
    kit = str(root / "session-master-kit")
    sys.path.insert(0, kit)
    try:
        from smk.search import helper_llm
        registry = helper_llm._providers()
        config = registry.load_config(str(root), kit)
        state = registry.state_dir(str(root), config)
        result = scan(root, config, state, eligible=eligible)
    except (ImportError, OSError, ValueError):
        result = _unavailable()
    finally:
        sys.path.pop(0)
    if args.json:
        print(json.dumps(result))
    else:
        print("{files} guides, {embedded}/{sections} sections with cached embeddings.".format(**result))
        for item in result["suggestions"][:5]:
            print(item["text"])
        if not result["suggestions"]:
            print(result.get("reason", "No strong matches."))


if __name__ == "__main__":
    main()
