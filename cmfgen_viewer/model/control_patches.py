"""Three-way, value-only patches for temporary runner controls."""

import os

from .control_files import control_occurrences
from ..core.errors import ModelWorkflowError, RunnerError


def _value(rows, key):
    matches = rows.get(key, [])
    return matches[0]['value'] if len(matches) == 1 else None


def patch_control_text(text, values, *, key_spellings=None):
    rows = control_occurrences(text)
    lines = text.splitlines(keepends=True)
    for key, value in values.items():
        matches = rows.get(key, [])
        if matches:
            row = matches[0]
            i = row['line_index']
            if value is not None:
                spelling = (key_spellings or {}).get(key)
                if spelling is not None:
                    # Replace the later key span first: original value offsets
                    # remain valid even when the native spelling has a new length.
                    lines[i] = lines[i][:row['key_start']] + spelling + lines[i][row['key_end']:]
                lines[i] = lines[i][:row['value_start']] + value + lines[i][row['value_end']:]
            else:
                # A comment added to a temporary, newly inserted row is still an edit.
                comment_start = lines[i].find('!', row['value_end'])
                lines[i] = lines[i][comment_start:] if comment_start >= 0 else ''
        elif value is not None:
            if lines and not lines[-1].endswith(('\n', '\r')):
                lines[-1] += '\n'
            ending = '\r\n' if '\r\n' in text else '\n'
            spelling = (key_spellings or {}).get(key, key)
            lines.append(f'{value:<13} [{spelling}]{ending}')
    return ''.join(lines)


class TemporaryControl:
    """Track owned values separately from unrelated edits carried across passes."""

    def __init__(self, path, writer):
        self.path = path
        self.writer = writer
        self.original = path.read_bytes() if path.exists() else None
        self.info = path.stat() if self.original is not None else None
        self.effective = self.original
        self.owned = set()
        self.external_edits = False

    def _read(self):
        if self.path.is_symlink() or (self.path.exists() and
                (not self.path.is_file() or self.path.stat().st_nlink != 1)):
            raise RunnerError(f'Refusing unsafe temporary control: {self.path}')
        return self.path.read_bytes() if self.path.exists() else None

    def apply(self, values, *, seed=None, key_spellings=None):
        current = self._read()
        rows = control_occurrences((current or b'').decode('utf-8'))
        expected = control_occurrences((self.effective or b'').decode('utf-8'))
        # Check previous overrides even when this pass does not touch them.
        conflicts = [key for key in self.owned | values.keys()
                     if len(rows.get(key, [])) > 1 or
                     _value(rows, key) != _value(expected, key)]
        if current is None and self.effective is not None:
            raise RunnerError(f'{self.path.name} was removed during execution; preserving removal')
        if conflicts:
            raise RunnerError(f'{self.path.name}: temporary control conflict in ' +
                              ', '.join(f'[{key}]' for key in sorted(conflicts)) +
                              '; preserving external edits')
        self.external_edits |= current != self.effective
        text = (current if current is not None else seed or b'').decode('utf-8')
        rendered = patch_control_text(text, values, key_spellings=key_spellings).encode('utf-8')
        self.writer(self.path, rendered, self.info.st_mode if self.info else 0o644)
        self.effective = rendered
        self.owned.update(values)
        return rendered

    def restore(self):
        if not self.owned:
            return []
        current = self._read()
        if current is None:
            return [f'{self.path.name} was removed during execution; preserving removal']
        if current == self.effective and not self.external_edits:
            if self.original is None:
                self.path.unlink()
            else:
                self.writer(self.path, self.original, self.info.st_mode)
                os.utime(self.path, ns=(self.info.st_atime_ns, self.info.st_mtime_ns))
            return []
        text = current.decode('utf-8')
        rows = control_occurrences(text)
        expected = control_occurrences(self.effective.decode('utf-8'))
        original = control_occurrences((self.original or b'').decode('utf-8'))
        conflicts, values = [], {}
        for key in sorted(self.owned):
            # A temporarily removed control is unchanged while it stays absent.
            if len(rows.get(key, [])) > 1 or _value(rows, key) != _value(expected, key):
                conflicts.append(f'{self.path.name}: [{key}] changed during execution; preserving external edit')
            else:
                values[key] = _value(original, key)
        restored = patch_control_text(text, values).encode('utf-8')
        if restored != current:
            self.writer(self.path, restored, self.path.stat().st_mode)
        return conflicts


class TemporaryInput:
    """Install exact reviewed input bytes and preserve edits on restoration."""

    def __init__(self, path, writer):
        self.path = path
        self.writer = writer
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise RunnerError(f'Refusing unsafe temporary input: {path}')
        self.original = path.read_bytes() if path.exists() else None
        self.info = path.stat() if self.original is not None else None
        self.effective = None

    def install(self, data):
        if self.path.is_symlink() or (self.path.exists() and self.path.stat().st_nlink != 1):
            raise RunnerError(f'Temporary input changed before installation: {self.path}')
        current = self.path.read_bytes() if self.path.exists() else None
        if current != self.original:
            raise RunnerError(f'Temporary input edited before installation: {self.path}')
        self.effective = data  # Also restore after a writer fails following replacement.
        self.writer(self.path, data, self.info.st_mode if self.info else 0o644)

    def restore(self):
        if self.effective is None:
            return []
        if (self.path.is_symlink() or not self.path.is_file() or self.path.stat().st_nlink != 1
                or self.path.read_bytes() != self.effective):
            return [f'{self.path.name}: preserving external edit to temporary LTE structure input']
        if self.original is None:
            self.path.unlink()
        else:
            self.writer(self.path, self.original, self.info.st_mode)
            os.utime(self.path, ns=(self.info.st_atime_ns, self.info.st_mtime_ns))
        return []


def updated_control_contents(
    contents: str,
    filename: str,
    values: dict[str, str],
    *,
    definitions_by_file: dict[str, tuple[dict[str, str], ...]],
    marker_label: str,
) -> str:
    occurrences = control_occurrences(contents)
    definitions = definitions_by_file[filename]
    for definition in definitions:
        key = definition["key"]
        if len(occurrences.get(key, [])) > 1:
            raise ModelWorkflowError(f"[{key}] occurs more than once; resolve it in the text editor.")

    lines = contents.splitlines(keepends=True)
    for definition in definitions:
        key = definition["key"]
        matches = occurrences.get(key, [])
        if matches:
            occurrence = matches[0]
            index = int(occurrence["line_index"])
            line = lines[index]
            lines[index] = (
                line[: int(occurrence["value_start"])]
                + values[key]
                + line[int(occurrence["value_end"]):]
            )
    updated = "".join(lines)
    missing = [definition for definition in definitions if not occurrences.get(definition["key"], [])]
    if missing:
        if updated and not updated.endswith(("\n", "\r")):
            updated += "\n"
        if updated and updated.strip():
            updated += f"! Added by CMFGEN Viewer {marker_label}\n"
        for definition in missing:
            key = definition["key"]
            updated += f"{values[key]:<12} [{key}] ! {definition['comment']}\n"
    return updated
