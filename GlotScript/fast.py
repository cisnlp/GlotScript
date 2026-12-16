"""
Script detection for many texts at once, with a lookup table from every Unicode code point to its script.

The table has one byte per code point (0x110000 entries, about 1.1 MB): every code point belongs to exactly one
script of SCRIPT_RANGES (178 scripts), and a code point outside every range is 'Zzzz', as in `sp`. Counting the
scripts of a batch is then a table lookup and one bincount, in numpy or, with `device=`, in torch on the GPU.

- `script_table()`: the table (numpy uint8) and the script names, in alphabetical order.
- `script_counts(texts)`: number of characters of each script per text, as a matrix (texts x scripts).
- `main_scripts(texts)`: the main script and its share for each text, as arrays.
- `sp_batch(texts)`: the same output as `sp` for each text, for a list of texts.

Characters are counted as in `sp`: whitespace (string.whitespace), ASCII punctuation and ASCII digits are left out
(each optional, as in `get_script_predictor`), and the share of a script is its count over the characters kept.
Needs numpy (`pip install GlotScript[fast]`); `device=` needs torch.
"""

import string
import typing as tp

from .ranges import SCRIPT_RANGES

SCRIPTS: tp.List[str] = sorted(SCRIPT_RANGES)  # column order of every matrix here; ties go to the first, as in sp
_INDEX = {s: i for i, s in enumerate(SCRIPTS)}
_TABLES: tp.Dict[tp.Any, tp.Any] = {}


def _np():
    try:
        import numpy
    except ImportError as e:  # pragma: no cover
        raise ImportError("GlotScript's batch functions need numpy: pip install 'GlotScript[fast]'") from e
    return numpy


def script_table():
    """The lookup table: a numpy uint8 array of 0x110000 entries, the index in SCRIPTS of each code point's script
    ('Zzzz' for code points outside every range). Returns (table, SCRIPTS). Built once, on first use."""
    np = _np()
    if "base" not in _TABLES:
        t = np.full(0x110000, _INDEX["Zzzz"], dtype=np.uint8)
        for script, ranges in SCRIPT_RANGES.items():
            i = _INDEX[script]
            for a, b in ranges:
                t[a:b + 1] = i
        _TABLES["base"] = t
    return _TABLES["base"], SCRIPTS


def _count_table(replace_punctuation: bool, replace_digits: bool):
    """int32 table for counting: the script index of each code point, and len(SCRIPTS) (an extra column, dropped
    at the end) for the characters sp does not count: string.whitespace always, ASCII punctuation and digits when
    asked."""
    np = _np()
    key = ("np", replace_punctuation, replace_digits)
    if key not in _TABLES:
        t = script_table()[0].astype(np.int32)
        skip = string.whitespace + (string.punctuation if replace_punctuation else "") + (
            string.digits if replace_digits else "")
        t[[ord(c) for c in skip]] = len(SCRIPTS)
        _TABLES[key] = t
    return _TABLES[key]


def _codepoints(texts: tp.Sequence[str]):
    """All code points of the texts in one array, and the length of each text in code points."""
    np = _np()
    lens = np.fromiter((len(t) for t in texts), dtype=np.int64, count=len(texts))
    cps = np.frombuffer("".join(texts).encode("utf-32-le", "surrogatepass"), dtype="<u4")
    return cps, lens


def script_counts(texts: tp.Sequence[str], replace_punctuation: bool = True, replace_digits: bool = True,
                  device: tp.Optional[str] = None, chunk: int = 2_000_000):
    """Number of characters of each script in each text: a (len(texts), len(SCRIPTS)) int64 matrix, columns in the
    order of SCRIPTS. Whitespace, and by default ASCII punctuation and digits, are not counted (as in `sp`).

    Texts are counted in groups of about `chunk` characters (memory: 4 bytes per character of a group). With device
    (e.g. "cuda:0"), the lookup and the counting run in torch on that device and a torch tensor on it is returned."""
    np = _np()
    table = _count_table(replace_punctuation, replace_digits)
    n, k = len(texts), len(SCRIPTS)
    K = k + 1  # + the column of characters that are not counted
    cps, lens = _codepoints(texts)
    ends = np.cumsum(lens)
    starts = ends - lens
    if device is not None:
        import torch
        tkey = ("torch", str(device), replace_punctuation, replace_digits)
        if tkey not in _TABLES:
            _TABLES[tkey] = torch.from_numpy(table).to(device)
        t = _TABLES[tkey]
        out = torch.zeros((n, K), dtype=torch.int64, device=device)
        cps_d = torch.from_numpy(cps.view(np.int32).copy()).to(device)  # code points < 2**31; copy: buffer is read-only
        lens_d = torch.from_numpy(lens).to(device)
    else:
        out = np.zeros((n, K), dtype=np.int64)
    d0 = 0
    while d0 < n:  # whole texts, about `chunk` characters at a time
        d1 = max(d0 + 1, int(np.searchsorted(ends, starts[d0] + chunk, "right")))
        a, b, m = int(starts[d0]), int(ends[d1 - 1]), d1 - d0
        if device is None:
            flat = np.take(table, cps[a:b])
            flat += np.repeat(np.arange(0, m * K, K, dtype=np.int32), lens[d0:d1])
            out[d0:d1] = np.bincount(flat, minlength=m * K).reshape(m, K)
        else:
            flat = t[cps_d[a:b].long()] + torch.repeat_interleave(
                torch.arange(0, m * K, K, dtype=torch.int32, device=device), lens_d[d0:d1], output_size=b - a)
            out[d0:d1] = torch.bincount(flat, minlength=m * K).reshape(m, K)
        d0 = d1
    return out[:, :k]


def main_scripts(texts: tp.Sequence[str], replace_punctuation: bool = True, replace_digits: bool = True,
                 device: tp.Optional[str] = None):
    """The main script of each text and its share, as arrays: (names, shares), names[i] is None for a text with no
    counted character (share 0). Same main script and share as `sp(text)[:2]` (ties: first script alphabetically)."""
    np = _np()
    c = script_counts(texts, replace_punctuation, replace_digits, device)
    if device is not None:
        c = c.cpu().numpy()
    total = c.sum(1)
    best = c.argmax(1)
    share = np.where(total > 0, c[np.arange(len(texts)), best] / np.maximum(total, 1), 0.0)
    names = np.array(SCRIPTS + [None], dtype=object)[np.where(total > 0, best, len(SCRIPTS))]
    return names, share


def sp_batch(texts: tp.Sequence[str], replace_punctuation: bool = True, replace_digits: bool = True,
             device: tp.Optional[str] = None) -> list:
    """`sp` for a list of texts: one (main script, share, {'details', 'tie', 'interval'}) per text, the same values
    as get_script_predictor(replace_punctuation, replace_digits)(text)."""
    np = _np()
    c = script_counts(texts, replace_punctuation, replace_digits, device)
    if device is not None:
        c = c.cpu().numpy()
    out = []
    rows, cols = np.nonzero(c)
    starts = np.searchsorted(rows, np.arange(len(texts) + 1))
    for i in range(len(texts)):
        js = cols[starts[i]:starts[i + 1]]
        if len(js) == 0:
            out.append((None, 0, {'details': None, 'tie': None, 'interval': None}))
            continue
        counts = [int(x) for x in c[i, js]]
        total = sum(counts)
        scores = [abs(x / total) for x in counts]  # alphabetical order, as in sp
        b = max(range(len(js)), key=lambda q: (scores[q], -q))  # first maximum
        order = sorted(range(len(js)), key=lambda q: -scores[q])  # stable: ties stay alphabetical
        details = {SCRIPTS[js[q]]: scores[q] for q in order}
        if len(js) > 1:
            interval = scores[b] - scores[order[1]]
            out.append((SCRIPTS[js[b]], scores[b], {'details': details, 'tie': interval == 0, 'interval': interval}))
        else:
            out.append((SCRIPTS[js[b]], scores[b], {'details': details, 'tie': False, 'interval': 1}))
    return out
