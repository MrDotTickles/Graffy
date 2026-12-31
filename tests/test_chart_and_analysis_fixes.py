"""Regression tests: multi-panel layouts, function plots, moving average, fixed-intercept bands, hidden ticks."""
import numpy as np
import pytest
from PyQt6.QtWidgets import QInputDialog, QMessageBox
from scipy import stats

from omnigraph.analysis.fitting import CurveFitter
from omnigraph.analysis.smoothing import SignalProcessor
from omnigraph.ui.main_window import MainWindow


@pytest.fixture
def window(monkeypatch):
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: errors.append(a[2]))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: errors.append(a[2]))
    w = MainWindow()
    monkeypatch.setattr(w, "_confirm_pending_changes", lambda *a: True)
    w.errors = errors
    yield w
    w.deleteLater()


def open_sample(w, name):
    w.load_sample(name)
    book, sheet = next((b, s) for b in w.project.workbooks for s in b.sheets
                       if any(v is not None for c in s.columns for v in c.data))
    w._on_explorer_item_activated("sheet", sheet.name, book.name)


@pytest.mark.parametrize("sample", ["spectroscopy", "kinetics", "dose_response", "dual_axis", "waterfall", "bio_stats"])
@pytest.mark.parametrize("layout,panels", [("grid_1x2", 2), ("grid_2x1", 2), ("grid_2x2", 4)])
def test_multipanel_figure_is_created(window, sample, layout, panels):
    open_sample(window, sample)
    before = len(window.project.graphs)
    window.create_multipanel_figure(layout)
    assert window.errors == []
    assert len(window.project.graphs) == before + 1
    graph = window.project.graphs[-1]
    assert {c.layer_index for c in graph.curves} == set(range(panels))
    assert graph.y_title and graph.x_title and graph.y_bottom_title != "Bottom Y"
    axes = window.get_active_graph_widget().canvas_widget.plot_manager.axes
    assert len(axes) == panels
    assert all(ax.lines or ax.collections or ax.containers for ax in axes)


@pytest.mark.parametrize("text,expected", [
    ("sin(x) * exp(-0.1 * x)", lambda x: np.sin(x) * np.exp(-0.1 * x)),
    ("exp(x/10)", lambda x: np.exp(x / 10)),
    ("x^2 + max(x)", lambda x: x ** 2 + np.max(x)),
    ("exp2(x/5)", lambda x: 2 ** (x / 5)),
])
def test_function_plot(window, monkeypatch, text, expected):
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (text, True))
    window.create_function_plot()
    assert window.errors == []
    x, y = (np.array(c.data, dtype=float) for c in window.project.workbooks[0].sheets[-1].columns)
    assert len(x) == 201
    assert np.allclose(y, expected(x))
    assert window.project.graphs[-1].plot_type == "line"


def test_function_plot_error_leaves_no_empty_sheet(window, monkeypatch):
    before = len(window.project.workbooks[0].sheets), len(window.project.graphs)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("sin(x", True))
    window.create_function_plot()
    assert len(window.errors) == 1
    assert (len(window.project.workbooks[0].sheets), len(window.project.graphs)) == before


@pytest.mark.parametrize("n,w", [(20, 5), (20, 4), (7, 7), (6, 9), (2, 5)])
def test_moving_average_keeps_a_flat_line_flat(n, w):
    assert np.allclose(SignalProcessor.moving_average(np.full(n, 10.0), w), 10.0)


def test_moving_average_middle_is_unchanged():
    y = np.random.default_rng(1).normal(size=50)
    assert np.allclose(SignalProcessor.moving_average(y, 5)[2:-2], np.convolve(y, np.ones(5) / 5, mode="valid"))


@pytest.mark.parametrize("b0", [0.0, 3.0])
def test_fixed_intercept_bands(b0):
    x = np.linspace(0, 10, 12)
    y = b0 + 2 * x + np.random.default_rng(2).normal(0, 0.5, 12)
    r = CurveFitter.linear_fit(x, y, fix_intercept=True, intercept_val=b0)
    t = stats.t.ppf(0.975, 11)
    half = t * r.param_errors["Slope (m)"] * np.abs(r.x_dense)
    assert np.allclose(r.conf_band_upper - r.y_dense, half)
    assert np.allclose(r.y_dense - r.conf_band_lower, half)
    assert np.allclose(r.pred_band_upper - r.y_dense, np.sqrt(half ** 2 + (t * r.rmse) ** 2))


def test_ordinary_linear_bands_are_unchanged():
    x = np.linspace(1, 9, 10)
    y = 1 + 2 * x + np.random.default_rng(3).normal(0, 0.5, 10)
    r = CurveFitter.linear_fit(x, y)
    se = r.rmse * np.sqrt(1 / 10 + (r.x_dense - x.mean()) ** 2 / np.sum((x - x.mean()) ** 2))
    assert np.allclose(r.conf_band_upper - r.y_dense, stats.t.ppf(0.975, 8) * se)


@pytest.mark.parametrize("sample", ["spectroscopy", "dual_axis"])
def test_tick_direction_none_hides_every_tick(window, sample):
    window.load_sample(sample)
    graph = window.project.graphs[0]
    window._on_explorer_item_activated("graph", graph.title, graph.id)
    canvas = window.get_active_graph_widget().canvas_widget

    def shown():
        window.refresh_active_graph()
        pm = canvas.plot_manager
        pm.fig.canvas.draw()
        axes = [pm.ax] + ([pm.ax2] if pm.ax2 else [])
        return [t for ax in axes for axis in (ax.xaxis, ax.yaxis) if axis.get_visible()
                for tick in axis.get_major_ticks() + axis.get_minor_ticks()
                for t in (tick.tick1line, tick.tick2line) if t.get_visible()]

    graph.tick_direction = "in"
    assert shown()
    graph.tick_direction = "none"
    assert not shown()
    assert any(t.get_text() for t in canvas.plot_manager.ax.get_xticklabels())


@pytest.mark.parametrize("kind", ["ref_line", "fit", "band", "bracket"])
def test_annotation_dialog_opens_and_keeps_line_width(window, kind):
    """The line-width box must not hide QWidget.width(), which sizes the window."""
    from omnigraph.ui.dialogs.annotation_dialog import AnnotationDialog

    dialog = AnnotationDialog({"type": kind, "orientation": "h", "value": 0.5, "line_width": 2.5, "style": "--"}, window)
    dialog.show()
    assert dialog.width() > 0
    if kind != "band":
        dialog.line_width.setValue(3.5)
        dialog._save()
        assert dialog.result_annotation["line_width"] == 3.5
    dialog.close()
