"""The path anchors point at real directories, so module moves cannot lose them."""

from pathlib import Path

from cmfgen_viewer import create_app
from cmfgen_viewer.core import locations


def test_anchors_point_at_the_checkout() -> None:
    checkout = Path(__file__).resolve().parents[1]
    assert locations.CHECKOUT_ROOT == checkout
    assert locations.PACKAGE_DIR == checkout / "cmfgen_viewer"
    for directory in (locations.TEMPLATES_DIR, locations.STATIC_DIR, locations.PACKAGED_TEMPLATE_ROOT, locations.DOCS_DIR):
        assert directory.is_dir(), directory


def test_app_uses_the_anchored_folders(tmp_path) -> None:
    app = create_app(basepath=str(tmp_path))
    assert Path(app.template_folder) == locations.TEMPLATES_DIR
    assert Path(app.static_folder) == locations.STATIC_DIR
