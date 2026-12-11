"""Deterministic, reference-preserving compaction of correction history for review briefs.

A correction delta (the exact diff of one correction attempt) is shown hunk by hunk. A hunk is left out of the
brief only when it removes nothing and every run of lines it adds appears verbatim, consecutively and in the same
file in the reviewed cumulative diff that accompanies the brief. Such a hunk carries no information the reviewer
does not already receive. Every hunk that removes or changes lines (deleted or weakened tests, reverted code) or
adds anything not visible in the final diff is kept in full with its context. The full delta's SHA-256 is always
stated, and the full delta is stored next to the plan for audit.

Prior acceptance obligations, including the implementation guidance the original worker was given, are
rendered verbatim once per distinct record (task + spec hash) instead of once per correction that inherits them.
"""
from __future__ import annotations

import hashlib
import json


def _sections(diff: str):
    """Yield (header_lines, path, hunks) per file; each hunk is a list of lines starting with its @@ header."""
    header, hunks, path = [], [], None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            if header or hunks:
                yield header, path, hunks
            header, hunks, path = [line], [], None
        elif line.startswith("@@"):
            hunks.append([line])
        elif hunks:
            hunks[-1].append(line)
        else:
            header.append(line)
            if line.startswith("+++ "):
                path = line[6:] if line.startswith("+++ b/") else path
            elif line.startswith("--- a/") and path is None:
                path = line[6:]
    if header or hunks:
        yield header, path, hunks


def _runs(lines):
    """Maximal runs of consecutive added lines ('+' prefix stripped)."""
    run = []
    for line in lines:
        if line.startswith("+"):
            run.append(line[1:])
        else:
            if run:
                yield tuple(run)
            run = []
    if run:
        yield tuple(run)


def added_runs(final_diff: str) -> dict[str, list[tuple[str, tuple]]]:
    """Per post-image path: (final hunk header, maximal run of added lines)."""
    out: dict[str, list[tuple[str, tuple]]] = {}
    for _, path, hunks in _sections(final_diff):
        if path is None:
            continue
        for hunk in hunks:
            out.setdefault(path, []).extend((hunk[0], run) for run in _runs(hunk[1:]))
    return out


class FinalDiff:
    """The reviewed diff's added lines, each usable once: a historical hunk can be omitted only by matching lines no
    other omitted hunk (of any correction in the same brief) has already matched."""

    def __init__(self, final_diff: str):
        self.runs = added_runs(final_diff)
        self.used: dict[tuple[str, int], list[tuple[int, int]]] = {}

    def _find(self, path: str, block: tuple, taken: dict) -> tuple | None:
        n = len(block)
        for k, (header, run) in enumerate(self.runs.get(path, [])):
            spans = self.used.get((path, k), []) + taken.get((path, k), [])
            for i in range(len(run) - n + 1):
                if run[i:i + n] == block and all(i + n <= a or b <= i for a, b in spans):
                    return k, i, i + n, header
        return None

    def claim(self, hunk: list[str], path: str | None) -> list[str] | None:
        """The final hunk headers matched by every added block of ``hunk`` (and mark them used), or None."""
        body = hunk[1:]
        if path is None or any(line.startswith("-") for line in body):
            return None
        blocks = list(_runs(body))
        if not blocks:
            return None
        taken: dict[tuple[str, int], list[tuple[int, int]]] = {}
        headers = []
        for block in blocks:
            found = self._find(path, block, taken)
            if found is None:
                return None
            k, a, b, header = found
            taken.setdefault((path, k), []).append((a, b))
            headers.append(header)
        for key, spans in taken.items():
            self.used.setdefault(key, []).extend(spans)
        return headers


def subsumed(hunk: list[str], path: str | None, final: "FinalDiff") -> bool:
    return final.claim(hunk, path) is not None


def compact_delta(delta: str, final: "str | FinalDiff | None") -> tuple[str, dict]:
    """(text for the brief, stats). Without a final diff nothing is omitted. Pass one FinalDiff for all deltas of
    a brief so that one final occurrence never accounts for two historical additions."""
    if final is None:
        return delta, {"hunks": None, "omitted_hunks": 0, "omitted_bytes": 0}
    if isinstance(final, str):
        final = FinalDiff(final)
    out, hunks, omitted, omitted_bytes = [], 0, 0, 0
    for header, path, file_hunks in _sections(delta):
        out.extend(header)
        for hunk in file_hunks:
            hunks += 1
            matched = final.claim(hunk, path)
            if matched is not None:
                text = "\n".join(hunk)
                omitted += 1
                omitted_bytes += len(text.encode("utf-8"))
                added = sum(1 for line in hunk[1:] if line.startswith("+"))
                where = "; ".join(dict.fromkeys(matched))
                out.append(f"{hunk[0]}  [omitted from this brief: {added} added line(s), no removals; the same "
                           f"lines appear consecutively in the reviewed diff of {path}, hunk {where}]")
            else:
                out.extend(hunk)
    text = "\n".join(out) + ("\n" if delta.endswith("\n") else "")
    return text, {"hunks": hunks, "omitted_hunks": omitted, "omitted_bytes": omitted_bytes}


def obligation_key(record: dict) -> str:
    return f"{record.get('task')}@{str(record.get('spec_sha256') or '')[:12]}"


def dedupe_obligations(per_task: list[tuple[str, list[dict]]]) -> tuple[list[dict], dict[str, list[str]]]:
    """Distinct records in first-seen order, and for each correction task the keys it carries."""
    seen: dict[str, dict] = {}
    carried: dict[str, list[str]] = {}
    for tid, records in per_task:
        keys = []
        for record in records:
            key = obligation_key(record)
            if key in seen and seen[key] != record:
                key = key + "#" + hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()[:8]
            seen.setdefault(key, record)
            keys.append(key)
        carried[tid] = keys
    return [dict(record, ref=key) for key, record in seen.items()], carried
