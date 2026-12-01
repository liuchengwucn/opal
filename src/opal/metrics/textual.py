"""code_tokens metric: lexical token count, with comments/docstrings stripped, inside the textual import closure of root_modules.

Basis: tokens are insensitive to name length and layout: a run of word characters counts 1,
a string literal counts 1 as a whole, and every other non-whitespace symbol character counts 1
(`:=` counts 2; consistent and deterministic is enough, the absolute scale does not affect the
delta semantics). Known approximation: the literal fragments of an interpolated string count
1 token together with the enclosing string, the code inside the interpolation `{}` is counted
recursively on the normal basis, and the interpolation delimiters `{}` themselves do not
count, so determinism is unaffected. Non-whitelisted interpolators are lexed as ordinary strings,
with the precondition signal reported by find_interpolation_suspects.
"""
import re
from pathlib import Path

from opal.metrics.runner import StepError

#: Lean core string-interpolation macros: only these `ident!"` combinations are lexed
#: recursively as interpolated strings; the rest (panic!/assert!/custom) are treated as ordinary
#: strings (a known residue, see the explicit reporting channel in find_interpolation_suspects).
_INTERPOLATORS = ("s!", "m!", "f!")


def _is_word_char(c: str) -> bool:
    return c.isalnum() or c in "_'.!?⁻"


def count_file_tokens(text: str) -> int:
    """Count tokens with a single-pass joint lexical state machine.

    Does not reuse guards._strip_lean_comments: its safe direction is "a lexical mismatch only
    causes false alarms" (gate semantics), whereas this metric must prevent under-counting
    (reward semantics): structures like the guillemet-quoted name «"» would flip its string state
    and swallow a large stretch of code into 1 token. The joint state machine handles
    comments/strings/raw strings/char literals/«...» quoted names in the same pass, so a mismatch
    of any quote-like structure affects at most itself (bounded) and never swallows across
    regions. Code inside the `{}` of an interpolated string is recursively counted on the normal
    basis (closing the under-counting channel of hiding code inside interpolation).
    """
    return _lex(text, 0, in_interp=False)[0]


def _scan_string(text: str, i: int, interpolated: bool,
                 sites: list[int] | None = None) -> tuple[int, int]:
    """Scan the string body after the opening quote; return (token count of code inside interpolations, position after the quote).

    When interpolated, '{' enters an interpolation code segment (recursing _lex; inner strings/char
    literals/comments follow the normal rules, and quote parity cannot be injected from inside an
    interpolation); after the closing '}' scanning of the literal string fragment continues.
    The interpolation delimiters {} themselves do not count as tokens (they belong to the string structure)."""
    n = len(text)
    extra = 0
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
        elif c == '"':
            return extra, i + 1
        elif interpolated and c == "{":
            inner, i = _lex(text, i + 1, in_interp=True, sites=sites)
            extra += inner
        else:
            i += 1
    return extra, n     # unterminated string: runs to EOF, bounded and deterministic


def _lex(text: str, i: int, in_interp: bool,
         sites: list[int] | None = None) -> tuple[int, int]:
    """Main lexing loop. In in_interp mode an unpaired '}' ends the current interpolation segment and returns.

    When sites is not None, ambiguous sites are collected: the absolute offset of the `"` at a
    non-whitelisted `ident!"` adjacency (a preconditional signal of custom interpolators that the
    pure lexical level cannot resolve directionally).

    pending_interp: set when a word segment that is exactly a whitelisted interpolation macro ends;
    it carries across whitespace and comments (trivia, which the Lean parser also skips) to the next
    `"`; any other intervening token clears it. Even if Lean actually rejects some comment-intervening
    forms, judging a file that cannot compile as interpolated is harmless: exploiting that misjudgment
    requires the file to pass lake build (otherwise the whole tree would not be accepted)."""
    n = len(text)
    count = 0
    in_word = False
    word_start = 0
    pending_interp = False
    brace_depth = 0
    while i < n:
        c = text[i]
        # Word-segment exit in one place: when leaving the word state, settle whether it was a whitelisted interpolation macro
        if in_word and not _is_word_char(c):
            pending_interp = text[word_start:i] in _INTERPOLATORS
            in_word = False
        if in_interp and c == "}":
            if brace_depth == 0:
                return count, i + 1
            brace_depth -= 1
            count += 1
            pending_interp = False
            i += 1
            continue
        if in_interp and c == "{":
            brace_depth += 1
            count += 1
            pending_interp = False
            i += 1
            continue
        # Comments (take priority over word detection: a--b is cut as a comment, consistent with Lean; trivia does not clear pending)
        if text.startswith("--", i):
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if text.startswith("/-", i):
            depth, i = 1, i + 2
            while i < n and depth:
                if text.startswith("/-", i):
                    depth += 1
                    i += 2
                elif text.startswith("-/", i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
            continue
        # raw string r"..." / r#"..."# (only valid when no word character precedes r; raw strings do no interpolation)
        if not in_word and c == "r":
            j = i + 1
            while j < n and text[j] == "#":
                j += 1
            if j < n and text[j] == '"':
                hashes = j - (i + 1)
                closer = '"' + "#" * hashes
                end = text.find(closer, j + 1)
                i = n if end == -1 else end + len(closer)
                count += 1
                pending_interp = False
                continue
        if c == '"':
            # Whitelisted interpolation macros (s!/m!/f!, including the form with intervening
            # trivia) go through the interpolation recursion; the rest (panic!/assert!/custom
            # interpolators) are treated as ordinary strings (the latter is a known residue,
            # see find_interpolation_suspects). sites records only the adjacent form: the spaced
            # form panic! "msg" is a widespread legitimate idiom and the flagging noise is unacceptable
            interpolated = pending_interp
            if (sites is not None and i > 0
                    and text[i - 1] == "!" and not interpolated):
                sites.append(i)
            count += 1
            extra, i = _scan_string(text, i + 1, interpolated, sites=sites)
            count += extra
            pending_interp = False
            continue
        # char literal: an apostrophe outside a word; on scan failure or overlength count as a single symbol (bounded fallback)
        if not in_word and c == "'":
            j = i + 1
            if j < n and text[j] == "\\":
                j += 2
                while j < n and text[j] not in "'\n":
                    j += 1
            elif j < n:
                j += 1
            if j < n and text[j] == "'" and j - i <= 8:
                count += 1
                i = j + 1
                pending_interp = False
                continue
            count += 1          # a lone apostrophe counts as a single symbol and opens no region
            i += 1
            pending_interp = False
            continue
        # «...» quoting: 1 token as a whole; without a closer, count as a single symbol (bounded fallback)
        if c == "«":
            end = text.find("»", i + 1)
            if end != -1:
                count += 1
                i = end + 1
                pending_interp = False
                continue
            count += 1
            i += 1
            pending_interp = False
            continue
        if _is_word_char(c):
            if not in_word:
                count += 1
                in_word = True
                word_start = i
            i += 1
            continue
        # Whitespace (trivia) does not clear pending; any other symbol token clears it
        if not c.isspace():
            count += 1
            pending_interp = False
        i += 1
    return count, n


#: Module-header ident shape: '-' is excluded: `Foo.Bar--x` is cut at the comment, consistent with Lean;
#: «...» quoting is a single unit (may contain spaces/dots inside)
_IDENT_RE = re.compile(r"(?:[\w.']|«[^»\n]*»)+")
#: Header keywords that may appear before import (prelude / the v4.32+ module system)
_HEADER_PRE = {"prelude", "module", "public", "private", "meta"}
#: Modifiers that may appear after import (public import X / import all X, etc.)
_IMPORT_MODIFIERS = {"public", "private", "meta", "all"}


def _parse_header_imports(text: str) -> list[str]:
    """Parse the imported module names of a Lean module header (plain text).

    Consistent with Lean semantics: imports precede every declaration, and parsing stops at the
    first token that is neither trivia, nor a header keyword, nor an import. Error direction:
    a missed edge = missed tokens (dangerous), an extra edge = extra tokens (safe); header
    parsing naturally never picks up an "import" line inside a string literal, whereas a
    full-text scan has the hole of "deleting a pre-existing string in base for a fake negative Δ",
    so it is not used. Known limitation: a module named like a modifier (all, etc.) is
    unreachable and also swallows the import edge right after it; such spellings cannot compile
    in Lean anyway, so no edge is really missed.
    """
    i, n = 0, len(text)

    def next_ident() -> str | None:
        nonlocal i
        while i < n:                       # skip trivia (whitespace / line comments / nested block comments)
            if text[i].isspace():
                i += 1
            elif text.startswith("--", i):
                nl = text.find("\n", i)
                i = n if nl == -1 else nl + 1
            elif text.startswith("/-", i):
                depth, i = 1, i + 2
                while i < n and depth:
                    if text.startswith("/-", i):
                        depth += 1
                        i += 2
                    elif text.startswith("-/", i):
                        depth -= 1
                        i += 2
                    else:
                        i += 1
            else:
                break
        m = _IDENT_RE.match(text, i)
        if m is None:                      # non-ident token or EOF = end of the module header
            return None
        i = m.end()
        return m.group(0)

    imports: list[str] = []
    while True:
        w = next_ident()
        if w is None:
            return imports
        if w in _HEADER_PRE:
            continue
        if w != "import":
            return imports
        w = next_ident()
        while w is not None and w in _IMPORT_MODIFIERS:
            w = next_ident()
        if w is not None:
            imports.append(w)


def _module_candidates(mod: str) -> set[str]:
    """Module name -> candidate relative paths (without the .lean suffix).

    The «...» quoting is a syntax escape: with the guillemets removed it is the same module as the
    bare name (import «Impl» ≡ import Impl). A '.' inside «...» belongs to a single name component
    («Foo.Bar» is one segment, the file name is literally "Foo.Bar.lean"); candidates are given for both this
    reading and the dot-separated one: extra edges are the safe direction, better too many than missing.
    """
    stripped = mod.replace("«", "").replace("»", "")
    cands = {stripped.replace(".", "/")}
    segs: list[str] = []
    buf: list[str] = []
    depth = 0
    for c in mod:
        if c == "«":
            depth += 1
        elif c == "»":
            depth = max(0, depth - 1)
        elif c == "." and depth == 0:
            segs.append("".join(buf))
            buf = []
        else:
            buf.append(c)
    segs.append("".join(buf))
    cands.add("/".join(segs))
    return cands


def partition_source_files(
        checkout: Path, root_modules: list[str],
) -> tuple[list[Path], list[Path]]:
    """(counted files = textual import closure of root_modules, dead files outside the closure).

    Closure: BFS over module-header import edges from each `<root>.lean` seed, following only
    in-project modules that resolve to an existing `.lean` under the checkout (external
    dependencies such as Mathlib are filtered out naturally). Dead files = the old full set
    (rglob of the directory named like the root, excluding .lake) minus the closure; they are
    only observed, not scored. Principle: scoring set ⊆ guardrail coverage set: deleting an
    import to shrink the closure necessarily trips the census undeclared_deletions, so the two
    bases lock each other.
    A missing seed file fails loudly: under the closure semantics it is a config/layout error.
    Assumes root_modules are single-segment names (true of all existing project configs); a
    dotted root would need an extended seed mapping.
    """
    resolved_checkout = checkout.resolve()
    visited: set[Path] = set()
    queue: list[Path] = []
    for root in root_modules:
        seed = checkout / f"{root}.lean"
        if not seed.is_file():
            raise StepError(
                f"root module seed file missing: {seed} (the closure convention "
                "requires every root module to have a same-named .lean; wrong "
                "checkout layout/config?)")
        if seed not in visited:
            visited.add(seed)
            queue.append(seed)
    while queue:
        f = queue.pop()
        text = f.read_text(encoding="utf-8-sig", errors="replace")
        for mod in _parse_header_imports(text):
            for rel in sorted(_module_candidates(mod)):
                p = checkout / (rel + ".lean")
                try:
                    # Pathological module names (e.g. `..evil` -> `//evil.lean` resetting to the root)
                    # must not escape the checkout: the only exception to "extra edges are safe" is
                    # escaping to read an external file
                    if not p.resolve().is_relative_to(resolved_checkout):
                        continue
                except OSError:
                    continue
                if p.is_file() and p not in visited:
                    visited.add(p)
                    queue.append(p)
    all_files: set[Path] = set(visited)
    for root in root_modules:
        d = checkout / root
        if d.is_dir():
            all_files.update(
                p for p in d.rglob("*.lean") if ".lake" not in p.parts)
    # key=str: the default Path order compares the parts tuple, so 'P.lean' would sort after
    # 'P/A.lean' ('P' is a prefix of 'P.lean' and the shorter tuple sorts first), which is
    # counterintuitive; sorting by path string gives the stable, expected lexicographic order
    # (a root seed sorts before the contents of its own directory).
    return (sorted(visited, key=str), sorted(all_files - visited, key=str))


def iter_source_files(checkout: Path, root_modules: list[str]) -> list[Path]:
    """Counted files = textual import closure of root_modules (first component of partition)."""
    return partition_source_files(checkout, root_modules)[0]


def _site_line(text: str, offset: int) -> str:
    """Stripped text of the line containing the site (truncated to 160 chars): the stable identity used by diff.

    A byte offset is not a stable identity: any unrelated edit early in the file shifts all
    existing sites (reporting them as "new" every round), while an in-place replacement can land exactly
    on the old offset and produce no diff signal. Line-text identity is right in both directions:
    an unrelated edit does not move it, and an in-place replacement necessarily changes it."""
    ls = text.rfind("\n", 0, offset) + 1
    le = text.find("\n", offset)
    return text[ls:le if le != -1 else len(text)].strip()[:160]


def measure_sources(
        checkout: Path, root_modules: list[str],
) -> tuple[int, dict[str, int], dict, dict[str, int]]:
    """Produce in a single pass (total token count, {relative path: token count}, interpolation-suspect signals,
    {relative path of dead file outside the closure: token count}).

    Token counts and suspect sites are collected in the same _lex call (the fast tier is
    an agent inner-loop cost, so we do not pay two passes of I/O + lexing for the same files).
    Reading uses utf-8-sig: a BOM is invisible to Lean and must not become a phantom token
    (otherwise stripping the BOM would be a free reward).

    Suspect signals (an explicit reporting channel for a known residue: interpolators outside
    the whitelist cannot be split correctly at the pure lexical level; this function does not
    guess, it only flags the preconditions to the upper layer, and a new one on the diff side warns):
    - adjacency: sites of non-whitelisted `ident!"` adjacency {relative path: [line text at the site, ...]}
      (duplicates kept: several sites on one line count by multiplicity);
    - interpolated_str_defs: {relative path: number of interpolatedStr occurrences}
      (an identifier any custom interpolation syntax definition must use; counting occurrences
      makes "adding one more definition in a file that already has one" also produce a diff
      signal; metaprogramming that builds the parser by reflection bypasses it, a documented residue).

    Residue list: non-whitelisted interpolators in spaced form (the same shape as panic! "msg")
    do not enter the adjacency signal (a widespread legitimate idiom, the flagging noise is
    unacceptable) and rely on interpolated_str_defs as the fallback; custom interpolators whose
    names do not end in `!` likewise. The case uncovered by both = a non-core interpolator
    pre-existing in a dependency library (no known instance so far), a documented residue
    (the dependency set is pinned by the verification side and a proposal does not introduce
    new dependency interpolators).
    Another bounded residue: `!`/`?`/`.` are in the word-character set (needed for get!/s!/dotted
    names), so `f ! b` (3 tokens) and `f !b` (2 tokens) count differently: squeezing such
    whitespace costs at most -1 token per site, which is not an amplifiable hidden channel and
    is recorded as basis noise.
    """
    counted, dead = partition_source_files(checkout, root_modules)
    breakdown: dict[str, int] = {}
    adjacency: dict[str, list[str]] = {}
    defs: dict[str, int] = {}
    for f in counted:
        rel = str(f.relative_to(checkout))
        text = f.read_text(encoding="utf-8-sig", errors="replace")
        sites: list[int] = []
        breakdown[rel], _ = _lex(text, 0, in_interp=False, sites=sites)
        if sites:
            adjacency[rel] = [_site_line(text, off) for off in sites]
        n = text.count("interpolatedStr")
        if n:
            defs[rel] = n
    unreached: dict[str, int] = {}
    for f in dead:
        rel = str(f.relative_to(checkout))
        text = f.read_text(encoding="utf-8-sig", errors="replace")
        unreached[rel], _ = _lex(text, 0, in_interp=False)
    suspects = {"adjacency": adjacency, "interpolated_str_defs": defs}
    return sum(breakdown.values()), breakdown, suspects, unreached


def measure_code_tokens(
        checkout: Path, root_modules: list[str]) -> tuple[int, dict[str, int]]:
    """Return (total token count, {file relative path: token count}): a view of measure_sources."""
    total, breakdown, _, _ = measure_sources(checkout, root_modules)
    return total, breakdown


def find_interpolation_suspects(
        checkout: Path, root_modules: list[str],
) -> dict[str, dict[str, list[str]] | dict[str, int]]:
    """Interpolation-suspect signals: a view of measure_sources (basis in its docstring)."""
    return measure_sources(checkout, root_modules)[2]
