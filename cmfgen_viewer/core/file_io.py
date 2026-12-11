"""Atomic file writes and bounded tail reads shared by the runner and automatic convergence."""
import json
import os
from pathlib import Path
import tempfile

from .workflow_permissions import copy_readable, make_readable, readable_mode


def write_json_report(path, value):
    descriptor, temporary = tempfile.mkstemp(prefix=".report-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as handle:
            json.dump(value, handle, indent=2)
            handle.write("\n")
        make_readable(Path(temporary))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_tail(path, limit=1024*1024):
    if not path.is_file():
        return ""
    with path.open("rb") as handle:
        handle.seek(max(0, path.stat().st_size - limit))
        return handle.read(limit).decode(errors="replace")


def write_control_file(path, contents, mode=0o644):
    descriptor, temporary = tempfile.mkstemp(prefix=".runner-control-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, readable_mode(mode))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def publish_product(source, destination):
    descriptor, temporary = tempfile.mkstemp(prefix=".runner-product-", dir=destination.parent)
    os.close(descriptor)
    try:
        copy_readable(source, temporary)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
