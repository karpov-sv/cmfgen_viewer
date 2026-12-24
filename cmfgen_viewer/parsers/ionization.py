"""Depth-dependent ion fractions from CMFGEN's ASCII RITE_ASC blocks."""
from functools import lru_cache
import re

import numpy as np


_ROMAN = 'I II III IV V VI VII VIII IX X XI XII XIII XIV XV XVI XVII XVIII XIX XX XXI'.split()
_EMBEDDED = {'H': 'hydrogen_density', 'He': 'helium_density'}
_BLOCK = re.compile(r'Number of (\w+) levels:\s*(\d+)')


def _values(text, count):
    # Fortran E16.7 omits E for three-digit exponents.
    text = re.sub(r'(?<=\d)([+-]\d{3})\b', r'E\1', text.replace('D', 'E'))
    values = np.asarray(text.split(), dtype=float)
    if values.size != count or not np.isfinite(values).all() or np.any(values < 0):
        raise ValueError('Invalid population vector')
    return values


@lru_cache(maxsize=128)
def _read(path, nd, completion, signature):
    lines = path.read_text(encoding='ascii').split('\n', 4)
    if len(lines) != 5 or lines[2].split() != ['ND:', str(nd)] or '/He abundance:' not in lines[3]:
        return None
    if completion and lines[1].partition(':')[2].strip() != completion:
        return None
    blocks = _BLOCK.split(lines[4])
    if len(blocks) == 1:
        return None
    total = _values(blocks[0], nd)
    records = []
    for name, count, block in zip(blocks[1::3], blocks[2::3], blocks[3::3]):
        n = int(count)
        if not n:
            continue
        header, _, body = block.strip().partition('\n')
        if 'Oscillator date:' not in header:
            return None
        records.append((name, n, body))
    return _fractions(total, records)


def _fractions(total, records):
    nd = len(total)
    populations, labels = [], []
    last_stage = 0
    element = None
    for name, n, body in records:
        ion = re.fullmatch(r'([A-Z][a-z]?)(2|[IVX]+|X?SIX|X?SEV)', name)
        if not ion:
            return None
        symbol, stage = ion.groups()
        symbol = {'Sk': 'Si', 'Nk': 'Ni', 'Tk': 'Ti'}.get(symbol, symbol)
        stage = stage.replace('2', 'II').replace('SIX', 'VI').replace('SEV', 'VII')
        number = _ROMAN.index(stage) + 1
        if number <= last_stage or (element and element != symbol):
            return None
        element, last_stage = symbol, number
        labels.append(f'{symbol} {stage}')
        values = _values(body, nd*(n+1))
        populations.append(values[:-nd].reshape(nd, n).sum(axis=1))
        # Each trailing DXzV repeats the next ground population. Include it
        # only for the terminal ion, which has no explicit levels of its own.
        terminal = values[-nd:]
    if not labels or last_stage >= len(_ROMAN) or np.any(total <= 0):
        return None
    labels.append(f'{element} {_ROMAN[last_stage]}')
    populations.append(terminal)
    summed = np.sum(populations, axis=0)
    if not np.allclose(summed, total, rtol=1e-4, atol=0):
        return None
    return element, labels, populations / summed


def _embedded(path, depth, vectors, result):
    """Use the self-contained H and He blocks in RVTJ if POP files are absent."""
    if not any(k not in result and name in vectors for k, name in _EMBEDDED.items()):
        return
    text = path.read_text(encoding='ascii')
    parts = re.split(r'(?m)^ *(HI|HeI|He2) populations *$', text)
    for symbol, density in _EMBEDDED.items():
        if symbol in result or density not in vectors:
            continue
        total = np.asarray(vectors[density]['values'])
        if total.size != len(depth):
            continue
        records = []
        for name, body in zip(parts[1::2], parts[2::2]):
            if ('H' if name == 'HI' else 'He') != symbol:
                continue
            block = re.fullmatch(
                r'\s*Number of (?:Hydrogen|Helium II?) levels:\s*(\d+)\s*'
                r'\w+ oscillator date:[^\n]*\n(.*?)\n *D\w+ population *\n(.*)',
                body, flags=re.DOTALL)
            if block:
                records.append((name, int(block[1]), block[2] + ' ' + block[3]))
        try:
            data = _fractions(total, records)
        except ValueError:
            continue
        if data:
            _, labels, fractions = data
            result[symbol] = dict(labels=labels, fractions=fractions[:, depth-1].tolist())


def ionization_profiles(model, depth, completion, vectors):
    result = {}
    for path in sorted(model.glob('POP*')):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
            data = _read(path, len(depth), completion, (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
            if data:
                symbol, labels, fractions = data
                result[symbol] = dict(labels=labels, fractions=fractions[:, depth-1].tolist())
        except (ValueError, OSError):
            continue
    try:
        _embedded(model / 'RVTJ', depth, vectors, result)
    except (OSError, UnicodeError):
        pass
    return result
