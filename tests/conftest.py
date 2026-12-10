from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def pending_notices():
    """Read action notices without consuming the next HTML page's flashes."""
    def read(client):
        with client.session_transaction() as session:
            return "\n".join(str(message) for _, message in session.get("_flashes", []))
    return read


@pytest.fixture(autouse=True)
def _stub_host_process_scan(request, monkeypatch):
    """Skip the host-wide process walk in model activity guards where marked.

    Runner integration tests reach the scan only as the "is the model idle?" guard
    between native batches, so a real scan always finds nothing while costing tens
    of milliseconds per call. Tests marked ``real_process_scan`` keep the real walk
    so a runner that ever blocks on its own child process is still caught.
    """
    if request.node.get_closest_marker("stub_process_scan") and not request.node.get_closest_marker("real_process_scan"):
        from cmfgen_viewer.model import activity as model_activity
        monkeypatch.setattr(model_activity, "scan_model_processes", lambda *args, **kwargs: ([], []))
