"""Viewer blueprint assembly.

Route implementations are grouped by concern in sibling route modules.
Importing them registers every route on the shared viewer blueprint.
"""

# Route modules register handlers on the shared blueprint as import side effects.
from . import atmosphere_comparison as _atmosphere_comparison  # noqa: E402,F401
from . import atmosphere_views as _atmosphere_views  # noqa: E402,F401
from . import browser_views as _browser_views  # noqa: E402,F401
from . import grid_views as _grid_views  # noqa: E402,F401
from . import model_history_views as _model_history_views  # noqa: E402,F401
from . import model_editor_views as _model_editor_views  # noqa: E402,F401
from . import structure_update_views as _structure_update_views  # noqa: E402,F401
from . import model_run_workflow_views as _model_run_workflow_views  # noqa: E402,F401
from . import model_runtime_views as _model_runtime_views  # noqa: E402,F401
from . import model_views as _model_views  # noqa: E402,F401
from . import model_workflow_views as _model_workflow_views  # noqa: E402,F401
from . import model_write_views as _model_write_views  # noqa: E402,F401
from . import workflow_plan_views as _workflow_plan_views  # noqa: E402,F401
from . import spectrum_views as _spectrum_views  # noqa: E402,F401
from . import system_views as _system_views  # noqa: E402,F401
from . import live_event_views as _live_event_views  # noqa: E402,F401
from . import runner_job_views as _runner_job_views  # noqa: E402,F401
from . import task_views as _task_views  # noqa: E402,F401
from .view_common import bp

__all__ = ["bp"]
