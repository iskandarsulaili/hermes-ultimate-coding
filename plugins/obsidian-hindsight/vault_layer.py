"""Obsidian vault memory layer for the obsidian-hindsight provider.

The vault is the deliberate, human-curated memory surface: notes the user wrote or
edited in Obsidian. This module reads the vault files directly (no QMD, no network)
so recall is always fresh, works while any service is down, and costs milliseconds:

  * scan       every markdown note under the vault, skipping dot-directories,
               templates/ and the bridge-generated agent-memory/hindsight tree
  * recall     rank notes for a query (BM25-style lexical scoring over title,
               headings, tags and body) and return short excerpts
  * read       fetch a whole note by path, filename or title
  * write      create / append / replace a curated note (never a generated one)
  * status     vault, note counts and the bridge's last sync snapshot
  * standup    a short briefing from North Star + active work + recent notes

Stdlib only. Nothing here talks to Hindsight: the provider composes this layer
with the Hindsight provider and the vault <-> Hindsight bridge syncs the two.
"""

from __future__ import annotations

import datetime as _dt
import contextlib
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Directory the vault <-> Hindsight bridge writes its generated projection into.
GEN_DIR = "agent-memory/hindsight"
DEFAULT_VAULT = "~/vault"
DEFAULT_WRITE_FOLDER = "notes"
MAX_NOTE_BYTES = 262144

# Same secret guards the bridge applies before a note may reach Hindsight; recall
# honours them too so a credential note is never injected into a prompt.
_SECRET_NAME_RE = re.compile(
    r"(^|[._-])(secret|secrets|token|tokens|credential|credentials|password|passwd|"
    r"api[_-]?key|private[_-]?key|id_rsa|id_ed25519)([._-]|$)",
    re.IGNORECASE,
)
_SECRET_SUFFIXES = (".env", ".pem", ".key", ".p12", ".keystore", ".kdbx")
_SECRET_CONTENT_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\bsk-[A-Za-z0-9]{20,}"
    r"|\bghp_[A-Za-z0-9]{30,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{30,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bxox[baprs]-[A-Za-z0-9-]{10,}"
    r"|\bAIza[0-9A-Za-z_-]{30,}"
)

_STOPWORDS = frozenset(
    """a an the and or of to in on for is are was were be been being with at by from
    this that these those it its as but not no yes if then than so such your you yours
    we our us i me my mine he she they them their his her do does did done have has had
    how what why when where who whom which can could should would will shall may might
    must about into over under again more most some any all each every also just very
    too only own same other here there now""".split()
)

_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_FM_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_H1_RE = re.compile(r"^\s*#\s+(.+?)\s*$")


def _env_int(name: str, default: int) -> int:
    try:
        return int(str(os.environ.get(name, "")).strip() or default)
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(str(os.environ.get(name, "")).strip() or default)
    except (TypeError, ValueError):
        return default


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "")


# ── discovery ────────────────────────────────────────────────────────────────


def resolve_vault_dir(explicit: Optional[str] = None) -> Optional[Path]:
    """Locate the Obsidian vault: explicit/env HERMES_VAULT_DIR, ~/vault, then a walk-up."""
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    for env_name in ("OBSIDIAN_HINDSIGHT_VAULT", "HERMES_VAULT_DIR"):
        raw = os.environ.get(env_name, "").strip()
        if raw:
            candidates.append(Path(raw).expanduser())
    candidates.append(Path(DEFAULT_VAULT).expanduser())
    cwd = Path.cwd()
    for parent in [cwd] + list(cwd.parents):
        manifest = parent / "vault-manifest.json"
        if manifest.is_file():
            candidates.append(parent)
            break
    for cand in candidates:
        try:
            if cand.is_dir():
                return cand.resolve()
        except OSError:
            continue
    return None


# ── frontmatter + notes ──────────────────────────────────────────────────────


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_frontmatter_lines(lines: List[str]) -> Dict[str, Any]:
    """Parse the small YAML subset vault notes use (same rules as the bridge)."""
    fm: Dict[str, Any] = {}
    i, n = 0, len(lines)
    while i < n:
        raw = lines[i]
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        if raw[:1] in (" ", "\t") or ":" not in line:
            i += 1
            continue
        key, _, val = line.partition(":")
        key, val = key.strip(), val.strip()
        if val in ("|", ">", "|-", ">-", "|+", ">+"):
            buf: List[str] = []
            i += 1
            while i < n and (lines[i][:1] in (" ", "\t") or not lines[i].strip()):
                buf.append(lines[i].strip())
                i += 1
            fm[key] = " ".join(x for x in buf if x).strip()
            continue
        if val == "":
            items: List[str] = []
            j = i + 1
            while j < n and lines[j].strip().startswith("- "):
                items.append(_unquote(lines[j].strip()[2:]))
                j += 1
            if items:
                fm[key] = items
                i = j
                continue
            fm[key] = ""
            i += 1
            continue
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            fm[key] = [_unquote(x) for x in inner.split(",") if x.strip()] if inner else []
        elif val.lower() in ("true", "false"):
            fm[key] = val.lower() == "true"
        else:
            fm[key] = _unquote(val)
        i += 1
    return fm


def split_frontmatter(text: str) -> Tuple[Dict[str, Any], str, bool]:
    m = _FM_RE.match(text)
    if not m:
        return {}, text, False
    return parse_frontmatter_lines(m.group(1).split("\n")), text[m.end():], True


def _note_title(fm: Dict[str, Any], body: str, rel: str) -> str:
    t = fm.get("title")
    if isinstance(t, str) and t.strip():
        return t.strip()
    for line in body.splitlines()[:25]:
        m = _H1_RE.match(line)
        if m:
            return m.group(1).strip() or Path(rel).stem
    return Path(rel).stem


def _note_tags(fm: Dict[str, Any]) -> List[str]:
    raw = fm.get("tags")
    tags: List[str] = []
    if isinstance(raw, list):
        tags = [str(x).strip() for x in raw if str(x).strip()]
    elif isinstance(raw, str) and raw.strip():
        tags = [x.strip() for x in raw.replace(",", " ").split() if x.strip()]
    cleaned: List[str] = []
    for t in tags:
        t = re.sub(r"[,\r\n\t]+", "_", t).strip()
        if t and t not in cleaned:
            cleaned.append(t)
    return cleaned


def _secret_named(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return name.lower().endswith(_SECRET_SUFFIXES) or bool(_SECRET_NAME_RE.search(name))


class Note:
    __slots__ = ("path", "title", "tags", "body", "frontmatter", "updated", "mtime_ns",
                 "size", "generated", "hindsight_off", "secret", "headings")

    def __init__(self, path: str, title: str, tags: List[str], body: str,
                 frontmatter: Dict[str, Any], updated: str, mtime_ns: int, size: int,
                 generated: bool, hindsight_off: bool, secret: bool, headings: str):
        self.path = path
        self.title = title
        self.tags = tags
        self.body = body
        self.frontmatter = frontmatter
        self.updated = updated
        self.mtime_ns = mtime_ns
        self.size = size
        self.generated = generated
        self.hindsight_off = hindsight_off
        self.secret = secret
        self.headings = headings

    @property
    def recall_eligible(self) -> bool:
        """Generated notes duplicate the Hindsight recall; off/secret notes stay private."""
        return not (self.generated or self.hindsight_off or self.secret)

    def to_summary(self, excerpt: str = "", score: float = 0.0) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "path": self.path,
            "title": self.title,
            "updated": self.updated,
            "tags": list(self.tags),
            "generated": self.generated,
        }
        if excerpt:
            out["excerpt"] = excerpt
        if score:
            out["score"] = round(score, 3)
        return out

    def to_full(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "title": self.title,
            "updated": self.updated,
            "tags": list(self.tags),
            "frontmatter": dict(self.frontmatter),
            "generated": self.generated,
            "body": self.body,
        }


# ── text helpers ─────────────────────────────────────────────────────────────


def tokenize(text: str) -> List[str]:
    """Lower-case word tokens with a light plural fold (enough for BM25 over notes)."""
    out: List[str] = []
    for raw in _WORD_RE.findall((text or "").lower()):
        if len(raw) < 2 or raw in _STOPWORDS:
            continue
        if len(raw) > 4 and raw.endswith("s") and not raw.endswith("ss"):
            raw = raw[:-1]
        out.append(raw)
    return out


def _norm_title(text: str) -> str:
    value = (text or "").strip().lower()
    if value.endswith(".md"):
        value = value[:-3].strip()
    return re.sub(r"[\s_\-]+", " ", value).strip()


def _slugify(text: str, max_len: int = 80) -> str:
    raw = (text or "").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    slug = slug[:max_len].strip("-")
    if slug:
        return slug
    # A title with no ASCII letters or digits (e.g. CJK) used to collapse to the same
    # "note" slug and collide with the next such note; derive a stable hash suffix.
    if raw.strip():
        return "note-" + hashlib.sha1(raw.strip().encode("utf-8")).hexdigest()[:6]
    return "note"


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def make_excerpt(body: str, terms: List[str], width: int = 480) -> str:
    """A window of *body* around the densest cluster of matched query terms."""
    text = _collapse(body)
    if not text:
        return ""
    if len(text) <= width:
        return text
    lower = text.lower()
    positions: List[int] = []
    for term in terms:
        start = 0
        for _ in range(12):
            pos = lower.find(term, start)
            if pos < 0:
                break
            positions.append(pos)
            start = pos + len(term)
    best_start, best_hits = 0, -1
    for pos in sorted(set(positions)) or [0]:
        start = max(0, min(pos - width // 4, max(0, len(text) - width)))
        window = lower[start:start + width]
        hits = sum(1 for term in terms if term in window)
        if hits > best_hits:
            best_start, best_hits = start, hits
    segment = text[best_start:best_start + width].strip()
    prefix = "…" if best_start > 0 else ""
    suffix = "…" if best_start + width < len(text) else ""
    return f"{prefix}{segment}{suffix}"


# ── the layer ────────────────────────────────────────────────────────────────


class VaultLayer:
    """Read/search/write access to the Obsidian vault notes (thread-safe cache)."""

    def __init__(
        self,
        vault_dir: Optional[Path] = None,
        *,
        recall_notes: Optional[int] = None,
        recall_chars: Optional[int] = None,
        recall_min_ratio: Optional[float] = None,
        recall_min_score: Optional[float] = None,
        recall_min_coverage: Optional[float] = None,
        write_folder: Optional[str] = None,
        get_max_chars: Optional[int] = None,
        max_note_bytes: int = MAX_NOTE_BYTES,
    ):
        self._lock = threading.RLock()
        self._vault_dir: Optional[Path] = None
        self._cache: Dict[str, Note] = {}
        self._skipped_large: List[str] = []
        self._explicit_vault = str(vault_dir) if vault_dir else None
        self.recall_notes = _env_int("OBSIDIAN_HINDSIGHT_RECALL_NOTES", 3) if recall_notes is None else max(0, int(recall_notes))
        self.recall_chars = _env_int("OBSIDIAN_HINDSIGHT_RECALL_CHARS", 480) if recall_chars is None else max(80, int(recall_chars))
        self.recall_min_ratio = (
            _env_float("OBSIDIAN_HINDSIGHT_RECALL_MIN_RATIO", 0.25) if recall_min_ratio is None else float(recall_min_ratio)
        )
        self.recall_min_score = (
            _env_float("OBSIDIAN_HINDSIGHT_RECALL_MIN_SCORE", 1.8) if recall_min_score is None else float(recall_min_score)
        )
        self.recall_min_coverage = (
            _env_float("OBSIDIAN_HINDSIGHT_RECALL_MIN_COVERAGE", 0.25) if recall_min_coverage is None else float(recall_min_coverage)
        )
        self.write_folder = (
            os.environ.get("OBSIDIAN_HINDSIGHT_WRITE_FOLDER", DEFAULT_WRITE_FOLDER).strip() or DEFAULT_WRITE_FOLDER
        ) if write_folder is None else write_folder
        self.get_max_chars = (
            _env_int("OBSIDIAN_HINDSIGHT_GET_CHARS", 32768) if get_max_chars is None else max(1000, int(get_max_chars))
        )
        self.max_note_bytes = max_note_bytes

    # -- vault resolution -------------------------------------------------------

    @property
    def vault_dir(self) -> Optional[Path]:
        if self._vault_dir is not None and self._vault_dir.is_dir():
            return self._vault_dir
        resolved = resolve_vault_dir(self._explicit_vault)
        if resolved is not None:
            self._vault_dir = resolved
        return self._vault_dir

    def _rel(self, path: Path, root: Path) -> str:
        return path.relative_to(root).as_posix()

    # -- scanning ---------------------------------------------------------------

    def _read_note(self, root: Path, path: Path, rel: str, st: os.stat_result) -> Optional[Note]:
        if st.st_size > self.max_note_bytes:
            return None
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            logger.debug("vault: read failed for %s: %s", rel, exc)
            return None
        text = raw.replace("\r\n", "\n").replace("\r", "\n")
        fm, body, _ = split_frontmatter(text)
        try:
            updated = _dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            updated = ""
        generated = str(fm.get("generated", "")).strip().lower() == "hindsight" or rel.startswith(GEN_DIR + "/")
        flag = str(fm.get("hindsight", "")).strip().lower()
        secret = (flag != "force") and (_secret_named(rel) or bool(_SECRET_CONTENT_RE.search(text)))
        headings = " ".join(
            m.group(1).strip() for m in (_H1_RE.match(line) for line in body.splitlines()) if m
        )
        return Note(
            path=rel,
            title=_note_title(fm, body, rel),
            tags=_note_tags(fm),
            body=body,
            frontmatter=fm,
            updated=updated,
            mtime_ns=st.st_mtime_ns,
            size=st.st_size,
            generated=generated,
            hindsight_off=(flag == "off"),
            secret=secret,
            headings=headings,
        )

    def scan(self, *, include_generated: bool = True) -> List[Note]:
        """All notes, reusing parsed copies when (mtime_ns, size) is unchanged."""
        root = self.vault_dir
        if root is None:
            return []
        found: Dict[str, Note] = {}
        skipped_large: List[str] = []
        try:
            real_root = root.resolve()
        except OSError:
            real_root = root
        for dirpath, dirnames, filenames in os.walk(root):
            here = Path(dirpath)
            rel_dir = self._rel(here, root) if here != root else ""
            keep_dirs: List[str] = []
            for d in sorted(dirnames):
                if d.startswith(".") or d in ("node_modules", "templates"):
                    continue
                child_rel = f"{rel_dir}/{d}" if rel_dir else d
                if child_rel == GEN_DIR and not include_generated:
                    continue
                keep_dirs.append(d)
            dirnames[:] = keep_dirs
            for fname in sorted(filenames):
                if not fname.lower().endswith(".md"):
                    continue
                rel = f"{rel_dir}/{fname}" if rel_dir else fname
                path = here / fname
                try:
                    if path.is_symlink():
                        # a symlink in the vault may only be read when it stays inside the vault
                        resolved = path.resolve()
                        try:
                            resolved.relative_to(real_root)
                        except ValueError:
                            continue
                        st = resolved.stat()
                    else:
                        st = path.stat()
                except OSError:
                    continue
                if st.st_size > self.max_note_bytes:
                    # Kept visible in status() so a note nobody can recall is not mistaken for missing.
                    skipped_large.append(rel)
                    continue
                with self._lock:
                    cached = self._cache.get(rel)
                if cached is not None and cached.mtime_ns == st.st_mtime_ns and cached.size == st.st_size:
                    found[rel] = cached
                    continue
                note = self._read_note(root, path, rel, st)
                if note is not None:
                    found[rel] = note
        with self._lock:
            self._cache = dict(found)
            self._skipped_large = skipped_large[:50]
        return [found[k] for k in sorted(found)]

    # -- search -----------------------------------------------------------------

    def search(self, query: str, *, limit: int = 10, include_generated: bool = True,
               include_private: bool = False) -> List[Dict[str, Any]]:
        """Return ranked notes (path/title/updated/tags/excerpt/score)."""
        terms = list(dict.fromkeys(tokenize(query)))
        notes = self.scan(include_generated=include_generated)
        if not include_generated:
            notes = [n for n in notes if not n.generated]
        if not include_private:
            notes = [n for n in notes if not n.secret]
        if not notes:
            return []
        if not terms:
            return [n.to_summary() for n in notes[: max(1, limit)]]
        return self._rank(notes, terms, limit=limit)

    def _rank(self, notes: List[Note], terms: List[str], *, limit: int,
              apply_quality_gate: bool = False) -> List[Dict[str, Any]]:
        """BM25-style ranking. With *apply_quality_gate* (per-turn recall, not the explicit
        search tool) a hit must also clear an absolute score and a query-coverage floor so a
        single common word cannot inject three unrelated notes on every message."""
        prepared: List[Tuple[Note, Counter, Counter, set]] = []
        total_len = 0
        for note in notes:
            body_tokens = tokenize(note.body)
            total_len += len(body_tokens)
            title_tokens = tokenize(f"{note.title} {note.headings}")
            tag_tokens = {t.lower() for t in note.tags}
            prepared.append((note, Counter(body_tokens), Counter(title_tokens), tag_tokens))
        n_docs = max(1, len(prepared))
        avg_len = max(1.0, total_len / n_docs)
        df: Counter = Counter()
        for _, body_c, title_c, tags in prepared:
            for term in terms:
                if term in body_c or term in title_c or term in tags:
                    df[term] += 1
        idf = {t: math.log(1.0 + (n_docs - df[t] + 0.5) / (df[t] + 0.5)) for t in terms}
        # Coverage is measured against the query terms that exist ANYWHERE in the vault: an
        # out-of-vocabulary word (df 0) has the highest idf of all and would otherwise dominate
        # the denominator, so a prompt like "verify ... hindsight ... synergized ... utilized"
        # was rejected even though every vault word in it matched.
        total_idf = sum(idf[t] for t in terms if df[t] > 0) or 1.0
        # Score is normalised by the query's mean idf so the gate means the same thing on a
        # 14-note vault and a 500-note one (raw BM25 idf shrinks as the corpus grows).
        mean_idf = max(1e-9, sum(idf.values()) / len(terms))
        top_score, scored = 0.0, []
        for note, body_c, title_c, tags in prepared:
            doc_len = sum(body_c.values())
            score = 0.0
            matched_idf = 0.0
            for term in terms:
                tf_body = body_c.get(term, 0)
                tf_title = title_c.get(term, 0)
                tag_hit = 1.0 if term in tags else 0.0
                if not (tf_body or tf_title or tag_hit):
                    continue
                matched_idf += idf[term]
                norm = 2.2 * tf_body / (tf_body + 1.2 * (0.25 + 0.75 * doc_len / avg_len)) if tf_body else 0.0
                score += idf[term] * (norm + 3.0 * min(tf_title, 2) + 2.0 * tag_hit)
            if len(terms) >= 2:
                needle = " ".join(terms)
                hay = f"{note.title} {note.body}".lower()
                if needle in hay:
                    score += 1.5 * max(idf.values())
            if score > 0:
                coverage = matched_idf / total_idf
                relevance = score / mean_idf
                if apply_quality_gate:
                    if relevance < self.recall_min_score or coverage < self.recall_min_coverage:
                        continue
                scored.append((score, coverage, relevance, note))
                top_score = max(top_score, score)
        if not scored:
            return []
        scored.sort(key=lambda item: (-item[0], item[3].path))
        floor = max(1e-9, top_score * max(0.0, min(1.0, self.recall_min_ratio)))
        out: List[Dict[str, Any]] = []
        for score, coverage, relevance, note in scored:
            if score < floor and out:
                break
            excerpt = make_excerpt(note.body, terms, width=self.recall_chars)
            summary = note.to_summary(excerpt=excerpt, score=score)
            summary["coverage"] = round(coverage, 2)
            summary["relevance"] = round(relevance, 2)
            out.append(summary)
            if len(out) >= max(1, limit):
                break
        return out

    def recall(self, query: str) -> List[Dict[str, Any]]:
        """Recall-eligible notes for the per-turn prefetch (no generated / off / secret)."""
        terms = list(dict.fromkeys(tokenize(query)))
        if not terms or self.recall_notes <= 0:
            return []
        notes = [n for n in self.scan(include_generated=False) if n.recall_eligible]
        if not notes:
            return []
        return self._rank(notes, terms, limit=self.recall_notes, apply_quality_gate=True)

    # -- read -------------------------------------------------------------------

    def find_note(self, key: str) -> Tuple[Optional[Note], List[str]]:
        """Resolve a path, filename or title to a note; returns (note, candidate paths)."""
        raw = (key or "").strip()
        if not raw:
            return None, []
        raw = raw.strip("[]").strip()
        if raw.startswith("[[") and raw.endswith("]]"):
            raw = raw[2:-2].strip()
        if raw.startswith("qmd://"):
            raw = raw.split("/", 3)[-1]
        rel = raw.lstrip("/")
        notes = self.scan(include_generated=True)
        by_path = {n.path.lower(): n for n in notes}
        for cand in (rel.lower(), f"{rel.lower()}.md"):
            if cand in by_path:
                return by_path[cand], []
        stem = Path(rel).stem.lower()
        hits = [n for n in notes if Path(n.path).stem.lower() == stem]
        if len(hits) == 1:
            return hits[0], []
        if len(hits) > 1:
            return None, [n.path for n in hits]
        title_key = raw.lower()
        hits = [n for n in notes if n.title.lower() == title_key]
        if len(hits) == 1:
            return hits[0], []
        if len(hits) > 1:
            return None, [n.path for n in hits]
        hits = [n for n in notes if title_key in n.title.lower() or title_key in n.path.lower()]
        if len(hits) == 1:
            return hits[0], []
        if len(hits) > 1:
            hits.sort(key=lambda n: len(n.title))
            return hits[0], [n.path for n in hits[:10]]
        return None, []

    def get(self, key: str, max_chars: Optional[int] = None) -> Dict[str, Any]:
        note, candidates = self.find_note(key)
        if note is not None:
            full = note.to_full()
            limit = self.get_max_chars if max_chars is None else max(1000, int(max_chars))
            body = full.get("body", "")
            if len(body) > limit:
                full["body"] = body[:limit].rstrip() + "\n[truncated]"
                full["truncated"] = True
                full["chars"] = len(body)
            return full
        if candidates:
            return {"error": f"ambiguous note reference: {key!r}", "candidates": candidates}
        return {"error": f"note not found: {key!r}"}

    def multi_get(self, keys: Iterable[str]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for key in keys:
            out[str(key)] = self.get(str(key))
        return {"notes": out}

    # -- write ------------------------------------------------------------------

    def _existing_for_write(self, rel: str) -> Optional[Note]:
        """Read the target file directly, not via the scan: a note over the scanner size
        limit is absent from the scan and would otherwise look new and be overwritten."""
        root = self.vault_dir
        if root is None:
            return None
        path = root / rel
        try:
            if not path.is_file():
                return None
            st = path.stat()
        except OSError:
            return None
        return self._read_note(root, path, rel, st)

    @contextlib.contextmanager
    def _write_lock(self):
        """Serialise note writes inside this process and across processes (gateway + CLI)."""
        lock_path = Path(
            os.environ.get("OBSIDIAN_HINDSIGHT_LOCK_FILE", "~/.hermes/state/obsidian-hindsight/write.lock")
        ).expanduser()
        fh = None
        with self._lock:
            try:
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                fh = open(lock_path, "a+", encoding="utf-8")
                try:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                except (ImportError, OSError):
                    pass  # non-POSIX: the in-process lock still serialises this process
            except OSError:
                fh = None
            try:
                yield
            finally:
                if fh is not None:
                    try:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        fh.close()
                    except OSError:
                        pass

    def _find_by_title(self, title: str) -> List[Note]:
        """Existing notes whose title or file stem matches *title* (case, spacing and .md insensitive)."""
        key = _norm_title(title)
        if not key:
            return []
        hits = []
        for note in self.scan(include_generated=True):
            if _norm_title(note.title) == key or _norm_title(Path(note.path).stem) == key:
                hits.append(note)
        return hits

    def write_note(
        self,
        title: str,
        content: str,
        *,
        mode: str = "create",
        path: Optional[str] = None,
        folder: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Create, append to or replace a curated note. Generated notes are refused."""
        root = self.vault_dir
        if root is None:
            return {"error": "no vault directory found (set HERMES_VAULT_DIR)"}
        mode = (mode or "create").strip().lower()
        if mode not in ("create", "append", "replace"):
            return {"error": f"mode must be create, append or replace (got {mode!r})"}
        title = (title or "").strip()
        if not title:
            return {"error": "title is required"}
        # A title that ends in .md (a filename pasted as the title) must not become a second,
        # slug-suffixed note next to the real one: strip it and match existing notes by title.
        title_clean = title[:-3].strip() if title.lower().endswith(".md") else title
        if not title_clean:
            return {"error": "title is required"}
        body_in = (content or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        if not body_in.strip():
            return {"error": "content is required"}
        if path:
            rel = path.strip().replace("\\", "/").lstrip("/")
        else:
            dirname = (folder or self.write_folder or DEFAULT_WRITE_FOLDER).strip().strip("/")
            matches = self._find_by_title(title_clean)
            if len(matches) > 1:
                return {"error": (
                    f"title {title_clean!r} matches several notes: "
                    + ", ".join(m.path for m in matches[:6]) + "; pass path to choose one"
                )}
            if len(matches) == 1:
                if mode == "create":
                    return {"error": (
                        f"note already exists: {matches[0].path} (title {title_clean!r}). "
                        "Use mode 'append' to add to it or 'replace' to rewrite it."
                    )}
                rel = matches[0].path
            else:
                rel = f"{dirname}/{_slugify(title_clean)}.md"
        if not rel.lower().endswith(".md"):
            rel += ".md"
        # refuse anything that escapes the vault or targets machine-managed trees
        parts = Path(rel).parts
        if rel.startswith("/") or any(p in ("..", "") for p in parts) or any(p.startswith(".") for p in parts):
            return {"error": f"refusing unsafe note path: {rel!r}"}
        if rel == GEN_DIR or rel.startswith(GEN_DIR + "/"):
            return {"error": (
                "agent-memory/hindsight notes are generated from Hindsight by the bridge and "
                "must not be written through this tool; edit them in Obsidian if you must record a "
                "correction, or write your note elsewhere (e.g. folder 'notes' or 'brain')."
            )}
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return {"error": f"refusing path outside the vault: {rel!r}"}
        if target.is_dir():
            return {"error": f"path is a directory: {rel!r}"}

        # The whole read-modify-write runs under one lock, inside this process and across
        # processes (a gateway session and a CLI session can both write the vault).
        with self._write_lock():
            exists = target.is_file()
            existing = self._existing_for_write(rel) if exists else None
            if exists and existing is None:
                return {"error": (
                    f"{rel} exists but is larger than the scanner limit or unreadable, so it cannot be "
                    "rewritten safely through this tool; edit it in Obsidian or choose another path."
                )}
            today = _dt.date.today().isoformat()
            if existing is not None:
                if existing.generated:
                    return {"error": (
                        f"{rel} is a bridge-generated Hindsight note; it is not writable through this tool. "
                        "Edit it in Obsidian to record a user correction, or choose another path."
                    )}
                if mode == "create":
                    return {"error": (
                        f"note already exists: {rel}. Use mode 'append' to add to it or 'replace' to rewrite it."
                    )}
                fm_lines = self._frontmatter_lines_preserving(existing, today)
                if mode == "append":
                    body = existing.body.rstrip() + "\n\n" + body_in + "\n"
                else:
                    body = body_in + "\n"
                    if not any(_H1_RE.match(line) for line in body.splitlines()[:5]):
                        body = f"# {title_clean}\n\n{body}"
                created = False
                fm_origin = str(existing.frontmatter.get("origin") or "").strip().lower()
                origin = "agent" if fm_origin in ("hermes-agent", "agent") else "user"
            else:
                fm_lines = [
                    "---", f"title: {_yaml_scalar(title_clean)}", f"created: {today}", f"updated: {today}",
                    "origin: hermes-agent",
                ]
                if tags:
                    clean = [str(t).strip() for t in tags if str(t).strip()]
                    if clean:
                        fm_lines.append("tags: [" + ", ".join(_yaml_scalar(t) for t in clean) + "]")
                fm_lines.append("---")
                body = body_in + "\n"
                if not any(_H1_RE.match(line) for line in body.splitlines()[:5]):
                    body = f"# {title_clean}\n\n{body}"
                created = True
                origin = "agent"
            text = "\n".join(fm_lines) + "\n" + body.rstrip("\n") + "\n"
            size = len(text.encode("utf-8"))
            if size > self.max_note_bytes:
                # A note over the scanner limit would be invisible to recall/search and could
                # not be rewritten later; refuse it now instead of writing a note nobody reads.
                return {"error": (
                    f"note would be {size} bytes, above the {self.max_note_bytes} byte vault limit "
                    f"({MAX_NOTE_BYTES // 1024} KB default); split it into smaller notes"
                )}
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(prefix=".note-", suffix=".tmp", dir=str(target.parent))
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        handle.write(text)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(tmp_name, target)
                except BaseException:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
                    raise
            except OSError as exc:
                return {"error": f"write failed: {exc}"}
            with self._lock:
                self._cache.pop(rel, None)
        result: Dict[str, Any] = {
            "ok": True,
            "path": rel,
            "title": title_clean,
            "mode": mode,
            "created": created,
            "origin": origin,
            "bytes": len(text.encode("utf-8")),
            "note": f"{rel} saved. The vault <-> Hindsight bridge will ingest it into Hindsight on its next sync.",
        }
        if existing is not None and origin == "user" and mode in ("append", "replace"):
            result["warning"] = "this note was authored by the user, not by this tool; it was modified as requested"
        return result

    def _frontmatter_lines_preserving(self, note: Note, today: str) -> List[str]:
        """Keep the existing frontmatter lines, only refreshing/adding `updated:`."""
        root = self.vault_dir
        try:
            assert root is not None
            text = (root / note.path).read_text(encoding="utf-8", errors="replace")
        except Exception:
            text = ""
        m = _FM_RE.match(text.replace("\r\n", "\n")) if text else None
        lines = m.group(1).split("\n") if m else []
        if not lines:
            lines = [f"title: {_yaml_scalar(note.title)}", f"created: {note.updated or today}"]
        updated_done = False
        out: List[str] = []
        for line in lines:
            if re.match(r"^updated\s*:", line):
                out.append(f"updated: {today}")
                updated_done = True
            else:
                out.append(line)
        if not updated_done:
            out.append(f"updated: {today}")
        return ["---"] + out + ["---"]

    # -- status / standup -------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        root = self.vault_dir
        notes = self.scan(include_generated=True)
        authored = [n for n in notes if not n.generated]
        generated = [n for n in notes if n.generated]
        return {
            "vault_dir": str(root) if root else None,
            "notes": len(authored),
            "generated_notes": len(generated),
            "recall_notes": self.recall_notes,
            "recall_chars": self.recall_chars,
            "recall_min_ratio": self.recall_min_ratio,
            "recall_min_score": self.recall_min_score,
            "recall_min_coverage": self.recall_min_coverage,
            "write_folder": self.write_folder,
            "skipped_large": {
                "count": len(self._skipped_large),
                "paths": list(self._skipped_large[:10]),
            },
            "bridge": bridge_status(),
        }

    def standup(self) -> str:
        root = self.vault_dir
        if root is None:
            return "Vault not available (no vault directory found)."
        parts: List[str] = []
        ns_path = root / "brain" / "North Star.md"
        if ns_path.is_file():
            parts.append("## North Star\n" + ns_path.read_text(encoding="utf-8", errors="replace")[:1200])
        active_dir = root / "work" / "active"
        if active_dir.is_dir():
            names = sorted(p.stem for p in active_dir.glob("*.md"))
            if names:
                parts.append("## Active Work\n" + "\n".join(f"- {n}" for n in names))
        mem_path = root / "brain" / "Memories.md"
        if mem_path.is_file():
            parts.append("## Memories\n" + mem_path.read_text(encoding="utf-8", errors="replace")[:700])
        recent = [n for n in self.scan(include_generated=False) if n.recall_eligible]
        recent.sort(key=lambda n: n.mtime_ns, reverse=True)
        if recent:
            parts.append(
                "## Recently updated notes\n" + "\n".join(f"- {n.path} (updated {n.updated})" for n in recent[:6])
            )
        return "\n\n".join(parts) if parts else "Vault is empty."

    # -- reindex ----------------------------------------------------------------

    def reindex(self) -> Dict[str, Any]:
        """Refresh the local cache and the QMD index when qmd is installed (best effort)."""
        with self._lock:
            self._cache = {}
        notes = self.scan(include_generated=True)
        result: Dict[str, Any] = {"ok": True, "notes": len(notes), "vault_dir": str(self.vault_dir) if self.vault_dir else None}
        qmd = _find_qmd()
        if qmd and self.vault_dir is not None:
            try:
                proc = subprocess.run(
                    [qmd, "update"],
                    capture_output=True, text=True, timeout=60, cwd=str(self.vault_dir),
                )
                result["qmd_update"] = (proc.stdout or proc.stderr or "").strip()[:400]
                result["qmd_ok"] = proc.returncode == 0
            except Exception as exc:  # noqa: BLE001 - reindex is best effort
                result["qmd_error"] = str(exc)
        else:
            result["qmd"] = "not installed (search uses the in-process scanner; no index needed)"
        return result


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    s = str(value)
    if s == "" or s.strip() != s or any(c in s for c in ':#[]{}"\'' ) or s.lower() in ("true", "false", "null"):
        return json.dumps(s)
    return s


def _find_qmd() -> Optional[str]:
    explicit = os.environ.get("QMD_BIN", "").strip()
    if explicit and Path(explicit).is_file():
        return explicit
    found = shutil.which("qmd")
    if found:
        return found
    tools = Path("~/.hermes/tools").expanduser()
    if tools.is_dir():
        for cand in sorted(tools.glob("node-*/bin/qmd"), reverse=True):
            if cand.is_file():
                return str(cand)
    return None


# ── bridge helpers (shared with the provider) ───────────────────────────────


BRIDGE_STATE_DIR = Path(
    os.environ.get("VAULT_HINDSIGHT_STATE_DIR", "~/.hermes/state/vault-hindsight-bridge")
).expanduser()


def bridge_status() -> Dict[str, Any]:
    path = BRIDGE_STATE_DIR / "status.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"present": False}
    if not isinstance(data, dict):
        return {"present": False}
    last = data.get("last_sync") if isinstance(data.get("last_sync"), dict) else {}
    return {
        "present": True,
        "bank": data.get("bank"),
        "vault_dir": data.get("vault_dir"),
        "hindsight_healthy": data.get("hindsight_healthy"),
        "notes": data.get("notes"),
        "generated_files": (data.get("generated") or {}).get("files"),
        "corrections_total": (data.get("corrections") or {}).get("total"),
        "pending_deletes": data.get("pending_deletes"),
        "last_sync_finished": last.get("finished"),
        "last_sync_ok": last.get("ok"),
    }


def bridge_script_path() -> Optional[str]:
    candidates: List[Path] = []
    explicit = os.environ.get("OBSIDIAN_HINDSIGHT_BRIDGE_SCRIPT", "").strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    candidates.append(Path("~/.hermes/bin/vault_hindsight_bridge.py").expanduser())
    candidates.append(Path("~/hermes-ultimate-coding/tools/vault_hindsight_bridge.py").expanduser())
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def bridge_recently_synced(within_seconds: float) -> bool:
    st = bridge_status()
    finished = st.get("last_sync_finished")
    if not finished:
        return False
    try:
        when = _dt.datetime.fromisoformat(str(finished))
    except ValueError:
        return False
    now = _dt.datetime.now(when.tzinfo) if when.tzinfo else _dt.datetime.now()
    return (now - when).total_seconds() < max(0.0, within_seconds)


def spawn_bridge_sync(vault_dir: Optional[Path] = None, *, debounce_seconds: Optional[float] = None) -> bool:
    """Run one detached vault <-> Hindsight sync. Returns True when a process was spawned."""
    if not _env_flag("OBSIDIAN_HINDSIGHT_BRIDGE_SYNC", True):
        return False
    import sys as _sys

    script = bridge_script_path()
    if not script:
        logger.debug("vault bridge: script not found; skipping sync spawn")
        return False
    debounce = (
        _env_float("OBSIDIAN_HINDSIGHT_BRIDGE_DEBOUNCE", 20.0) if debounce_seconds is None else float(debounce_seconds)
    )
    if debounce > 0 and bridge_recently_synced(debounce):
        return False
    argv = [_sys.executable, script, "sync", "--quiet"]
    if vault_dir is not None:
        argv += ["--vault", str(vault_dir)]
    try:
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        logger.debug("vault bridge: detached sync spawned")
        return True
    except Exception as exc:  # noqa: BLE001 - never break a session boundary
        logger.debug("vault bridge: spawn failed: %s", exc)
        return False
