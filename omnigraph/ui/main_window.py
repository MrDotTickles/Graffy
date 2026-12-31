"""
Main application window for Graffy.
Integrates Ribbon toolbar, Multi-document workspace, Project Explorer dock,
Property Inspector dock, plotting actions, fitting wizards, and sample datasets.
"""

import os
import re
import inspect
import uuid
from pathlib import Path
from typing import Optional, Dict
from PyQt6.QtWidgets import (
    QMainWindow, QTabWidget, QDockWidget, QToolBar, QToolButton,
    QMenu, QMessageBox, QFileDialog, QInputDialog, QLabel,
    QStatusBar, QApplication, QWidget, QSizePolicy, QStackedWidget, QVBoxLayout, QPushButton, QComboBox, QHBoxLayout
)
from PyQt6.QtCore import Qt, pyqtSlot, QSize, QSettings, QLockFile, QStandardPaths, QTimer, QSignalBlocker
from PyQt6.QtGui import QAction, QKeySequence, QIcon, QShortcut, QPalette, QColor, QUndoStack

from omnigraph.core.project import Project, GraphModel, CurveModel, ReportModel
from omnigraph.core.worksheet import Workbook, Worksheet, Column, ColumnRole
from omnigraph.ui.spreadsheet_view import SpreadsheetWidget
from omnigraph.ui.graph_view import GraphViewWidget
from omnigraph.ui.report_view import ReportViewWidget
from omnigraph.ui.project_explorer import ProjectExplorerWidget
from omnigraph.ui.property_dock import PropertyInspectorWidget
from omnigraph.ui.dialogs import (
    FitDialog, PeakAnalysisDialog, SmoothDialog, StatsDialog,
    ExportDialog, ImportDialog, FormulaDialog, AddCurveDialog,
    QuickLabelsDialog
)
from omnigraph.ui.samples import SampleProjects
from omnigraph.ui.styles.design import icon, refresh_icons
from omnigraph.ui.styles.qss import DARK_THEME_QSS, LIGHT_THEME_QSS, scaled_stylesheet


class MainWindow(QMainWindow):
    """Primary application window for Graffy."""

    def __init__(self, project: Optional[Project] = None):
        super().__init__()
        self.project = project if project is not None else Project.create_default("Untitled Project")
        self.is_dark_theme = False
        self.interface_scale = 1.0
        self.zoom_level = 1.0
        _app = QApplication.instance()
        self._base_font_size = _app.font().pointSize() if _app and _app.font().pointSize() > 0 else 10

        # Tab views mapping: tab_widget -> ('sheet'|'graph'|'report', item_id)
        self.tab_metadata: Dict[int, tuple] = {}
        self._chart_undo_stacks = {}

        self.setWindowTitle(f"Graffy - {self.project.name}")
        self.resize(1300, 850)
        available = self.screen().availableGeometry()
        self.setMinimumSize(min(800, max(320, available.width()-32)),
                            min(600, max(240, available.height()-48)))
        self.setAcceptDrops(True)

        from omnigraph.ui.styles.app_icon import get_app_icon
        self.setWindowIcon(get_app_icon())

        self._init_ui()
        self._apply_theme(dark=False)
        self._populate_all_views()
        self.set_interface_scale(QSettings("Graffy","Graffy").value("ui/interface_scale",1.0,type=float),persist=False)

    def enable_guided_workspace(self):
        """Progressively disclose advanced controls for ordinary app launches."""
        if getattr(self, "_guided_workspace", False):
            return
        self._guided_workspace = True
        self._remember_saved_state()
        self.advanced_tools_action.setChecked(False)
        for name in ("ToolbarFileData", "ToolbarPlotAnalysis"):
            toolbar = self.findChild(QToolBar, name)
            if toolbar:
                toolbar.hide()
        self.dock_properties.hide()
        toolbar = QToolBar("Workspace", self)
        toolbar.setObjectName("ToolbarQuickStart")
        toolbar.setMovable(False)
        toolbar.setMinimumWidth(0)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, toolbar)
        self.quick_start_toolbar = toolbar
        self.navigator_action = toolbar.addAction(icon("panel"), "Project panel")
        self.navigator_action.setCheckable(True)
        self.navigator_action.setChecked(self.dock_explorer.isVisible())
        self.navigator_action.setToolTip("Show or hide project navigation")
        self.navigator_action.triggered.connect(self._set_navigator_visible)
        self.dock_explorer.visibilityChanged.connect(self.navigator_action.setChecked)
        self.dock_explorer.toggleViewAction().triggered.connect(self._set_navigator_visible)
        toolbar.widgetForAction(self.navigator_action).setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        brand = QLabel("graffy")
        self.brand_label = brand
        brand.setObjectName("Brand")
        self.brand_action = toolbar.addWidget(brand)
        self.data_workflow_button = QToolButton()
        self.data_workflow_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.data_workflow_button.setText("Import data")
        self.data_workflow_button.setIcon(icon("import"))
        self.data_workflow_button.setToolTip("Import files or paste data")
        self.data_workflow_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        data_menu = QMenu(self.data_workflow_button)
        data_menu.addAction("Import Excel, CSV, or text...", self.import_data)
        data_menu.addAction("Paste from clipboard", self._paste_guided_data)
        data_menu.addSeparator()
        data_menu.addAction("Open saved project...", self.open_project)
        data_menu.addAction("New blank project", self.new_project)
        data_menu.addAction("Try an example", lambda: self.load_sample("spectroscopy"))
        self.data_workflow_button.setMenu(data_menu)
        toolbar.addWidget(self.data_workflow_button)
        self.chart_workflow_button = QToolButton()
        self.chart_workflow_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.chart_workflow_button.setText("Create chart")
        self.chart_workflow_button.setIcon(icon("chart"))
        self.chart_workflow_button.setToolTip("Create a chart from worksheet data")
        self.chart_workflow_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        chart_menu = QMenu(self.chart_workflow_button)
        self.chart_selection_note = chart_menu.addAction("")
        self.chart_selection_note.setEnabled(False)
        chart_menu.addSeparator()
        for text, kind in [("Scatter plot", "scatter"), ("Line plot", "line"),
                           ("Line with symbols", "line_symbol"), ("Bar chart", "bar")]:
            chart_menu.addAction(text, lambda checked=False, k=kind: self.create_plot(k))
        chart_menu.addSeparator()
        chart_menu.addAction("Use a saved chart setup…", self.create_chart_from_active_sheet)
        self.chart_workflow_button.setMenu(chart_menu)
        toolbar.addWidget(self.chart_workflow_button)
        self.analyze_workflow_button = QToolButton()
        self.analyze_workflow_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.analyze_workflow_button.setText("Analyze")
        self.analyze_workflow_button.setIcon(icon("analyze"))
        self.analyze_workflow_button.setToolTip("Fit curves, find peaks, and explore statistics")
        self.analyze_workflow_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        analysis_menu = QMenu(self.analyze_workflow_button)
        for text, callback in [("Fit a line", lambda: self.open_fit_wizard("linear")),
                               ("Fit a curve", lambda: self.open_fit_wizard("gaussian")),
                               ("Find peaks", self.open_peak_analysis_wizard),
                               ("Statistics", self.open_statistics_dialog)]:
            analysis_menu.addAction(text, callback)
        self.analyze_workflow_button.setMenu(analysis_menu)
        toolbar.addWidget(self.analyze_workflow_button)
        toolbar.addSeparator()
        self.act_undo.setIcon(icon("undo"))
        self.act_redo.setIcon(icon("redo"))
        self.workspace_undo_action = toolbar.addAction(icon("undo"),"Undo",self.undo_action)
        self.workspace_redo_action = toolbar.addAction(icon("redo"),"Redo",self.redo_action)
        for original,proxy in ((self.act_undo,self.workspace_undo_action),(self.act_redo,self.workspace_redo_action)):
            proxy.setEnabled(original.isEnabled())
            original.changed.connect(lambda original=original,proxy=proxy: proxy.setEnabled(original.isEnabled()))
        for action in (self.workspace_undo_action, self.workspace_redo_action):
            button = toolbar.widgetForAction(action)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)
        self.workspace_save_action = toolbar.addAction(icon("save"), "Save project", self.save_project)
        self.export_workflow_action = toolbar.addAction(icon("export", "#ffffff"), "Export graph", self.export_active_graph)
        toolbar.widgetForAction(self.export_workflow_action).setProperty("role", "primary")
        self.workspace_help_action = toolbar.addAction(icon("help"), "Getting started", self.show_getting_started)
        toolbar.widgetForAction(toolbar.actions()[-1]).setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        toolbar.setIconSize(QSize(18,18))
        for meta in self.tab_metadata.values():
            if meta[0] == "sheet":
                meta[3].enable_guided_sheet()
        self._update_workflow_actions()
        self._adapt_workspace_toolbar()

    def _paste_guided_data(self):
        sheet = self.get_active_spreadsheet_widget()
        if sheet:
            self.center_tabs.setCurrentWidget(sheet)
            sheet.paste_selection()

    def _update_workflow_actions(self):
        if not hasattr(self, "chart_workflow_button"):
            return
        widget = self.center_tabs.currentWidget()
        worksheet = widget.worksheet if isinstance(widget, SpreadsheetWidget) else None
        graph = widget.graph_model if isinstance(widget, GraphViewWidget) else None
        has_data = bool(worksheet and any(any(v is not None and str(v).strip() for v in c.data)
                                          for c in worksheet.columns))
        self.chart_workflow_button.setEnabled(has_data)
        summary = "Open a worksheet with data first"
        if has_data:
            pairs = worksheet.plot_column_pairs(widget.get_selected_column_indexes())
            if pairs:
                labels = [
                    f"{worksheet.columns[x].display_label[:24]} → {worksheet.columns[y].display_label[:24]}"
                    for x, y in pairs[:2]
                ]
                summary = "  ·  ".join(labels)
                if len(pairs) > 2:
                    summary += f"  +{len(pairs) - 2} more"
            else:
                summary = "Select a Y column to plot"
        self.chart_selection_note.setText(summary.replace("&", "&&"))
        self.chart_workflow_button.setToolTip(summary)
        self.analyze_workflow_button.setEnabled(has_data or bool(graph and graph.curves))
        self.export_workflow_action.setEnabled(bool(graph and graph.curves))
        if graph:
            self.status_bar.showMessage("Drag a worksheet or data file here, then drop it onto a layout preview.")
        elif isinstance(widget, ReportViewWidget):
            self.status_bar.showMessage("Use Copy report or Save HTML to reference these results.")
        elif has_data:
            self.status_bar.showMessage("Select columns, then Create chart. The X column supplies horizontal values.")
        else:
            self.status_bar.showMessage("Import a file, paste from Excel, or type into the worksheet to begin.")

    def _project_snapshot(self):
        import json
        from omnigraph.core.project import NumpyEncoder
        return json.dumps(self.project.to_dict(), sort_keys=True, cls=NumpyEncoder)

    def _remember_saved_state(self):
        self._saved_snapshot = self._project_snapshot()
        self._clear_recovery()

    def start_project_recovery(self, *, offer_restore: bool = True) -> bool:
        """Keep one local crash recovery copy, protected from other app instances."""
        location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
        if not location:
            return False
        folder = Path(location) / "Recovery"
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            return False
        lock = QLockFile(str(folder / "recovery.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            return False

        path = folder / "Unsaved.kgraph"
        restored = False
        if path.is_file():
            if not offer_restore:
                return False
            choice = QMessageBox.question(
                self, "Recover unsaved work?",
                "Graffy found a local recovery copy from a previous session. Open it as an unsaved project?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes,
            )
            try:
                if choice == QMessageBox.StandardButton.Yes:
                    project = Project.load_from_file(str(path))
                    project.filepath = None
                    self.project = project
                    self.setWindowTitle(f"Graffy - {project.name} (Recovered)")
                    self._populate_all_views()
                    self.status_bar.showMessage("Recovered project. Save it to keep your work.", 8000)
                    restored = True
                elif choice == QMessageBox.StandardButton.Discard:
                    path.unlink()
                else:
                    return False
            except (OSError, ValueError, TypeError, AttributeError):
                QMessageBox.warning(self, "Recovery copy unavailable", "Graffy could not read or remove the recovery copy.")
                return False

        self._recovery_lock = lock
        self._recovery_path = path
        self._recovery_snapshot = self._project_snapshot() if restored else None
        self._recovery_timer = QTimer(self)
        self._recovery_timer.setInterval(60_000)
        self._recovery_timer.timeout.connect(self._write_recovery)
        self._recovery_timer.start()
        return restored

    def _write_recovery(self):
        try:
            snapshot = self._project_snapshot()
            if snapshot == self._saved_snapshot:
                self._clear_recovery()
            elif snapshot != self._recovery_snapshot:
                self.project.save_to_file(self._recovery_path, remember_path=False)
                self._recovery_snapshot = snapshot
        except (OSError, ValueError, TypeError):
            # A recovery write failure must not interrupt the user's work.
            return

    def _clear_recovery(self):
        path = getattr(self, "_recovery_path", None)
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            self._recovery_snapshot = None

    def _confirm_pending_changes(self):
        if not getattr(self, "_guided_workspace", False):
            return True
        if self._project_snapshot() == getattr(self, "_saved_snapshot", None):
            return True
        answer = QMessageBox.question(
            self, "Save your work?", "This project has changes. Save them before continuing?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save)
        if answer == QMessageBox.StandardButton.Cancel:
            return False
        if answer == QMessageBox.StandardButton.Save:
            self.save_project()
            return self._project_snapshot() == getattr(self, "_saved_snapshot", None)
        return True

    def closeEvent(self, event):
        if self._confirm_pending_changes():
            self._clear_recovery()
            timer = getattr(self, "_recovery_timer", None)
            if timer is not None:
                timer.stop()
                self._recovery_lock.unlock()
                self._recovery_path = None
            super().closeEvent(event)
        else:
            event.ignore()

    def show_getting_started(self):
        from PyQt6.QtCore import QSettings
        from omnigraph.ui.dialogs.welcome_dialog import WelcomeDialog
        settings = QSettings("Graffy", "Graffy")
        dialog = WelcomeDialog(self, recent_projects=self._load_recent_projects())
        dialog.show_again.setChecked(settings.value("ui/show_welcome", True, type=bool))
        dialog.exec()
        settings.setValue("ui/show_welcome", dialog.show_again.isChecked())
        if dialog.choice == "sample":
            self.load_sample("spectroscopy")
            self.center_tabs.setCurrentIndex(self.center_tabs.count() - 1)
            self._remember_saved_state()
        elif dialog.choice == "import":
            self.import_data()
        elif dialog.choice == "open":
            self.open_project()
        elif dialog.choice == "recent":
            self.open_recent_project(dialog.recent_path)
        elif dialog.choice == "new":
            self.new_project()

    def set_advanced_tools_visible(self, visible):
        for name in ("ToolbarFileData", "ToolbarPlotAnalysis"):
            toolbar = self.findChild(QToolBar, name)
            if toolbar:
                toolbar.setVisible(visible)
        self.dock_properties.setVisible(visible)

    def _set_navigator_visible(self, visible):
        self._navigator_user_choice = visible
        self.dock_explorer.setVisible(visible)

    def _adapt_workspace_toolbar(self):
        if not hasattr(self,"workspace_save_action"):
            return
        effective_width = self.width() / self.interface_scale
        compact = effective_width < 700
        for button in (self.data_workflow_button,self.chart_workflow_button,self.analyze_workflow_button):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if compact else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        if effective_width < 1000:
            self.analyze_workflow_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.brand_action.setVisible(effective_width >= 1000)
        self.workspace_undo_action.setVisible(not compact)
        self.workspace_redo_action.setVisible(not compact)
        self.workspace_help_action.setVisible(not compact)
        self.quick_start_toolbar.widgetForAction(self.workspace_save_action).setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly if effective_width < 1000 else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.quick_start_toolbar.widgetForAction(self.export_workflow_action).setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly if compact else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)

        visible = getattr(self, "_navigator_user_choice", effective_width >= 1000)
        self.dock_explorer.setVisible(visible)
        self.navigator_action.setChecked(visible)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._adapt_workspace_toolbar()

    def _on_tabs_moved(self, *_):
        # Metadata follows widgets, rather than stale positions after dragging tabs.
        metadata = {id(value[3]): value for value in self.tab_metadata.values()}
        self.tab_metadata = {i: metadata[id(self.center_tabs.widget(i))]
                             for i in range(self.center_tabs.count())
                             if id(self.center_tabs.widget(i)) in metadata}
        self._on_tab_changed(self.center_tabs.currentIndex())

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            urls = event.mimeData().urls()
            paths = [u.toLocalFile() for u in urls if u.toLocalFile() and os.path.exists(u.toLocalFile())]
            if paths:
                event.acceptProposedAction()
                self._show_import_dialog(initial_filepaths=paths)
                return
        super().dropEvent(event)

    def _init_ui(self):
        # Configure Dock corners so sidebars span full vertical height
        self.setCorner(Qt.Corner.TopLeftCorner, Qt.DockWidgetArea.LeftDockWidgetArea)
        self.setCorner(Qt.Corner.BottomLeftCorner, Qt.DockWidgetArea.LeftDockWidgetArea)
        self.setCorner(Qt.Corner.TopRightCorner, Qt.DockWidgetArea.RightDockWidgetArea)
        self.setCorner(Qt.Corner.BottomRightCorner, Qt.DockWidgetArea.RightDockWidgetArea)

        # 1. Central Workspace Tabs
        self.center_tabs = QTabWidget(self)
        self.center_tabs.setObjectName("WorkspaceTabs")
        self.center_tabs.setObjectName("WorkspaceTabs")
        self.center_tabs.setDocumentMode(True)
        self.center_tabs.tabBar().setUsesScrollButtons(True)
        self.center_tabs.tabBar().setDrawBase(False)
        self.center_tabs.setTabsClosable(True)
        self.center_tabs.setMovable(True)
        self.center_tabs.tabBar().tabMoved.connect(self._on_tabs_moved)
        self.center_tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.center_tabs.tabCloseRequested.connect(self._on_tab_close_requested)
        self.center_tabs.currentChanged.connect(self._on_tab_changed)
        self.workspace_stack=QStackedWidget()
        self.workspace_stack.addWidget(self.center_tabs)
        empty=QWidget()
        empty_layout=QVBoxLayout(empty)
        empty_layout.setContentsMargins(24,24,24,24)
        empty_layout.addStretch()
        title=QLabel("Your project is still here")
        title.setProperty("role","heading")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(title)
        hint=QLabel("Open a worksheet, graph, or result from the project panel to continue.")
        hint.setWordWrap(True)
        hint.setProperty("role","muted")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(hint)
        reveal=QPushButton("Open project panel")
        reveal.clicked.connect(lambda: self._set_navigator_visible(True))
        empty_layout.addWidget(reveal,0,Qt.AlignmentFlag.AlignCenter)
        empty_layout.addStretch()
        self.workspace_stack.addWidget(empty)
        central=QWidget()
        central_layout=QVBoxLayout(central)
        central_layout.setContentsMargins(0,0,0,0)
        central_layout.setSpacing(0)
        self.update_banner=QWidget()
        self.update_banner.setObjectName("UpdateBanner")
        notice=QHBoxLayout(self.update_banner)
        notice.setContentsMargins(14,10,14,10)
        self.update_banner_label=QLabel()
        self.update_banner_label.setWordWrap(True)
        self.update_banner_label.setAccessibleName("Software update available")
        notice.addWidget(self.update_banner_label,1)
        self.update_banner_button=QPushButton("View update")
        self.update_banner_button.setObjectName("UpdateBannerAction")
        self.update_banner_button.clicked.connect(self._open_available_update)
        notice.addWidget(self.update_banner_button)
        self.update_banner_later=QPushButton("Later")
        self.update_banner_later.setToolTip("Hide this notice until the next session")
        self.update_banner_later.clicked.connect(self.update_banner.hide)
        notice.addWidget(self.update_banner_later)
        self.update_banner.hide()
        central_layout.addWidget(self.update_banner)
        central_layout.addWidget(self.workspace_stack,1)
        self.setCentralWidget(central)

        # 2. Docks
        # Left Dock: Project Explorer
        self.dock_explorer = QDockWidget("PROJECT", self)
        self.dock_explorer.setObjectName("DockProjectExplorer")
        self.dock_explorer.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self.dock_explorer.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self.dock_explorer.setMinimumWidth(240)
        self.explorer_widget = ProjectExplorerWidget(self.project, self)
        self.explorer_widget.item_activated.connect(self._on_explorer_item_activated)
        self.explorer_widget.tree.worksheet_dropped.connect(
            self._add_worksheet_to_chart, Qt.ConnectionType.QueuedConnection,
        )
        self.explorer_widget.request_new_graph.connect(self.new_graph)
        self.explorer_widget.request_new_sheet.connect(self.new_sheet)
        self.explorer_widget.request_import_into_chart.connect(self.import_into_chart)
        self.explorer_widget.request_new_project.connect(self.new_project)
        self.explorer_widget.request_open_project.connect(self.open_project)
        self.explorer_widget.request_save_project.connect(self.save_project)
        self.explorer_widget.request_rename_project.connect(self.rename_project)
        self.explorer_widget.request_quick_plot.connect(self._on_explorer_quick_plot)
        self.explorer_widget.request_chart_from_setup.connect(self.create_chart_from_setup)
        self.explorer_widget.request_duplicate_sheet.connect(self._on_explorer_duplicate_sheet)
        self.explorer_widget.request_duplicate_graph.connect(self._on_explorer_duplicate_graph)
        self.explorer_widget.request_export_sheet.connect(self._on_explorer_export_sheet)
        self.explorer_widget.request_export_graph.connect(self._on_explorer_export_graph)
        self.explorer_widget.request_export_report.connect(self._on_explorer_export_report)
        self.explorer_widget.request_delete_sheet.connect(self._on_explorer_delete_sheet)
        self.explorer_widget.request_delete_graph.connect(self._on_explorer_delete_graph)
        self.explorer_widget.request_delete_report.connect(self._on_explorer_delete_report)
        self.explorer_widget.request_rename_sheet.connect(self._on_explorer_rename_sheet)
        self.explorer_widget.request_rename_graph.connect(self._on_explorer_rename_graph)
        self.dock_explorer.setWidget(self.explorer_widget)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_explorer)

        # Right Dock: Property Inspector
        self.dock_properties = QDockWidget("Property Inspector", self)
        self.dock_properties.setObjectName("DockPropertyInspector")
        self.dock_properties.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self.dock_properties.setMinimumWidth(290)
        self.property_widget = PropertyInspectorWidget(self)
        self.property_widget.graph_property_changed.connect(self._on_graph_property_changed)
        self.property_widget.worksheet_property_changed.connect(self._on_worksheet_property_changed)
        self.dock_properties.setWidget(self.property_widget)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_properties)

        # Set proportional initial dock sizes to guarantee sidebars never get cutoff
        self.resizeDocks([self.dock_explorer], [260], Qt.Orientation.Horizontal)
        self.resizeDocks([self.dock_properties], [330], Qt.Orientation.Horizontal)

        # 3. Status Bar
        self.status_bar = QStatusBar(self)
        self.setStatusBar(self.status_bar)
        self.lbl_status_coords = QLabel("X: --  |  Y: --")
        self.lbl_status_coords.setObjectName("StatusCoords")
        self.status_bar.addPermanentWidget(self.lbl_status_coords)
        self.status_bar.showMessage("Ready. Select columns and click Plot or Analysis.")

        # 4. Menu Bar & Actions
        self._create_menus()

        # 5. Toolbars (Ribbon)
        self._create_toolbars()
        import re
        for button in self.findChildren(QToolButton):
            button.setText(re.sub(r"[\U0001f000-\U0001faff\u2600-\u27bf\ufe0f]", "", button.text()).strip())
        for action in self.findChildren(QAction):
            caption=re.sub(r"[\U0001f000-\U0001faff\u2600-\u27bf\ufe0f]", "", action.text()).strip()
            action.setText(caption)

    def _add_action(self, menu: QMenu, text: str, slot, shortcut: Optional[str] = None) -> QAction:
        act = menu.addAction(text, slot)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        return act

    def _create_menus(self):
        menubar = self.menuBar()

        # --- File Menu ---
        menu_file = menubar.addMenu("&File")
        self._add_action(menu_file, "New Project", self.new_project, "Ctrl+N")
        self._add_action(menu_file, "Open Project...", self.open_project, "Ctrl+O")
        self.menu_recent = menu_file.addMenu("Open Recent")
        self._update_recent_menu()
        self._add_action(menu_file, "Save Project", self.save_project, "Ctrl+S")
        self._add_action(menu_file, "Save Project As...", self.save_project_as)
        self.close_tab_action = self._add_action(menu_file, "Close Tab", self.close_current_tab, "Ctrl+W")
        self.close_tab_action.setEnabled(False)
        menu_file.addSeparator()
        self._add_action(menu_file, "Import Data (CSV, Excel)...", self.import_data, "Ctrl+I")
        self._add_action(menu_file, "Export Active Graph...", self.export_active_graph, "Ctrl+E")
        self._add_action(menu_file, "Export multiple charts…", self.export_multiple_charts)
        self._add_action(menu_file, "Manage saved presets…", self.manage_saved_presets)
        self._add_action(menu_file, "Copy Graph to Clipboard", self.copy_active_graph, "Ctrl+Shift+C")
        menu_file.addSeparator()
        act_exit = self._add_action(menu_file, "Exit", self.close)
        act_exit.setMenuRole(QAction.MenuRole.QuitRole)

        # --- Edit Menu ---
        menu_edit = menubar.addMenu("&Edit")
        self.act_undo = self._add_action(menu_edit, "Undo", self.undo_action, "Ctrl+Z")
        self.act_redo = self._add_action(menu_edit, "Redo", self.redo_action, "Ctrl+Y")
        self.shortcut_redo_alt = QShortcut(QKeySequence("Ctrl+Shift+Z"), self)
        self.shortcut_redo_alt.activated.connect(self.redo_action)
        menu_edit.addSeparator()
        self._add_action(menu_edit, "Cut", self.cut_action, "Ctrl+X")
        self._add_action(menu_edit, "Copy", self.copy_action, "Ctrl+C")
        self._add_action(menu_edit, "Paste", self.paste_action, "Ctrl+V")
        self._add_action(menu_edit, "Delete", self.delete_action, "Del")

        # --- Worksheet Menu ---
        menu_ws = menubar.addMenu("&Worksheet")
        self._add_action(menu_ws, "Add Column", self.add_column_to_active_sheet)
        self._add_action(menu_ws, "Delete Selected Column(s)", self.delete_selected_columns_from_active_sheet, "Shift+Del")
        self._add_action(menu_ws, "Set as X Column", lambda: self.set_active_column_role(ColumnRole.X))
        self._add_action(menu_ws, "Set as Y Column", lambda: self.set_active_column_role(ColumnRole.Y))
        self._add_action(menu_ws, "Set as Y Error Column", lambda: self.set_active_column_role(ColumnRole.Y_ERR))
        menu_ws.addSeparator()
        self._add_action(menu_ws, "Set Column Values (Formula)...", self.open_formula_dialog, "Ctrl+Q")
        self._add_action(menu_ws, "Column Statistics...", self.open_statistics_dialog)
        menu_ws.addSeparator()
        fill_menu = menu_ws.addMenu("Quick Fill")
        self._add_action(fill_menu, "Row Numbers (1..N)", lambda: self.quick_fill_column("seq"))
        self._add_action(fill_menu, "Uniform Random [0, 1]", lambda: self.quick_fill_column("uniform"))
        self._add_action(fill_menu, "Normal Random (μ=0, σ=1)", lambda: self.quick_fill_column("normal"))

        # --- Plot Menu ---
        menu_plot = menubar.addMenu("&Plot")
        self._add_action(menu_plot, "Import data into a graph...", self.import_into_chart, "Ctrl+Shift+I")
        self._add_action(menu_plot, "Chart from saved setup…", self.create_chart_from_active_sheet)
        self._add_action(menu_plot, "Scatter Plot", lambda: self.create_plot("scatter"))
        self._add_action(menu_plot, "Line Plot", lambda: self.create_plot("line"))
        self._add_action(menu_plot, "Line + Symbol", lambda: self.create_plot("line_symbol"))
        self._add_action(menu_plot, "Step Plot", lambda: self.create_plot("step"))
        self._add_action(menu_plot, "Cubic Spline", lambda: self.create_plot("spline"))
        menu_plot.addSeparator()
        self._add_action(menu_plot, "Bar Chart", lambda: self.create_plot("bar"))
        self._add_action(menu_plot, "Horizontal Bar", lambda: self.create_plot("hbar"))
        self._add_action(menu_plot, "Area Under Curve", lambda: self.create_plot("area"))
        self._add_action(menu_plot, "Error Bar Plot", lambda: self.create_plot("errorbar"))
        menu_plot.addSeparator()
        self._add_action(menu_plot, "Distribution Histogram", lambda: self.create_plot("histogram"))
        self._add_action(menu_plot, "Box & Whisker Plot", lambda: self.create_plot("box"))
        self._add_action(menu_plot, "Box Plot + Jitter Overlay", lambda: self.create_plot("box_jitter"))
        self._add_action(menu_plot, "Violin Plot", lambda: self.create_plot("violin"))
        self._add_action(menu_plot, "Violin Plot + Jitter Overlay", lambda: self.create_plot("violin_jitter"))
        self._add_action(menu_plot, "Jitter / Strip Plot", lambda: self.create_plot("jitter"))
        self._add_action(menu_plot, "Double Y-Axis (Twin Y)", lambda: self.create_plot("twin_x"))
        self._add_action(menu_plot, "Stacked Waterfall Plot", self.create_waterfall_plot)
        menu_plot.addSeparator()
        fig_sub = menu_plot.addMenu("🗂️ Multi-Panel Figure 1 Layout")
        self._add_action(fig_sub, "2×2 Layout (Figure 1: A, B, C, D)", lambda: self.create_multipanel_figure("grid_2x2"))
        self._add_action(fig_sub, "1×2 Side-by-Side (A, B)", lambda: self.create_multipanel_figure("grid_1x2"))
        self._add_action(fig_sub, "2×1 Stacked (A, B)", lambda: self.create_multipanel_figure("grid_2x1"))
        self._add_action(menu_plot, "Function Plot y = f(x)...", self.create_function_plot)
        menu_plot.addSeparator()
        self._add_action(menu_plot, "+ Add Layer to Active Graph...", self.open_add_layer_dialog, "Ctrl+Shift+L")
        self._add_action(menu_plot, "✏️ Quick Labels Editor...", self.open_quick_labels_dialog, "Ctrl+Shift+E")

        # --- Analysis Menu ---
        menu_analysis = menubar.addMenu("&Analysis")
        self._add_action(menu_analysis, "Linear Regression (y = m*x + b)", lambda: self.open_fit_wizard("linear"), "Ctrl+L")
        self._add_action(menu_analysis, "Dose-Response 4PL (Hill / IC50 / EC50)...", lambda: self.open_fit_wizard("hill"))
        self._add_action(menu_analysis, "Polynomial Fit...", lambda: self.open_fit_wizard("poly2"))
        self._add_action(menu_analysis, "Non-Linear Curve Fitting Wizard...", lambda: self.open_fit_wizard("gaussian"), "Ctrl+F")
        menu_analysis.addSeparator()
        self._add_action(menu_analysis, "Peak Analysis & Integration...", self.open_peak_analysis_wizard, "Ctrl+K")
        self._add_action(menu_analysis, "Smoothing & Signal Processing...", self.open_smoothing_dialog)

        # --- Samples Menu ---
        menu_samples = menubar.addMenu("&Samples")
        self._add_action(menu_samples, "UV-Vis Spectroscopy & Overlapping Peaks", lambda: self.load_sample("spectroscopy"))
        self._add_action(menu_samples, "Enzyme Kinetics / Michaelis-Menten (with Error Bars)", lambda: self.load_sample("kinetics"))
        self._add_action(menu_samples, "Pharmacology Dose-Response / IC50 Assay", lambda: self.load_sample("dose_response"))
        self._add_action(menu_samples, "Dual-Axis Chemical Reactor Profile", lambda: self.load_sample("dual_axis"))
        self._add_action(menu_samples, "Stacked Waterfall Raman Spectroscopy", lambda: self.load_sample("waterfall"))
        self._add_action(menu_samples, "Biological Replicate Comparison (Box, Violin, Jitter & Brackets)", lambda: self.load_sample("bio_stats"))

        # --- View Menu ---
        menu_view = menubar.addMenu("&View")
        self._add_action(menu_view, "Toggle Dark / Light Theme", self.toggle_theme, "Ctrl+T")
        self.advanced_tools_action = menu_view.addAction("Show advanced tools")
        self.advanced_tools_action.setCheckable(True)
        self.advanced_tools_action.setChecked(True)
        self.advanced_tools_action.toggled.connect(self.set_advanced_tools_visible)
        menu_view.addSeparator()
        interface_menu=menu_view.addMenu("Interface size")
        for percent in (80,90,100,110,125,150,175,200):
            interface_menu.addAction(f"{percent}%",lambda checked=False,p=percent:self.set_interface_scale(p/100))
        self.interface_scale_combo=QComboBox()
        self.interface_scale_combo.setToolTip("Scale the whole interface: text, buttons, menus and dialogs")
        self.interface_scale_combo.setAccessibleName("Interface size")
        for percent in (80,90,100,110,125,150,175,200):
            self.interface_scale_combo.addItem(f"UI {percent}%",percent/100)
        self.interface_scale_combo.setCurrentIndex(2)
        self.interface_scale_combo.currentIndexChanged.connect(lambda _:self.set_interface_scale(self.interface_scale_combo.currentData()))
        self.statusBar().addPermanentWidget(self.interface_scale_combo)
        self.act_zoom_in = self._add_action(menu_view, "Graph and data zoom in", self.zoom_in, "Ctrl++")
        self.act_zoom_out = self._add_action(menu_view, "Graph and data zoom out", self.zoom_out, "Ctrl+-")
        self.act_reset_zoom = self._add_action(menu_view, "Reset graph and data zoom", self.reset_zoom, "Ctrl+0")
        menu_view.addSeparator()
        menu_view.addAction(self.dock_explorer.toggleViewAction())
        menu_view.addAction(self.dock_properties.toggleViewAction())

        # Alternate standard shortcuts for Zoom In and Zoom Out
        self.shortcut_zoom_in_alt = QShortcut(QKeySequence("Ctrl+="), self)
        self.shortcut_zoom_in_alt.activated.connect(self.zoom_in)
        self.shortcut_zoom_out_alt = QShortcut(QKeySequence("Ctrl+_"), self)
        self.shortcut_zoom_out_alt.activated.connect(self.zoom_out)

        # --- Help Menu ---
        menu_help = menubar.addMenu("&Help")
        self._add_action(menu_help, "Find an action…", self.open_action_search, "Ctrl+Shift+P")
        self._add_action(menu_help, "Getting started...", self.show_getting_started)
        self._add_action(menu_help, "Check for Updates...", self.open_update_dialog)
        menu_help.addSeparator()
        act_about = self._add_action(menu_help, "About Graffy", self._show_about)
        act_about.setMenuRole(QAction.MenuRole.AboutRole)

    def _create_toolbars(self):
        # 1. Primary Workflow Toolbar: Data & Project (Step 1)
        tb_data = self.addToolBar("File & Data")
        tb_data.setObjectName("ToolbarFileData")
        tb_data.setMovable(True)

        # Prominent Undo / Redo buttons on primary toolbar
        self.btn_undo = QToolButton(self)
        self.btn_undo.setObjectName("BtnUndo")
        self.btn_undo.setText("↶ Undo")
        self.btn_undo.setToolTip("Undo last change (Ctrl+Z)")
        self.btn_undo.setEnabled(False)
        self.btn_undo.clicked.connect(self.undo_action)
        tb_data.addWidget(self.btn_undo)

        self.btn_redo = QToolButton(self)
        self.btn_redo.setObjectName("BtnRedo")
        self.btn_redo.setText("↷ Redo")
        self.btn_redo.setToolTip("Redo last undone change (Ctrl+Y)")
        self.btn_redo.setEnabled(False)
        self.btn_redo.clicked.connect(self.redo_action)
        tb_data.addWidget(self.btn_redo)

        tb_data.addSeparator()

        lbl_step1 = QLabel(" 1. DATA ")
        lbl_step1.setObjectName("WorkflowBadge1")
        lbl_step1.setStyleSheet("")
        lbl_step1.setText("DATA")
        lbl_step1.setProperty("role","eyebrow")
        lbl_step1.setToolTip("Step 1: Project setup, file ingestion, and data column preparation")
        tb_data.addWidget(lbl_step1)

        # Project dropdown
        btn_project = QToolButton(self)
        btn_project.setText("📂 Project ▾")
        btn_project.setToolTip("Project operations: New, Open, Save")
        btn_project.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        p_menu = QMenu(btn_project)
        p_menu.addAction("New Project", self.new_project)
        p_menu.addAction("Open Project...", self.open_project)
        p_menu.addAction("Save Project", self.save_project)
        p_menu.addAction("Save Project As...", self.save_project_as)
        btn_project.setMenu(p_menu)
        tb_data.addWidget(btn_project)

        # Import dropdown
        btn_import = QToolButton(self)
        btn_import.setText("📥 Import Data ▾")
        btn_import.setToolTip("Import files or load scientific samples")
        btn_import.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        i_menu = QMenu(btn_import)
        i_menu.addAction("Import Data File(s)... (CSV, Excel, TXT, DAT)", self.import_data)
        i_menu.addAction("Import data into a graph...", self.import_into_chart)
        i_menu.addSeparator()
        samples_sub = i_menu.addMenu("📚 Load Scientific Sample...")
        samples_sub.addAction("UV-Vis Spectroscopy (3 Peaks)", lambda: self.load_sample("spectroscopy"))
        samples_sub.addAction("Enzyme Kinetics (V0 vs [S] + Errors)", lambda: self.load_sample("kinetics"))
        samples_sub.addAction("Pharmacology IC50 Dose-Response", lambda: self.load_sample("dose_response"))
        samples_sub.addAction("Dual-Axis Reactor (Temp & Pressure)", lambda: self.load_sample("dual_axis"))
        samples_sub.addAction("Stacked Waterfall Raman Spectroscopy", lambda: self.load_sample("waterfall"))
        samples_sub.addAction("Biological Replicate Statistics (Box + Jitter)", lambda: self.load_sample("bio_stats"))
        btn_import.setMenu(i_menu)
        tb_data.addWidget(btn_import)

        tb_data.addSeparator()
        # Retain canonical window actions for active sheet column operations (managed visually on the sheet toolbar)
        self.act_add_col = QAction("+ Col", self)
        self.act_add_col.setToolTip("Add new column to active sheet")
        self.act_add_col.triggered.connect(self.add_column_to_active_sheet)
        self.act_del_col = QAction("- Col", self)
        self.act_del_col.setToolTip("Delete currently selected column(s)")
        self.act_del_col.triggered.connect(self.delete_selected_columns_from_active_sheet)
        self.addAction(self.act_add_col)
        self.addAction(self.act_del_col)

        # Column Role dropdown
        btn_role = QToolButton(self)
        btn_role.setText("Set Role ▾")
        btn_role.setToolTip("Set role for selected column")
        btn_role.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        r_menu = QMenu(btn_role)
        r_menu.addAction("Set as X (Independent)", lambda: self.set_active_column_role(ColumnRole.X))
        r_menu.addAction("Set as Y (Dependent)", lambda: self.set_active_column_role(ColumnRole.Y))
        r_menu.addAction("Set as Y Error (Uncertainty)", lambda: self.set_active_column_role(ColumnRole.Y_ERR))
        r_menu.addAction("Set as Label", lambda: self.set_active_column_role(ColumnRole.LABEL))
        r_menu.addAction("Disregard (Ignore)", lambda: self.set_active_column_role(ColumnRole.DISREGARD))
        btn_role.setMenu(r_menu)
        tb_data.addWidget(btn_role)

        tb_data.addAction("fx Formula", self.open_formula_dialog)
        tb_data.addAction("Σ Stats", self.open_statistics_dialog)

        # Responsive toolbar break between File & Data and Plot & Analysis
        self.addToolBarBreak()

        # 2. Plot & Analysis Toolbar (Steps 2, 3, and 4)
        tb_plot = self.addToolBar("Plot & Analysis")
        tb_plot.setObjectName("ToolbarPlotAnalysis")
        tb_plot.setMovable(True)

        lbl_step2 = QLabel(" 2. PLOT ")
        lbl_step2.setObjectName("WorkflowBadge2")
        lbl_step2.setStyleSheet("")
        lbl_step2.setText("PLOT")
        lbl_step2.setProperty("role","eyebrow")
        lbl_step2.setToolTip("Step 2: Choose 2D plot type, biological replicate view, waterfall, or multi-panel figure")
        tb_plot.addWidget(lbl_step2)

        tb_plot.addAction("Scatter", lambda: self.create_plot("scatter"))
        tb_plot.addAction("Line", lambda: self.create_plot("line"))
        tb_plot.addAction("Line+Sym", lambda: self.create_plot("line_symbol"))
        tb_plot.addAction("Bar", lambda: self.create_plot("bar"))

        # More Plots dropdown
        btn_more_plots = QToolButton(self)
        btn_more_plots.setText("More Plots ▾")
        btn_more_plots.setToolTip("Additional 2D plot types")
        btn_more_plots.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        mp_menu = QMenu(btn_more_plots)
        mp_menu.addAction("Area Under Curve", lambda: self.create_plot("area"))
        mp_menu.addAction("Horizontal Bar", lambda: self.create_plot("hbar"))
        mp_menu.addAction("Distribution Histogram", lambda: self.create_plot("histogram"))
        mp_menu.addAction("Double Y-Axis (Twin Y)", lambda: self.create_plot("twin_x"))
        mp_menu.addAction("Step Plot", lambda: self.create_plot("step"))
        mp_menu.addAction("Cubic Spline", lambda: self.create_plot("spline"))
        mp_menu.addAction("Function Plot y = f(x)...", self.create_function_plot)
        btn_more_plots.setMenu(mp_menu)
        tb_plot.addWidget(btn_more_plots)

        # Biological & Statistics Plots dropdown
        btn_bio = QToolButton(self)
        btn_bio.setText("🧬 Bio/Stats ▾")
        btn_bio.setToolTip("Biological & clinical replicate comparisons")
        btn_bio.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        b_menu = QMenu(btn_bio)
        b_menu.addAction("📦 Box & Whisker Plot", lambda: self.create_plot("box"))
        b_menu.addAction("📦 Box Plot + Jitter Overlay", lambda: self.create_plot("box_jitter"))
        b_menu.addAction("🎻 Violin Plot", lambda: self.create_plot("violin"))
        b_menu.addAction("🎻 Violin Plot + Jitter Overlay", lambda: self.create_plot("violin_jitter"))
        b_menu.addAction("✨ Jitter / Strip Plot", lambda: self.create_plot("jitter"))
        btn_bio.setMenu(b_menu)
        tb_plot.addWidget(btn_bio)

        # Waterfall Spectroscopy: direct 1-click action (sample available in Samples menu)
        tb_plot.addAction("📉 Waterfall", self.create_waterfall_plot)

        # Multi-Panel Figure 1 Layout Builder dropdown
        btn_figure = QToolButton(self)
        btn_figure.setText("🗂️ Figure 1 ▾")
        btn_figure.setToolTip("Multi-panel publication subplot arrangement with synchronized axes")
        btn_figure.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        fig_menu = QMenu(btn_figure)
        fig_menu.addAction("🗂️ Multi-Panel 2×2 (Figure 1: A, B, C, D)", lambda: self.create_multipanel_figure("grid_2x2"))
        fig_menu.addAction("🗂️ Multi-Panel 1×2 (Side-by-Side: A, B)", lambda: self.create_multipanel_figure("grid_1x2"))
        fig_menu.addAction("🗂️ Multi-Panel 2×1 (Stacked: A, B)", lambda: self.create_multipanel_figure("grid_2x1"))
        btn_figure.setMenu(fig_menu)
        tb_plot.addWidget(btn_figure)

        tb_plot.addAction("+ Layer", self.open_add_layer_dialog)

        # Step 3: Analyze & Style
        tb_plot.addSeparator()
        lbl_step3 = QLabel(" 3. ANALYZE & STYLE ")
        lbl_step3.setObjectName("WorkflowBadge3")
        lbl_step3.setStyleSheet("")
        lbl_step3.setText("ANALYZE")
        lbl_step3.setProperty("role","eyebrow")
        lbl_step3.setToolTip("Step 3: Curve fitting, peak deconvolution, signal smoothing, and publication labeling")
        tb_plot.addWidget(lbl_step3)

        # Fit Wizard dropdown
        btn_fit = QToolButton(self)
        btn_fit.setText("⚡ Fit ▾")
        btn_fit.setToolTip("Linear, polynomial, and non-linear regression wizards")
        btn_fit.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        fit_menu = QMenu(btn_fit)
        fit_menu.addAction("Linear Regression (y = mx + b)", lambda: self.open_fit_wizard("linear"))
        fit_menu.addAction("Dose-Response 4PL (Hill / IC50 / EC50)", lambda: self.open_fit_wizard("hill"))
        fit_menu.addAction("Polynomial Fit (Degree 2)", lambda: self.open_fit_wizard("poly2"))
        fit_menu.addAction("Gaussian Peak Fit", lambda: self.open_fit_wizard("gaussian"))
        fit_menu.addAction("Exponential Growth / Decay", lambda: self.open_fit_wizard("exp"))
        btn_fit.setMenu(fit_menu)
        tb_plot.addWidget(btn_fit)

        tb_plot.addAction("🔍 Peaks", self.open_peak_analysis_wizard)
        tb_plot.addAction("Smoothing", self.open_smoothing_dialog)
        tb_plot.addAction("✏️ Labels", self.open_quick_labels_dialog)

        self.btn_theme_toggle = QToolButton(self)
        self.btn_theme_toggle.setText("🌙 Dark Mode")
        self.btn_theme_toggle.setToolTip("Toggle dark / light theme (Ctrl+T)")
        self.btn_theme_toggle.clicked.connect(self.toggle_theme)
        tb_plot.addWidget(self.btn_theme_toggle)

        # Step 4: Export
        tb_plot.addSeparator()
        lbl_step4 = QLabel(" 4. EXPORT ")
        lbl_step4.setObjectName("WorkflowBadge4")
        lbl_step4.setStyleSheet("")
        lbl_step4.setText("EXPORT")
        lbl_step4.setProperty("role","eyebrow")
        lbl_step4.setToolTip("Step 4: Copy to clipboard or export high-resolution publication figures (PNG, PDF, SVG, TIFF)")
        tb_plot.addWidget(lbl_step4)

        tb_plot.addAction("📋 Copy", self.copy_action)
        tb_plot.addAction("💾 Export", self.export_active_graph)


    def _apply_theme(self, dark: bool):
        self.is_dark_theme = dark
        app = QApplication.instance()
        desired_theme = scaled_stylesheet(DARK_THEME_QSS if dark else LIGHT_THEME_QSS,self.interface_scale)
        if app is not None and (app.styleSheet() != desired_theme or getattr(app,"is_dark_theme",None) != dark):
            app.is_dark_theme = dark
            palette = QPalette()
            for role, value in ((QPalette.ColorRole.Window,"#151b29" if dark else "#f4f6fa"),
                                (QPalette.ColorRole.Base,"#1d2535" if dark else "#ffffff"),
                                (QPalette.ColorRole.Text,"#e6ebf5" if dark else "#202b40"),
                                (QPalette.ColorRole.WindowText,"#e6ebf5" if dark else "#202b40"),
                                (QPalette.ColorRole.Button,"#1d2535" if dark else "#ffffff"),
                                (QPalette.ColorRole.ButtonText,"#e6ebf5" if dark else "#202b40"),
                                (QPalette.ColorRole.Highlight,"#383759" if dark else "#e3e5ff"),
                                (QPalette.ColorRole.HighlightedText,"#b0aaff" if dark else "#4f46e5")):
                palette.setColor(role,QColor(value))
            app.setPalette(palette)
            app.setStyleSheet(desired_theme)
        if hasattr(self, "data_workflow_button"):
            for button, name in ((self.data_workflow_button,"import"),
                                 (self.chart_workflow_button,"chart"),
                                 (self.analyze_workflow_button,"analyze")):
                button.setIcon(icon(name))
            self.act_undo.setIcon(icon("undo"))
            self.act_redo.setIcon(icon("redo"))
            self.navigator_action.setIcon(icon("panel"))
        if hasattr(self, "explorer_widget"):
            self.explorer_widget.populate_tree()
        refresh_icons(self)
        if hasattr(self, "btn_theme_toggle"):
            self.btn_theme_toggle.setText("Light mode" if dark else "Dark mode")

    def toggle_theme(self):
        self._apply_theme(not self.is_dark_theme)

    def _populate_all_views(self):
        """Populates tab workspace from Project workbooks, graphs, and reports."""
        old_views=[self.center_tabs.widget(i) for i in range(self.center_tabs.count())]
        self.center_tabs.clear()
        self.tab_metadata.clear()
        self._last_active_sheet_widget = None
        self._last_active_graph_widget = None
        for graph in self._chart_undo_stacks.keys() - set(self.project.graphs):
            self._chart_undo_stacks.pop(graph).deleteLater()
        for view in old_views:
            view.hide()
            view.deleteLater()

        for wb in self.project.workbooks:
            for sheet in wb.sheets:
                self._add_sheet_view(wb,sheet)
        for graph in self.project.graphs:
            self._add_graph_view(graph)
        for report in self.project.reports:
            self._add_report_view(report)

        self.explorer_widget.set_project(self.project)
        curr_idx = self.center_tabs.currentIndex()
        if curr_idx in self.tab_metadata:
            kind, title, identity, _ = self.tab_metadata[curr_idx]
            self.explorer_widget.highlight_item(kind, title, identity)
        self._update_undo_redo_actions()
        self._update_workflow_actions()

    def _add_sheet_view(self, wb, sheet):
        sw = SpreadsheetWidget(sheet, self, workbook_name=wb.name)
        if getattr(self, "_guided_workspace", False):
            sw.enable_guided_sheet()
        sw.request_plot.connect(self.create_plot)
        sw.request_add_to_active_graph.connect(self.add_selected_columns_to_active_graph)
        sw.data_modified.connect(lambda: self._on_sheet_data_modified(wb.name, sheet.name))
        sw.selection_changed.connect(self._on_sheet_selection_changed)
        sw.request_jump_to_graph.connect(lambda graph_id: self._on_explorer_item_activated("graph", "", graph_id))
        sw.update_linked_graphs(self.project.graphs)
        sw.undo_stack.canUndoChanged.connect(self._update_undo_redo_actions)
        sw.undo_stack.canRedoChanged.connect(self._update_undo_redo_actions)
        if self.zoom_level*self.interface_scale != 1.0:
            sw.set_zoom(self.zoom_level*self.interface_scale)
        idx = self.center_tabs.addTab(sw, icon("sheet"), sheet.name)
        self.tab_metadata[idx] = ("sheet", sheet.name, wb.name, sw)
        return idx

    def _choose_drop_layout(self, source, target):
        from omnigraph.ui.dialogs.chart_drop_dialog import ChartDropDialog

        dialog = ChartDropDialog(source, target.title, self)
        return dialog.choice if dialog.exec() else None

    def _add_worksheet_to_chart(self, workbook, sheet_name, chart_id, layout=""):
        from omnigraph.core.chart_drop import create_drop_figure, worksheet_curves

        target = next((graph for graph in self.project.graphs if graph.id == chart_id), None)
        sheet = self.project.get_worksheet(workbook, sheet_name)
        if target is None or sheet is None:
            return
        choice = layout or self._choose_drop_layout(f"{workbook} / {sheet_name}", target)
        if choice is None:
            return
        if choice == "add":
            self._on_explorer_item_activated("graph", "", chart_id)
            view = self.get_active_graph_widget()
            if view is not None and view.graph_model is target:
                view.add_worksheet_series(workbook, sheet_name)
            return
        draft = GraphModel()
        draft.theme = target.theme
        curves, _ = worksheet_curves(sheet, workbook, draft, "line_symbol")
        try:
            graph = create_drop_figure(self.project, target, curves, choice)
        except ValueError as error:
            QMessageBox.information(self, "Could not create this chart", str(error))
            return
        self.project.graphs.append(graph)
        self._on_explorer_item_activated("graph", graph.title, graph.id)
        self._on_graph_curves_changed()
        self.status_bar.showMessage(f"Created {graph.title}.", 5000)

    def _drop_files_onto_chart(self, paths, target, layout=""):
        paths = [path for path in paths if os.path.isfile(path)]
        if not paths:
            return
        source = os.path.basename(paths[0]) if len(paths) == 1 else f"{len(paths)} data files"
        choice = layout or self._choose_drop_layout(source, target)
        if choice is not None:
            self._show_import_dialog(initial_filepaths=paths, target_graph=target, drop_layout=choice)

    def _add_graph_view(self, graph):
        undo_stack = self._chart_undo_stacks.get(graph)
        if undo_stack is None:
            undo_stack = QUndoStack(self)
            undo_stack.canUndoChanged.connect(self._update_undo_redo_actions)
            undo_stack.canRedoChanged.connect(self._update_undo_redo_actions)
            self._chart_undo_stacks[graph] = undo_stack
        gw = GraphViewWidget(graph, self.project, self, undo_stack=undo_stack)
        gw.coordinates_changed.connect(self._on_mouse_coords)
        gw.request_curve_fit.connect(self.open_fit_wizard)
        gw.labels_changed.connect(self._on_graph_labels_changed)
        gw.curves_changed.connect(self._on_graph_curves_changed)
        gw.request_replace_data.connect(lambda duplicate: self.replace_chart_data(graph, duplicate))
        gw.request_save_chart_setup.connect(lambda: self.save_chart_setup(graph))
        gw.request_jump_to_sheet.connect(lambda s, w: self._on_explorer_item_activated("sheet", s, w))
        gw.set_interface_scale(self.interface_scale)
        if hasattr(self, "zoom_level") and self.zoom_level != 1.0:
            gw.set_zoom(self.zoom_level)
        idx = self.center_tabs.addTab(gw, icon("chart"), graph.title)
        self.tab_metadata[idx] = ("graph", graph.title, graph.id, gw)
        return idx

    def _add_report_view(self, rep):
        rw = ReportViewWidget(rep, self)
        if self.zoom_level*self.interface_scale != 1.0:
            rw.set_zoom(self.zoom_level*self.interface_scale)
        idx = self.center_tabs.addTab(rw, icon("report"), rep.title)
        self.tab_metadata[idx] = ("report", rep.title, rep.id, rw)
        return idx

    def _on_tab_changed(self, index: int):
        self.close_tab_action.setEnabled(index >= 0)
        if hasattr(self,"workspace_stack"):
            self.workspace_stack.setCurrentIndex(0 if self.center_tabs.count() else 1)
        self._update_workflow_actions()
        if index < 0 or index not in self.tab_metadata:
            self._update_undo_redo_actions()
            return

        item_type, item_id, parent_id, widget = self.tab_metadata[index]
        if item_type == "sheet":
            wb = self.project.get_workbook(parent_id)
            sheet = next((s for s in wb.sheets if s.name == item_id), None) if wb else None
            if sheet:
                self.property_widget.set_active_worksheet(sheet)
            sw = widget if isinstance(widget, SpreadsheetWidget) else self.get_active_spreadsheet_widget()
            if sw:
                self._on_sheet_selection_changed(sw.get_selected_column_indexes())
        elif item_type == "graph":
            self._last_active_graph_widget = widget
            widget.refresh_pending_plot()
            self.property_widget.set_active_graph(widget.graph_model)
            if hasattr(self, "act_del_col"):
                self.act_del_col.setToolTip("Delete currently selected column(s)")
        else:
            if hasattr(self, "act_del_col"):
                self.act_del_col.setToolTip("Delete currently selected column(s)")

        self.explorer_widget.highlight_item(item_type, item_id, parent_id)
        self._update_undo_redo_actions()

    def close_current_tab(self):
        self._on_tab_close_requested(self.center_tabs.currentIndex())

    def _on_tab_close_requested(self, index: int):
        if index not in self.tab_metadata:
            return
        _,name,_,view=self.tab_metadata[index]
        if self._last_active_sheet_widget is view:
            self._last_active_sheet_widget = None
        if self._last_active_graph_widget is view:
            self._last_active_graph_widget = None
        with QSignalBlocker(self.center_tabs):
            self.center_tabs.removeTab(index)
        self.tab_metadata.pop(index, None)
        self._on_tabs_moved()
        view.deleteLater()
        self.status_bar.showMessage(f"Closed {name}. Reopen it from the project panel.",4500)

    def _on_explorer_item_activated(self, item_type: str, item_id: str, parent_id: str):
        for tab_idx,meta in self.tab_metadata.items():
            if meta[0] != item_type:
                continue
            if item_type in {"graph", "report"} and parent_id:
                matches = meta[2] == parent_id
            else:
                matches = (meta[1] == item_id or (item_type in {"graph", "report"} and meta[2] == item_id))
                matches = matches and (not parent_id or meta[2] == parent_id)
            if matches:
                self.center_tabs.setCurrentIndex(tab_idx)
                return
        index=None
        if item_type=="sheet":
            for wb in self.project.workbooks:
                if parent_id and wb.name!=parent_id:
                    continue
                sheet=next((sheet for sheet in wb.sheets if sheet.name==item_id),None)
                if sheet:
                    index=self._add_sheet_view(wb,sheet)
                    break
        elif item_type=="graph":
            graph = next((g for g in self.project.graphs
                          if g.id == parent_id or (not parent_id and item_id in (g.id, g.title))), None)
            if graph:
                index=self._add_graph_view(graph)
        elif item_type=="report":
            report = next((r for r in self.project.reports
                           if r.id == parent_id or (not parent_id and item_id in (r.id, r.title))), None)
            if report:
                index=self._add_report_view(report)
        if index is not None:
            self.center_tabs.setCurrentIndex(index)
            self._on_tab_changed(index)

    # --- Project Explorer Context Action Handlers ---

    def _on_explorer_quick_plot(self, sheet_name: str, parent_id: str, plot_type: str):
        self._on_explorer_item_activated("sheet", sheet_name, parent_id)
        self.create_plot(plot_type)

    def _on_explorer_duplicate_sheet(self, sheet_name: str, parent_id: str):
        wb = self.project.get_workbook(parent_id)
        if not wb:
            return
        orig = next((s for s in wb.sheets if s.name == sheet_name), None)
        if not orig:
            return
        base = f"{sheet_name}_copy"
        existing = {s.name for s in wb.sheets}
        new_name = base
        c = 1
        while new_name in existing:
            c += 1
            new_name = f"{base}{c}"
        d = orig.to_dict()
        d["name"] = new_name
        new_sheet = Worksheet.from_dict(d)
        wb.sheets.append(new_sheet)
        self._populate_all_views()
        self._on_explorer_item_activated("sheet", new_sheet.name, wb.name)
        self.status_bar.showMessage(f"Duplicated sheet '{sheet_name}' as '{new_name}'", 3000)

    def _on_explorer_duplicate_graph(self, graph_title: str):
        orig = self.project.get_graph(graph_title)
        if not orig:
            return
        base = f"{graph_title} (Copy)"
        existing = {g.title for g in self.project.graphs}
        new_title = base
        c = 1
        while new_title in existing:
            c += 1
            new_title = f"{graph_title} (Copy {c})"
        d = orig.to_dict()
        d["id"] = str(uuid.uuid4())[:8]
        d["title"] = new_title
        new_g = GraphModel.from_dict(d)
        self.project.graphs.append(new_g)
        self._populate_all_views()
        self._on_explorer_item_activated("graph", new_g.title, new_g.id)
        self.status_bar.showMessage(f"Duplicated graph '{graph_title}' as '{new_title}'", 3000)

    def _on_explorer_export_sheet(self, sheet_name: str, parent_id: str):
        wb = self.project.get_workbook(parent_id)
        if not wb:
            return
        sheet = next((s for s in wb.sheets if s.name == sheet_name), None)
        if not sheet:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Sheet to CSV", f"{sheet_name}.csv", "CSV Files (*.csv);;All Files (*.*)")
        if path:
            try:
                import csv
                with open(path, "w", newline="", encoding="utf-8") as f:
                    writer = csv.writer(f)
                    writer.writerow([c.display_label for c in sheet.columns])
                    num_rows = sheet.row_count()
                    for r in range(num_rows):
                        writer.writerow([c.get_value(r) if c.get_value(r) is not None else "" for c in sheet.columns])
                self.status_bar.showMessage(f"Exported '{sheet_name}' to {path}", 3500)
            except Exception as e:
                QMessageBox.critical(self, "Export Failed", str(e))

    def _on_explorer_export_graph(self, graph_title: str):
        self._on_explorer_item_activated("graph", graph_title, "")
        self.export_active_graph()

    def _on_explorer_export_report(self, report_title: str):
        rep = next((r for r in self.project.reports if r.title == report_title), None)
        if not rep:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Report", f"{report_title}.html", "HTML Files (*.html);;Text Files (*.txt);;All Files (*.*)")
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(rep.html_content)
                self.status_bar.showMessage(f"Exported report to {path}", 3000)
            except Exception as e:
                QMessageBox.critical(self, "Export Failed", str(e))

    def _on_explorer_delete_sheet(self, sheet_name: str, parent_id: str):
        wb = self.project.get_workbook(parent_id)
        if not wb:
            return
        if len(wb.sheets) <= 1:
            QMessageBox.warning(self, "Warning", "Workbook must retain at least one worksheet.")
            return
        reply = QMessageBox.question(
            self, "Confirm Delete",
            f"Are you sure you want to delete worksheet '{sheet_name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            wb.sheets = [s for s in wb.sheets if s.name != sheet_name]
            self._populate_all_views()

    def _on_explorer_delete_graph(self, graph_title: str):
        reply = QMessageBox.question(
            self, "Confirm Delete",
            f"Are you sure you want to delete graph '{graph_title}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.project.graphs = [g for g in self.project.graphs if g.title != graph_title]
            self._populate_all_views()

    def _on_explorer_delete_report(self, report_title: str):
        reply = QMessageBox.question(
            self, "Confirm Delete",
            f"Are you sure you want to delete report '{report_title}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.project.reports = [r for r in self.project.reports if r.title != report_title]
            self._populate_all_views()

    def _on_explorer_rename_sheet(self, sheet_name: str, parent_id: str):
        wb = self.project.get_workbook(parent_id)
        if not wb:
            return
        sheet = next((s for s in wb.sheets if s.name == sheet_name), None)
        if not sheet:
            return
        new_name, ok = QInputDialog.getText(self, "Rename Sheet", "New sheet name:", text=sheet_name)
        if ok and new_name and new_name.strip() and new_name.strip() != sheet_name:
            new_name = new_name.strip()
            if any(s.name == new_name for s in wb.sheets):
                QMessageBox.warning(self, "Rename Failed", f"A sheet named '{new_name}' already exists.")
                return
            sheet.name = new_name
            for g in self.project.graphs:
                for c in g.curves:
                    if c.source_workbook == wb.name and c.source_sheet == sheet_name:
                        c.source_sheet = new_name
            self._populate_all_views()
            self._on_explorer_item_activated("sheet", new_name, wb.name)

    def _on_explorer_rename_graph(self, graph_title: str):
        graph = self.project.get_graph(graph_title)
        if not graph:
            return
        new_title, ok = QInputDialog.getText(self, "Rename Graph", "New graph title:", text=graph_title)
        if ok and new_title and new_title.strip() and new_title.strip() != graph_title:
            new_title = new_title.strip()
            if any(g.title == new_title for g in self.project.graphs if g != graph):
                QMessageBox.warning(self, "Rename Failed", f"A graph named '{new_title}' already exists.")
                return
            graph.title = new_title
            self._populate_all_views()
            self._on_explorer_item_activated("graph", new_title, graph.id)

    def get_active_worksheet(self) -> Optional[Worksheet]:
        idx = self.center_tabs.currentIndex()
        if idx in self.tab_metadata:
            kind, title, workbook, view = self.tab_metadata[idx]
            if kind == "sheet":
                return view.worksheet
            if kind == "graph":
                curve = next((item for item in view.graph_model.curves if not item.is_fit_curve), None)
                if curve:
                    return self.project.get_worksheet(curve.source_workbook, curve.source_sheet)

        # Some worksheet tools can use a sheet even if its tab is closed.
        if self.project.workbooks and self.project.workbooks[0].sheets:
            return self.project.workbooks[0].sheets[0]
        return None

    def get_active_graph(self) -> Optional[GraphModel]:
        widget = self.get_active_graph_widget()
        return widget.graph_model if widget else None

    def get_active_spreadsheet_widget(self) -> Optional[SpreadsheetWidget]:
        idx = self.center_tabs.currentIndex()
        if idx in self.tab_metadata:
            m = self.tab_metadata[idx]
            if m[0] == "sheet":
                self._last_active_sheet_widget = m[3]
                return m[3]
        if hasattr(self, "_last_active_sheet_widget") and self._last_active_sheet_widget is not None:
            return self._last_active_sheet_widget
        for m in self.tab_metadata.values():
            if m[0] == "sheet":
                return m[3]
        return None

    def get_active_graph_widget(self) -> Optional[GraphViewWidget]:
        idx = self.center_tabs.currentIndex()
        if idx in self.tab_metadata:
            m = self.tab_metadata[idx]
            if m[0] == "graph":
                return m[3]
        return None

    def _on_mouse_coords(self, x: float, y: float):
        self.lbl_status_coords.setText(f"X: {x:.5g}  |  Y: {y:.5g}")

    def refresh_active_graph(self):
        gw = self.get_active_graph_widget()
        if gw:
            gw.refresh_plot()

    def refresh_active_spreadsheet(self):
        sw = self.get_active_spreadsheet_widget()
        if sw:
            sw.refresh_view()

    def _on_graph_property_changed(self):
        self.refresh_active_graph()

    def _on_worksheet_property_changed(self):
        self.refresh_active_spreadsheet()

    def _on_sheet_data_modified(self, workbook, sheet):
        self._update_workflow_actions()
        active = self.center_tabs.currentWidget()
        for kind, _, _, view in self.tab_metadata.values():
            if kind == "graph" and any(
                (curve.source_workbook, curve.source_sheet) == (workbook, sheet)
                for curve in view.graph_model.curves
            ):
                view.plot_needs_refresh = True
                if view is active:
                    view.refresh_pending_plot()

    def _on_graph_labels_changed(self):
        gw = self.get_active_graph_widget()
        if gw:
            idx = self.center_tabs.currentIndex()
            if idx in self.tab_metadata and self.tab_metadata[idx][0] == "graph":
                self.center_tabs.setTabText(idx, gw.graph_model.title)
                self.tab_metadata[idx] = ("graph", gw.graph_model.title, gw.graph_model.id, gw)
            self.property_widget.set_active_graph(gw.graph_model)
            self.explorer_widget.set_project(self.project)

    def _on_graph_curves_changed(self):
        gw = self.get_active_graph_widget()
        if gw:
            self.property_widget.set_active_graph(gw.graph_model)
            self.explorer_widget.set_project(self.project)
        for item_type, _, _, view in self.tab_metadata.values():
            if item_type == "sheet":
                view.update_linked_graphs(self.project.graphs)

    def open_action_search(self):
        from omnigraph.ui.dialogs.action_search import ActionSearchDialog

        current = self.center_tabs.currentWidget()
        graph = current if isinstance(current, GraphViewWidget) else None
        sheet = current if isinstance(current, SpreadsheetWidget) else None
        actions = [
            ("Import data…", "excel csv instrument text file", self.import_data),
            ("Open project…", "file workspace", self.open_project),
            ("Save project", "file workspace", self.save_project),
            ("Manage saved presets…", "template chart setup import rename remove", self.manage_saved_presets),
        ]
        if graph:
            actions.extend([
                ("Set axis bounds…", "range minimum maximum limits x y", graph.canvas_widget.edit_axis_bounds),
                ("Edit chart labels…", "title x y axis", self.open_quick_labels_dialog),
                ("Edit series and legend…", "colors labels key", graph._open_legend_editor),
                ("Add text note", "annotation label text", graph._add_text_annotation),
                ("Manage annotations…", "text note line edit remove", graph._manage_annotations),
                ("Choose columns to add…", "worksheet layer data series plot", self.open_add_layer_dialog),
                ("Save chart setup…", "style template preset reuse", lambda: self.save_chart_setup(graph.graph_model)),
                ("Export chart…", "save image png pdf svg", self.export_active_graph),
            ])
        if sheet:
            actions.extend([
                ("Create a line and symbol chart", "plot graph selected columns", lambda: self.create_plot("line_symbol")),
                ("Create chart from saved setup…", "template reuse style preset", self.create_chart_from_active_sheet),
                ("Apply a column formula…", "calculate transform worksheet", self.open_formula_dialog),
                ("Process a signal…", "smooth filter derivative fft", self.open_smoothing_dialog),
            ])
        if graph or sheet:
            actions.extend([
                ("Fit a curve…", "linear regression gaussian model analysis", self.open_fit_wizard),
                ("Find peaks…", "integration baseline analysis", self.open_peak_analysis_wizard),
                ("Explore statistics…", "summary mean compare groups", self.open_statistics_dialog),
            ])
        if self.project.graphs:
            actions.append(("Export multiple charts…", "batch save figures images", self.export_multiple_charts))
        actions.append(("Getting started…", "help tutorial guidance", self.show_getting_started))
        dialog = ActionSearchDialog(actions, self)
        if dialog.exec() and dialog.selected_action:
            dialog.selected_action()

    def open_add_layer_dialog(self):
        gw = self.get_active_graph_widget()
        if gw:
            gw._open_add_layer_dialog()
        else:
            QMessageBox.information(self, "Notice", "Please open or switch to a Graph tab to add layers.")

    def open_quick_labels_dialog(self):
        gw = self.get_active_graph_widget()
        if gw:
            gw._open_edit_labels_dialog()
        else:
            QMessageBox.information(self, "Notice", "Please open or switch to a Graph tab to edit labels.")

    def add_selected_columns_to_active_graph(self, plot_type: str = "line_symbol"):
        """Layers the selected column(s) from the active worksheet onto the active graph."""
        active_graph = self.get_active_graph()
        if active_graph is None and self._last_active_graph_widget is not None:
            active_graph = self._last_active_graph_widget.graph_model
        if active_graph is None:
            active_graph = next((view.graph_model for kind, _, _, view in self.tab_metadata.values()
                                 if kind == "graph"), None)
        if active_graph is None:
            self.create_plot(plot_type)
            return

        sw = self.get_active_spreadsheet_widget()
        if sw is None:
            QMessageBox.information(self, "Choose data to plot", "Open the worksheet whose data you want to add.")
            return
        ws = sw.worksheet
        pairs = ws.plot_column_pairs(sw.get_selected_column_indexes())
        wb_name = sw.workbook_name
        palette = [
            "#0284c7", "#e11d48", "#16a34a", "#d97706", "#7c3aed",
            "#0891b2", "#dc2626", "#475569", "#ea580c", "#2563eb"
        ]
        markers = ["o", "s", "^", "D", "v", "<", ">", "p", "*", "h"]

        added_count = 0
        for x_idx, col_idx in pairs:
            col = ws.get_column(col_idx)
            y_err_idx = ws.find_y_error_column_for(col_idx)

            curve_idx = len(active_graph.curves)
            color = palette[curve_idx % len(palette)]
            marker = markers[curve_idx % len(markers)]

            curve = CurveModel(
                source_workbook=wb_name,
                source_sheet=ws.name,
                x_col_idx=x_idx if x_idx is not None else 0,
                y_col_idx=col_idx,
                y_err_col_idx=y_err_idx,
                label=col.display_label,
                color=color,
                line_style="-",
                line_width=1.5,
                marker=marker if "symbol" in plot_type or plot_type == "scatter" else "none",
                marker_size=6.0,
                plot_type="errorbar" if (y_err_idx is not None or plot_type == "errorbar") else plot_type,
                axis="primary",
                layer_index=0,
                visible=True,
            )
            active_graph.add_curve(curve)
            added_count += 1

        if added_count > 0:
            self.status_bar.showMessage(f"Added {added_count} curve layer(s) to {active_graph.title}", 3000)
            gw = self.get_active_graph_widget()
            if gw and gw.graph_model == active_graph:
                gw.refresh_plot()
                gw.curves_changed.emit()
            else:
                self._on_explorer_item_activated("graph", active_graph.title, active_graph.id)
                gw_now = self.get_active_graph_widget()
                if gw_now:
                    gw_now.refresh_plot()
                    gw_now.curves_changed.emit()
        else:
            QMessageBox.information(self, "Notice", "No Y data columns were selected to layer.")

    # --- Actions ---

    def rename_project(self):
        new_name, ok = QInputDialog.getText(self, "Rename Project", "New project name:", text=self.project.name)
        if ok and new_name and new_name.strip():
            self.project.name = new_name.strip()
            self.setWindowTitle(f"Graffy - {self.project.name}")
            self.explorer_widget.update_header()

    def _load_recent_projects(self) -> list:
        from PyQt6.QtCore import QSettings
        settings = QSettings("Graffy", "Graffy")
        val = settings.value("recent_projects", [])
        if not val:
            # Fallback to legacy OmniGraph recents if available
            old_settings = QSettings("OmniGraph", "OmniGraphStudio")
            val = old_settings.value("recent_projects", [])
        if isinstance(val, list):
            return [p for p in val if os.path.exists(p)]
        return []

    def _add_recent_project(self, path: str):
        if not path or not os.path.exists(path):
            return
        from PyQt6.QtCore import QSettings
        settings = QSettings("Graffy", "Graffy")
        recents = self._load_recent_projects()
        if path in recents:
            recents.remove(path)
        recents.insert(0, path)
        recents = recents[:8]
        settings.setValue("recent_projects", recents)
        self._update_recent_menu()

    def _update_recent_menu(self):
        if not hasattr(self, "menu_recent"):
            return
        self.menu_recent.clear()
        recents = self._load_recent_projects()
        if not recents:
            act = self.menu_recent.addAction("(No recent projects)")
            act.setEnabled(False)
            return
        for i, path in enumerate(recents):
            name = os.path.basename(path)
            self.menu_recent.addAction(f"&{i+1}. {name}", lambda p=path: self.open_recent_project(p))

    def open_recent_project(self, path: str):
        if not self._confirm_pending_changes():
            return
        if not os.path.exists(path):
            QMessageBox.warning(self, "File Not Found", f"Project file not found:\n{path}")
            self._update_recent_menu()
            return
        try:
            self.project = Project.load_from_file(path)
            self.setWindowTitle(f"Graffy - {self.project.name}")
            self._populate_all_views()
            self._add_recent_project(path)
            self._remember_saved_state()
            self.status_bar.showMessage(f"Loaded project: {self.project.name}", 3500)
        except Exception as e:
            QMessageBox.critical(self, "Open Failed", str(e))

    def new_project(self):
        if not self._confirm_pending_changes():
            return
        self.project = Project.create_default("Untitled Project")
        self.setWindowTitle("Graffy - Untitled Project")
        self._populate_all_views()
        self._remember_saved_state()

    def open_project(self):
        if not self._confirm_pending_changes():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open Graffy Project", "", "Graffy Project (*.kgraph);;All Files (*.*)")
        if path:
            try:
                self.project = Project.load_from_file(path)
                self.setWindowTitle(f"Graffy - {self.project.name}")
                self._populate_all_views()
                self._add_recent_project(path)
                self._remember_saved_state()
                self.status_bar.showMessage(f"Loaded project: {self.project.name}", 3500)
            except Exception as e:
                QMessageBox.critical(self, "Open Project Failed", f"Failed to load project file:\n{e}")

    def save_project(self):
        if not self.project.filepath:
            self.save_project_as()
        else:
            try:
                self.project.save_to_file(self.project.filepath)
                self._remember_saved_state()
                self.explorer_widget.update_header()
                self._add_recent_project(self.project.filepath)
                self.status_bar.showMessage(f"Project saved to {self.project.filepath}", 3000)
            except Exception as e:
                QMessageBox.critical(self, "Save Failed", str(e))

    def save_project_as(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save Graffy Project", f"{self.project.name}.kgraph", "Graffy Project (*.kgraph)")
        if path:
            previous_name = self.project.name
            try:
                self.project.name = os.path.splitext(os.path.basename(path))[0]
                self.project.save_to_file(path)
            except Exception as e:
                self.project.name = previous_name
                QMessageBox.critical(self, "Save Failed", str(e))
                return
            else:
                self._remember_saved_state()
                self.setWindowTitle(f"Graffy - {self.project.name}")
                self.explorer_widget.update_header()
                self._add_recent_project(path)
                self.status_bar.showMessage(f"Project saved to {path}", 3000)

    def import_data(self):
        """Opens universal data import dialog with single or multi-file batch support."""
        self._show_import_dialog()

    def _show_import_dialog(self, *, initial_filepaths=None, target_graph=None, plot=False, drop_layout=None):
        dialog = ImportDialog(
            initial_filepaths=initial_filepaths, parent=self,
            active_graph_title=target_graph.title if target_graph and drop_layout in {None, "add"} else None,
            plot_by_default=plot or target_graph is not None,
        )
        if drop_layout is not None:
            dialog.configure_chart_drop(drop_layout)
        if dialog.exec():
            target = target_graph if dialog.add_to_active_graph else None
            if drop_layout in {None, "add"}:
                self._process_imported_results(dialog, target_graph=target)
            else:
                self._process_imported_results(dialog, drop_target=target_graph, drop_layout=drop_layout)

    def _process_imported_results(self, dlg: ImportDialog, target_graph=None, *, drop_target=None, drop_layout=None):
        """Processes single or multi-file batch import results from ImportDialog."""
        results = getattr(dlg, "imported_results", [])
        if not results:
            if dlg.imported_dataframe is not None:
                base_name = os.path.splitext(os.path.basename(dlg.filepath))[0] if dlg.filepath else "Imported"
                ws = Worksheet(name=base_name)
                ws.from_dataframe(dlg.imported_dataframe)
                results = [{"filepath": dlg.filepath, "name": base_name, "dataframe": dlg.imported_dataframe, "worksheet": ws}]
            else:
                return

        dest_mode = getattr(dlg, "destination_mode", "sheets")
        auto_plot = getattr(dlg, "auto_plot", False)
        plot_type = getattr(dlg, "plot_type", "line_symbol")

        imported_sheets = []  # List[Tuple[Worksheet, str]]

        if dest_mode == "workbooks":
            for item in results:
                base_wb_name = item["name"]
                cand_name = base_wb_name
                counter = 1
                while any(w.name == cand_name for w in self.project.workbooks):
                    counter += 1
                    cand_name = f"{base_wb_name}_{counter}"
                new_wb = Workbook(cand_name)
                ws = item["worksheet"]
                new_wb.sheets.append(ws)
                self.project.workbooks.append(new_wb)
                imported_sheets.append((ws, cand_name))

        elif dest_mode == "merge":
            wb = self.project.workbooks[0] if self.project.workbooks else None
            if not wb:
                wb = Workbook("Book1")
                self.project.workbooks.append(wb)

            base_name = f"Merged_{len(results)}_Files"
            merged_name = base_name
            suffix = 2
            while any(sheet.name == merged_name for sheet in wb.sheets):
                merged_name = f"{base_name}_{suffix}"
                suffix += 1
            merged_ws = Worksheet(name=merged_name)
            merged_cols = []
            col_idx = 0
            for item in results:
                ws = item["worksheet"]
                prefix = item["name"]
                for c in ws.columns:
                    col_letter = chr(65 + (col_idx % 26)) if col_idx < 26 else f"C{col_idx+1}"
                    long_n = f"{prefix}_{c.long_name}" if c.long_name else f"{prefix}_{c.name}"
                    merged_cols.append(Column(
                        name=col_letter,
                        long_name=long_n,
                        units=c.units,
                        role=c.role,
                        data=list(c.data),
                    ))
                    col_idx += 1
            merged_ws.columns = merged_cols
            wb.sheets.append(merged_ws)
            imported_sheets.append((merged_ws, wb.name))

        else:  # "sheets" (default)
            wb = self.project.workbooks[0] if self.project.workbooks else None
            if not wb:
                wb = Workbook("Book1")
                self.project.workbooks.append(wb)

            for item in results:
                ws = item["worksheet"]
                base_sname = item["name"]
                cand_name = base_sname
                counter = 1
                while any(s.name == cand_name for s in wb.sheets):
                    counter += 1
                    cand_name = f"{base_sname}_{counter}"
                ws.name = cand_name
                wb.sheets.append(ws)
                imported_sheets.append((ws, wb.name))

        # Auto comparison graph
        created_graph = None
        layout_error = ""
        if auto_plot and imported_sheets:
            first_name = results[0]["name"]
            base_title = f"Comparison - {len(results)} Files" if len(results) > 1 else f"Plot - {first_name}"
            graph_title = base_title
            suffix = 2
            while target_graph is None and self.project.get_graph(graph_title):
                graph_title = f"{base_title} ({suffix})"
                suffix += 1
            created_graph = target_graph or GraphModel(title=graph_title, title_text=graph_title, plot_type=plot_type)
            initial_curve_count = len(created_graph.curves)

            # Palette colors
            from omnigraph.graphing.themes import get_theme_palette
            palette = get_theme_palette("Origin Classic")

            for ws, wb_name in imported_sheets:
                generated_x = ws.column_count() == 1
                ws.add_row_index_for_single_column()
                pairs = ws.plot_column_pairs()
                series = getattr(dlg, "series_choice", "first")
                if series != "all":
                    pairs = pairs[:1] if series == "first" else [
                        (x, y) for x, y in pairs if ("column", y - int(generated_x)) == series
                    ]
                for x_col_idx, y_col_idx in pairs:
                    error = ws.find_y_error_column_for(y_col_idx)
                    created_graph.add_curve(CurveModel(
                        source_workbook=wb_name,
                        source_sheet=ws.name,
                        x_col_idx=x_col_idx,
                        y_col_idx=y_col_idx,
                        y_err_col_idx=error,
                        label=ws.name if len(imported_sheets) > 1 and len(pairs) == 1
                        else ws.columns[y_col_idx].display_label,
                        color=palette[len(created_graph.curves) % len(palette)],
                        plot_type="errorbar" if error is not None else plot_type,
                    ))

            if drop_target is not None:
                from omnigraph.core.chart_drop import create_drop_figure

                try:
                    created_graph = create_drop_figure(self.project, drop_target, created_graph.curves, drop_layout)
                except ValueError as error:
                    layout_error = str(error)
                    created_graph = None
            elif len(created_graph.curves) == initial_curve_count:
                created_graph = None
            if created_graph is not None and target_graph is None:
                self.project.graphs.append(created_graph)

        self.explorer_widget.set_project(self.project)

        if created_graph:
            self._on_explorer_item_activated("graph", created_graph.title, created_graph.id)
            if target_graph is not None:
                self.refresh_active_graph()
            self._on_graph_curves_changed()
        elif imported_sheets:
            first_ws, first_wb = imported_sheets[0]
            self._on_explorer_item_activated("sheet", first_ws.name, first_wb)

        if layout_error:
            self.status_bar.showMessage("Data imported as worksheets.", 6000)
            QMessageBox.information(self, "Data imported without a chart", layout_error)
        elif auto_plot and not created_graph:
            self.status_bar.showMessage("Data imported. The chosen series was unavailable, so no chart was created.", 6000)
        else:
            self.status_bar.showMessage("Data imported and plotted." if created_graph else "Data imported.", 4000)

    def import_into_chart(self):
        self._show_import_dialog(target_graph=self.get_active_graph(), plot=True)

    def manage_saved_presets(self):
        from omnigraph.ui.dialogs.saved_presets_dialog import SavedPresetsDialog

        SavedPresetsDialog(self).exec()

    def save_chart_setup(self, graph):
        from omnigraph.core.plot_editing import chart_setup
        from omnigraph.ui.saved_settings import load_settings, store_settings

        try:
            setup = chart_setup(graph, self.project)
        except ValueError as error:
            QMessageBox.information(self, "Save chart setup", str(error))
            return
        name, confirmed = QInputDialog.getText(self, "Save chart setup", "Setup name", text=graph.title)
        name = name.strip()
        if not confirmed or not name:
            return
        setups = load_settings("charts/setups")
        if name in setups and QMessageBox.question(
            self, "Replace chart setup?", f"Replace the saved setup “{name}”?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        setups[name] = setup
        store_settings("charts/setups", setups)
        self.status_bar.showMessage(f"Saved chart setup “{name}”.", 4000)

    def create_chart_from_active_sheet(self):
        view = self.get_active_spreadsheet_widget()
        if view is None:
            self.status_bar.showMessage("Open a worksheet to create a chart from a saved setup.", 4000)
            return
        self.create_chart_from_setup(view.workbook_name, view.worksheet.name)

    def create_chart_from_setup(self, workbook, sheet_name):
        from omnigraph.core.plot_editing import chart_setup_mappings, rebind_chart_data
        from omnigraph.ui.dialogs.replace_data_dialog import ReplaceDataDialog
        from omnigraph.ui.saved_settings import load_settings

        sheet = self.project.get_worksheet(workbook, sheet_name)
        if sheet is None or not sheet.column_count():
            return
        setups = load_settings("charts/setups")
        if not setups:
            QMessageBox.information(self, "Chart from saved setup",
                                    "Open a chart and choose Data → Save as chart setup first.")
            return
        selected, confirmed = QInputDialog.getItem(
            self, "Chart from saved setup", "Setup", sorted(setups, key=str.casefold), editable=False,
        )
        if not confirmed:
            return
        setup = setups[selected]
        graph = GraphModel.from_dict(setup["style"])
        mappings = chart_setup_mappings(setup, workbook, sheet)
        if not mappings:
            dialog = ReplaceDataDialog(
                self.project, graph, duplicate=True, parent=self,
                source=(workbook, sheet_name), column_specs=setup["columns"],
            )
            if not dialog.exec():
                return
            mappings = dialog.mappings
        base_title = f"{mappings[0][1]} — {selected}"
        title = base_title
        suffix = 2
        while self.project.get_graph(title):
            title = f"{base_title} ({suffix})"
            suffix += 1
        new_graph = rebind_chart_data(graph, mappings, copy_title=title)
        new_graph.title_text = mappings[0][1]
        self.project.graphs.append(new_graph)
        self._on_explorer_item_activated("graph", title, new_graph.id)
        self._on_graph_curves_changed()

    def replace_chart_data(self, graph, duplicate=False):
        from omnigraph.core.plot_editing import rebind_chart_data
        from omnigraph.ui.dialogs.replace_data_dialog import ReplaceDataDialog

        dialog = ReplaceDataDialog(self.project, graph, duplicate=duplicate, parent=self)
        if not dialog.exec():
            return
        copy_title = None
        if duplicate:
            base_title = f"{graph.title} (copy)"
            copy_title = base_title
            index = 2
            while self.project.get_graph(copy_title):
                copy_title = f"{base_title} {index}"
                index += 1
        result = rebind_chart_data(graph, dialog.mappings, copy_title=copy_title)
        if duplicate:
            self.project.graphs.append(result)
            self._on_explorer_item_activated("graph", result.title, result.id)
        else:
            self.refresh_active_graph()
        self._on_graph_curves_changed()
        self.status_bar.showMessage("Chart copy created" if duplicate else "Chart data replaced", 4000)

    def export_multiple_charts(self):
        from omnigraph.graphing.plot_manager import PlotManager
        from omnigraph.ui.dialogs.item_selection import choose_items

        graphs = list(self.project.graphs)
        if not graphs:
            QMessageBox.information(self, "Export multiple charts", "Create a chart first.")
            return
        selected = choose_items(
            self, "Export multiple charts", "Select the charts to save with the same format and size.",
            "Choose export settings", [graph.title for graph in graphs], range(len(graphs)),
        )
        if selected:
            graphs = [graphs[index] for index in selected]
            manager = PlotManager(graphs[0], self.project)
            manager.render()
            ExportDialog(manager, self, batch_graphs=graphs).exec()

    def export_active_graph(self):
        gw = self.get_active_graph_widget()
        if gw:
            dlg = ExportDialog(gw.canvas_widget.plot_manager, self)
            dlg.exec()
        else:
            QMessageBox.information(self, "Notice", "Please open or switch to a Graph tab to export.")

    def copy_active_graph(self):
        gw = self.get_active_graph_widget()
        if gw:
            gw._copy_to_clipboard()
        else:
            QMessageBox.information(self, "Notice", "Please select a Graph tab to copy.")

    def add_column_to_active_sheet(self):
        sw = self.get_active_spreadsheet_widget()
        if sw:
            sw.add_column()
        else:
            ws = self.get_active_worksheet()
            if ws:
                ws.add_column()
        self.explorer_widget.set_project(self.project)
        self._update_undo_redo_actions()

    def _on_sheet_selection_changed(self, col_indices: list):
        self._update_workflow_actions()
        if not hasattr(self, "act_del_col"):
            return
        sw = self.get_active_spreadsheet_widget()
        if not sw or not col_indices:
            self.act_del_col.setToolTip("Delete currently selected column(s)")
            return
        if len(col_indices) == 1:
            col = sw.worksheet.get_column(col_indices[0])
            if col:
                col_name_label = f"'{col.name}: {col.display_label}'" if col.display_label and col.display_label != col.name else f"'{col.name}'"
                self.act_del_col.setToolTip(f"Delete column {col_name_label} (Shift+Del)")
        else:
            names = [sw.worksheet.get_column(c).name for c in col_indices if sw.worksheet.get_column(c)]
            self.act_del_col.setToolTip(f"Delete {len(col_indices)} selected columns ({', '.join(names)}) (Shift+Del)")

    def delete_selected_columns_from_active_sheet(self, *args, confirm: Optional[bool] = None):
        sw = self.get_active_spreadsheet_widget()
        if sw:
            if self.center_tabs.currentWidget() != sw:
                self.center_tabs.setCurrentWidget(sw)
                QApplication.processEvents()
            sw.delete_selected_columns(confirm=confirm)
        else:
            ws = self.get_active_worksheet()
            if ws and ws.column_count() > 1:
                last_col = ws.columns[-1]
                should_prompt = confirm
                if should_prompt is None:
                    is_offscreen_unmocked = (
                        os.environ.get("QT_QPA_PLATFORM") == "offscreen"
                        and inspect.isbuiltin(QMessageBox.question)
                    )
                    should_prompt = not is_offscreen_unmocked
                if should_prompt:
                    reply = QMessageBox.question(
                        self,
                        "Confirm Delete Column",
                        f"Delete column '{last_col.name}: {last_col.display_label}' from sheet '{ws.name}'?\n\nThis action cannot be undone.",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No,
                    )
                    if reply != QMessageBox.StandardButton.Yes:
                        if hasattr(self, "status_bar") and self.status_bar:
                            self.status_bar.showMessage("Column deletion cancelled", 3000)
                        return
                ws.remove_column(ws.column_count() - 1)
                if hasattr(self, "status_bar") and self.status_bar:
                    self.status_bar.showMessage(f"Deleted column '{last_col.name}' from sheet '{ws.name}'", 3000)
        self.explorer_widget.set_project(self.project)
        self._update_undo_redo_actions()

    def set_active_column_role(self, role: ColumnRole):
        sw = self.get_active_spreadsheet_widget()
        if sw:
            sw.set_selected_column_role(role)
            self._update_undo_redo_actions()

    def _active_undo_view(self):
        view = self.center_tabs.currentWidget()
        if isinstance(view, GraphViewWidget) and view.undo_stack.count():
            return view
        return self.get_active_spreadsheet_widget()

    def undo_action(self, *args):
        view = self._active_undo_view()
        if view is None or not view.undo_stack.canUndo():
            self.status_bar.showMessage("Nothing to undo.", 2000)
            return
        description = view.undo_stack.undoText()
        view.undo()
        self._update_undo_redo_actions()
        self.status_bar.showMessage(f"Undid: {description}", 3000)

    def redo_action(self, *args):
        view = self._active_undo_view()
        if view is None or not view.undo_stack.canRedo():
            self.status_bar.showMessage("Nothing to redo.", 2000)
            return
        description = view.undo_stack.redoText()
        view.redo()
        self._update_undo_redo_actions()
        self.status_bar.showMessage(f"Redid: {description}", 3000)

    def _update_undo_redo_actions(self, *args):
        view = self._active_undo_view()
        stack = view.undo_stack if view is not None else None
        for action, button, enabled, description, shortcut in (
            ("act_undo", "btn_undo", bool(stack and stack.canUndo()), stack.undoText() if stack else "", "Ctrl+Z"),
            ("act_redo", "btn_redo", bool(stack and stack.canRedo()), stack.redoText() if stack else "", "Ctrl+Y"),
        ):
            label = "Undo" if action == "act_undo" else "Redo"
            if description:
                label = f"{label}: {description}"
            if hasattr(self, button):
                control = getattr(self, button)
                control.setEnabled(enabled)
                control.setToolTip(f"{label} ({shortcut})")
            if hasattr(self, action):
                getattr(self, action).setEnabled(enabled)

    def set_interface_scale(self,scale,persist=True):
        self.interface_scale=round(max(.8,min(2.0,float(scale))),2)
        app=QApplication.instance()
        if app is not None:
            base=getattr(app,"_graffy_base_ui_font",None)
            if base is None:
                from PyQt6.QtGui import QFont
                base=QFont(app.font())
                app._graffy_base_ui_font=base
            from PyQt6.QtGui import QFont
            font=QFont(base)
            font.setPointSizeF(max(6,base.pointSizeF()*self.interface_scale))
            app.setFont(font)
        self._apply_theme(self.is_dark_theme)
        from PyQt6.QtWidgets import QAbstractButton
        for control in self.findChildren(QToolBar)+self.findChildren(QAbstractButton):
            base_size=getattr(control,"_base_ui_icon_size",None)
            if base_size is None:
                base_size=control.iconSize()
                control._base_ui_icon_size=base_size
            control.setIconSize(QSize(round(base_size.width()*self.interface_scale),round(base_size.height()*self.interface_scale)))
        self.interface_scale_combo.blockSignals(True)
        self.interface_scale_combo.setCurrentIndex(self.interface_scale_combo.findData(self.interface_scale))
        self.interface_scale_combo.blockSignals(False)
        for i in range(self.center_tabs.count()):
            view=self.center_tabs.widget(i)
            if isinstance(view, GraphViewWidget):
                view.set_interface_scale(self.interface_scale)
            elif hasattr(view, "set_zoom"):
                view.set_zoom(self.zoom_level * self.interface_scale)
        self._adapt_workspace_toolbar()
        if persist:
            QSettings("Graffy","Graffy").setValue("ui/interface_scale",self.interface_scale)

    def zoom_in(self):
        self.set_zoom_level(self.zoom_level + 0.1)

    def zoom_out(self):
        self.set_zoom_level(self.zoom_level - 0.1)

    def reset_zoom(self):
        self.set_zoom_level(1.0)

    def set_zoom_level(self, level: float):
        self.zoom_level = round(max(0.7, min(level, 2.0)), 2)
        for i in range(self.center_tabs.count()):
            w = self.center_tabs.widget(i)
            if hasattr(w, "set_zoom"):
                w.set_zoom(self.zoom_level if isinstance(w,GraphViewWidget) else self.zoom_level*self.interface_scale)
        if hasattr(self, "status_bar") and self.status_bar:
            self.status_bar.showMessage(f"Zoom: {int(self.zoom_level * 100)}%", 2000)

    def cut_action(self):
        sw = self.get_active_spreadsheet_widget()
        if sw:
            sw.copy_selection()
            sw.clear_selection()

    def copy_action(self):
        gw = self.get_active_graph_widget()
        if gw:
            gw._copy_to_clipboard()
            return
        sw = self.get_active_spreadsheet_widget()
        if sw:
            sw.copy_selection()

    def paste_action(self):
        sw = self.get_active_spreadsheet_widget()
        if sw:
            sw.paste_selection()

    def delete_action(self):
        sw = self.get_active_spreadsheet_widget()
        if sw:
            sw.clear_selection()

    def open_formula_dialog(self):
        ws = self.get_active_worksheet()
        sw = self.get_active_spreadsheet_widget()
        if ws and sw:
            col_idx = sw.get_selected_column_index()
            dlg = FormulaDialog(ws, col_idx, undo_stack=sw.undo_stack, parent=self)
            if dlg.exec():
                sw.refresh_view()

    def open_statistics_dialog(self):
        view = self.center_tabs.currentWidget()
        if isinstance(view, SpreadsheetWidget):
            workbook_name = self.tab_metadata[self.center_tabs.currentIndex()][2]
            sheet = view.worksheet
        elif isinstance(view, GraphViewWidget):
            curve = next((curve for curve in view.graph_model.curves if not curve.is_fit_curve), None)
            if curve is None:
                return
            workbook_name = curve.source_workbook
            sheet = self.project.get_worksheet(workbook_name, curve.source_sheet)
        else:
            return
        if sheet is None:
            return
        dialog = StatsDialog(sheet.columns, self, source=f"{workbook_name} / {sheet.name}")
        if dialog.exec() and dialog.saved_report is not None:
            self.project.reports.append(dialog.saved_report)
            self._show_analysis_result(len(self.project.reports) - 1)

    def quick_fill_column(self, fill_type: str):
        sw = self.get_active_spreadsheet_widget()
        if sw:
            col_idx = sw.get_selected_column_index()
            sw._fill_col(col_idx, fill_type)

    def new_sheet(self):
        if not self.project.workbooks:
            self.project.workbooks.append(Workbook("Book1"))
        wb = self.project.workbooks[0]
        ws = wb.add_sheet()
        self.explorer_widget.set_project(self.project)
        self._on_explorer_item_activated("sheet", ws.name, wb.name)

    def new_graph(self):
        title = f"Graph{len(self.project.graphs) + 1}"
        g = GraphModel(title=title)
        self.project.graphs.append(g)
        self.explorer_widget.set_project(self.project)
        self._on_explorer_item_activated("graph", g.title, g.id)

    def create_plot(self, plot_type: str):
        """Create a chart from the resolved worksheet selection."""
        sw = self.get_active_spreadsheet_widget()
        if sw is None:
            QMessageBox.information(self, "Choose data to plot", "Open a worksheet with data before creating a chart.")
            return
        ws = sw.worksheet
        selected_cols = sw.get_selected_column_indexes()

        wb_name = self.project.workbooks[0].name
        for wb in self.project.workbooks:
            if ws in wb.sheets:
                wb_name = wb.name
                break

        pairs = ws.plot_column_pairs(selected_cols)
        if not pairs:
            QMessageBox.information(self, "Choose Data to Plot", "Select at least one Y column to create a chart.")
            return
        target_y_indices = [y for _, y in pairs]

        # Create new Graph
        graph_title = f"Graph{len(self.project.graphs) + 1}"
        graph = GraphModel(title=graph_title, plot_type=plot_type)

        # Palette colors for distinct series
        from omnigraph.graphing.themes import get_theme_palette
        palette = get_theme_palette(graph.theme or "Origin Classic")

        primary_x_idx = None

        # Build curves for each target Y column
        for curve_idx, (x_idx, col_idx) in enumerate(pairs):
            col = ws.get_column(col_idx)
            if not col:
                continue

            if primary_x_idx is None:
                primary_x_idx = x_idx

            # Find matching Y Error bar column if present
            y_err_idx = ws.find_y_error_column_for(col_idx)

            curve_color = palette[curve_idx % len(palette)]
            curve = CurveModel(
                source_workbook=wb_name,
                source_sheet=ws.name,
                x_col_idx=x_idx,
                y_col_idx=col_idx,
                y_err_col_idx=y_err_idx,
                label=col.display_label,
                color=curve_color,
                plot_type="errorbar" if (y_err_idx is not None or plot_type == "errorbar") else plot_type,
            )

            # Secondary axis if twin_x
            if plot_type == "twin_x" and curve_idx >= 1:
                curve.axis = "secondary"

            graph.add_curve(curve)

        # Set axis titles from columns
        if primary_x_idx is not None:
            xcol = ws.get_column(primary_x_idx)
            if xcol:
                graph.x_title = xcol.display_label

        if target_y_indices:
            first_ycol = ws.get_column(target_y_indices[0])
            if first_ycol:
                if len(target_y_indices) == 1:
                    graph.y_title = first_ycol.display_label
                else:
                    u = first_ycol.units
                    if u and all(ws.get_column(yi) and ws.get_column(yi).units == u for yi in target_y_indices):
                        graph.y_title = f"{first_ycol.display_label.split('(')[0].strip()} [{u}]" if '(' in first_ycol.display_label else f"Value [{u}]"
                    else:
                        graph.y_title = first_ycol.display_label

        # Ensure legend is enabled when multiple curves are present
        if len(graph.curves) > 1:
            graph.legend_show = True

        self.project.graphs.append(graph)
        self._on_explorer_item_activated("graph", graph.title, graph.id)
        self._on_graph_curves_changed()

    def create_waterfall_plot(self):
        """Creates a stacked waterfall plot with auto-stagger offsets for analytical/spectroscopy series."""
        sw = self.get_active_spreadsheet_widget()
        if sw is None:
            QMessageBox.information(self, "Choose data to plot", "Open a worksheet with data before creating a chart.")
            return
        ws = sw.worksheet
        selected_cols = sw.get_selected_column_indexes()

        wb_name = self.project.workbooks[0].name
        for wb in self.project.workbooks:
            if ws in wb.sheets:
                wb_name = wb.name
                break

        pairs = ws.plot_column_pairs(selected_cols)
        if not pairs:
            QMessageBox.information(self, "Choose Data to Plot", "Select at least one Y column to create a chart.")
            return

        graph_title = f"Waterfall {len(self.project.graphs) + 1}"
        graph = GraphModel(
            title=graph_title,
            plot_type="line",
            waterfall_enabled=True,
            waterfall_y_step=20.0,
            waterfall_x_step=0.0,
            waterfall_baseline=False,
        )

        from omnigraph.graphing.themes import get_theme_palette
        palette = get_theme_palette(graph.theme or "Origin Classic")

        primary_x_idx = None
        for curve_idx, (x_idx, col_idx) in enumerate(pairs):
            col = ws.get_column(col_idx)
            if not col:
                continue
            if primary_x_idx is None:
                primary_x_idx = x_idx

            curve = CurveModel(
                source_workbook=wb_name,
                source_sheet=ws.name,
                x_col_idx=x_idx,
                y_col_idx=col_idx,
                label=col.display_label,
                color=palette[curve_idx % len(palette)],
                line_width=1.8,
                plot_type="line",
            )
            graph.add_curve(curve)

        if primary_x_idx is not None and ws.get_column(primary_x_idx):
            graph.x_title = ws.get_column(primary_x_idx).display_label
        graph.y_title = "Intensity / Absorbance (Offset)"

        self.project.graphs.append(graph)
        self._on_explorer_item_activated("graph", graph.title, graph.id)
        self._on_graph_curves_changed()
        self.status_bar.showMessage(f"Created Stacked Waterfall plot with {len(graph.curves)} curves!", 4000)

    def create_multipanel_figure(self, layout_mode: str = "grid_2x2"):
        """
        Creates a publication-ready multi-panel "Figure 1" layout (grid_1x2, grid_2x1, grid_2x2).
        Automatically assigns curve layers to subplots with publication autograph labels ((A), (B), (C), (D)).
        """
        sw = self.get_active_spreadsheet_widget()
        if sw is None:
            QMessageBox.information(self, "Choose data to plot", "Open a worksheet with data before creating a chart.")
            return
        ws = sw.worksheet
        selected_cols = sw.get_selected_column_indexes()

        wb_name = self.project.workbooks[0].name
        for wb in self.project.workbooks:
            if ws in wb.sheets:
                wb_name = wb.name
                break

        pairs = ws.plot_column_pairs(selected_cols)
        if not pairs:
            QMessageBox.information(self, "Choose Data to Plot", "Select at least one Y column to create a chart.")
            return

        target_y_indices = [y for _, y in pairs]

        graph_title = f"Figure {len(self.project.graphs) + 1} ({layout_mode})"
        graph = GraphModel(title=graph_title, plot_type="line_symbol", layout_mode=layout_mode, sync_axes=True)

        from omnigraph.graphing.themes import get_theme_palette
        palette = get_theme_palette(graph.theme or "Origin Classic")

        n_panels = 4 if layout_mode in ("grid_2x2", "figure_1") else 2

        primary_x_idx = None
        for i, (x_idx, col_idx) in enumerate(pairs):
            col = ws.get_column(col_idx)
            if not col:
                continue
            if primary_x_idx is None:
                primary_x_idx = x_idx
            y_err_idx = ws.find_y_error_column_for(col_idx)

            curve = CurveModel(
                source_workbook=wb_name,
                source_sheet=ws.name,
                x_col_idx=x_idx,
                y_col_idx=col_idx,
                y_err_col_idx=y_err_idx,
                label=col.display_label,
                color=palette[i % len(palette)],
                plot_type="errorbar" if y_err_idx is not None else "line_symbol",
                layer_index=i % n_panels,
            )
            graph.add_curve(curve)

        # Fallback if fewer curves than panels: create panels from the available data
        if len(graph.curves) < n_panels and len(graph.curves) > 0:
            base_curve = graph.curves[0]
            for extra_panel in range(len(graph.curves), n_panels):
                clone = CurveModel(
                    source_workbook=base_curve.source_workbook,
                    source_sheet=base_curve.source_sheet,
                    x_col_idx=base_curve.x_col_idx,
                    y_col_idx=base_curve.y_col_idx,
                    y_err_col_idx=base_curve.y_err_col_idx,
                    label=f"{base_curve.label} (Panel {chr(65 + extra_panel)})",
                    color=palette[extra_panel % len(palette)],
                    plot_type=base_curve.plot_type,
                    layer_index=extra_panel,
                )
                graph.add_curve(clone)

        if primary_x_idx is not None and ws.get_column(primary_x_idx):
            graph.x_title = ws.get_column(primary_x_idx).display_label
        if target_y_indices and ws.get_column(target_y_indices[0]):
            graph.y_title = ws.get_column(target_y_indices[0]).display_label
        lower_y = ws.get_column(target_y_indices[1 if len(target_y_indices) > 1 else 0])
        if lower_y:
            graph.y_bottom_title = lower_y.display_label

        self.project.graphs.append(graph)
        self._on_explorer_item_activated("graph", graph.title, graph.id)
        self._on_graph_curves_changed()
        self.status_bar.showMessage(f"Created Multi-Panel {layout_mode} layout with {len(graph.curves)} curves!", 4000)


    def create_function_plot(self):
        """Plot a mathematical function y = f(x) directly."""
        expr, ok = QInputDialog.getText(
            self,
            "Function Plot y = f(x)",
            "Enter function expression f(x):\n(e.g., sin(2*pi*x) * exp(-0.2*x))",
            text="sin(x) * exp(-0.1 * x)",
        )
        if ok and expr:
            # Create a dedicated function sheet
            wb = self.project.workbooks[0]
            ws = Worksheet(name=f"Func_{len(wb.sheets)}")
            col_x = Column(name="A", long_name="x", role=ColumnRole.X)
            col_x.fill_sequence(start=-10.0, step=0.1, count=201)
            col_y = Column(name="B", long_name=f"f(x) = {expr}", role=ColumnRole.Y)
            ws.columns = [col_x, col_y]

            # Replace only the variable x, not the "x" inside names such as exp or max
            try:
                ws.apply_formula(1, re.sub(r"\bx\b", "col('A')", expr))
            except Exception as e:
                QMessageBox.critical(self, "Function Evaluation Error", str(e))
                return
            # Added only once it works, so a mistyped function leaves no empty sheet behind
            wb.sheets.append(ws)

            # Plot
            graph = GraphModel(title=f"FuncPlot_{len(self.project.graphs) + 1}", plot_type="line")
            graph.x_title = "x"
            graph.y_title = f"y = {expr}"
            graph.title_text = f"Function Plot: {expr}"
            curve = CurveModel(
                source_workbook=wb.name,
                source_sheet=ws.name,
                x_col_idx=0,
                y_col_idx=1,
                label=f"f(x) = {expr}",
                color="#0284c7",
                line_style="-",
                line_width=2.0,
                marker="none",
                plot_type="line",
            )
            graph.add_curve(curve)
            self.project.graphs.append(graph)
            self._populate_all_views()
            self._on_explorer_item_activated("graph", graph.title, graph.id)

    def _show_analysis_result(self, previous_report_count):
        self.refresh_active_graph()
        self._on_graph_curves_changed()
        self.explorer_widget.set_project(self.project)
        if len(self.project.reports) > previous_report_count:
            report = self.project.reports[-1]
            self._on_explorer_item_activated("report", report.title, report.id)

    def open_fit_wizard(self, fit_type: str = "linear"):
        active_graph = self.get_active_graph()
        active_ws = self.get_active_worksheet()
        view = self.get_active_graph_widget()
        curve_ids = {c.id for c in active_graph.curves} if active_graph else set()
        annotation_ids = {id(a) for a in active_graph.annotations} if active_graph else set()
        report_count = len(self.project.reports)

        dlg = FitDialog(
            project=self.project,
            active_graph=active_graph,
            active_worksheet=active_ws,
            initial_fit_type=fit_type,
            parent=self,
        )
        if dlg.exec():
            if view is not None and view.graph_model is active_graph:
                view.record_added_fit_overlays(curve_ids, annotation_ids)
            self._show_analysis_result(report_count)

    def open_peak_analysis_wizard(self):
        report_count = len(self.project.reports)
        graph = self.get_active_graph()
        view = self.get_active_graph_widget()
        before = {id(annotation) for annotation in graph.annotations} if graph else set()
        dlg = PeakAnalysisDialog(project=self.project, active_graph=graph, parent=self,
                                 active_worksheet=self.get_active_worksheet())
        if dlg.exec():
            if view is not None and view.graph_model is graph:
                view.record_added_peak_notes(before)
            self._show_analysis_result(report_count)

    def open_smoothing_dialog(self):
        ws = self.get_active_worksheet()
        if not ws:
            return
        sw = self.get_active_spreadsheet_widget()
        col_idx = sw.get_selected_column_index() if sw else 1
        from copy import deepcopy
        from omnigraph.core.undo_manager import WorksheetSnapshotCommand

        before = deepcopy(ws.to_dict())
        dlg = SmoothDialog(ws, selected_col_idx=col_idx, parent=self)
        if dlg.exec() and sw:
            sw.undo_stack.push(WorksheetSnapshotCommand(
                ws, before, ws.to_dict(), "Process signal", callback=sw.refresh_view,
            ))
            self.status_bar.showMessage("Signal processed. Use Undo to restore the previous data.", 5000)

    def load_sample(self, sample_name: str):
        if not self._confirm_pending_changes():
            return
        if sample_name == "spectroscopy":
            self.project = SampleProjects.create_spectroscopy_sample()
        elif sample_name == "kinetics":
            self.project = SampleProjects.create_enzyme_kinetics_sample()
        elif sample_name == "dose_response":
            self.project = SampleProjects.create_dose_response_sample()
        elif sample_name == "dual_axis":
            self.project = SampleProjects.create_dual_axis_sample()
        elif sample_name == "waterfall":
            self.project = SampleProjects.create_waterfall_sample()
        elif sample_name == "bio_stats":
            self.project = SampleProjects.create_bio_stats_sample()

        self.setWindowTitle(f"Graffy - {self.project.name}")
        self._populate_all_views()
        self._remember_saved_state()

    def open_update_dialog(self):
        """Opens the software update checker dialog."""
        from omnigraph.ui.dialogs.update_dialog import UpdateDialog
        dlg = UpdateDialog(self, auto_check=True)
        dlg.exec()

    def check_updates_in_background(self):
        from omnigraph.core.updater import get_check_on_startup
        from omnigraph.ui.dialogs.update_dialog import UpdateWorker
        if not get_check_on_startup():
            return
        previous = getattr(self, "_update_worker", None)
        if previous is not None and previous.isRunning():
            return
        self._update_worker = UpdateWorker(parent=QApplication.instance())
        self._update_worker.result_ready.connect(self._notify_update)
        self._update_worker.start()

    def _notify_update(self, info):
        if info.error or not info.is_newer:
            return
        if getattr(self, "_notified_update", None) == info.latest_version:
            return
        self._notified_update = info.latest_version
        self._available_update=info
        self.update_banner_label.setText(f"New update available — Graffy {info.latest_version}. Save your work before installing.")
        self.update_banner.show()

    def _open_available_update(self):
        info=getattr(self,"_available_update",None)
        if info is None:
            return
        from omnigraph.ui.dialogs.update_dialog import UpdateDialog
        dlg=UpdateDialog(self,auto_check=False)
        dlg._on_update_result(info)
        dlg.exec()

    def wait_for_update_check(self):
        worker = getattr(self, "_update_worker", None)
        if worker is not None:
            worker.wait()

    def _show_about(self):
        from omnigraph.ui.styles.app_icon import render_graffy_pixmap, get_app_icon
        msg = QMessageBox(self)
        msg.setWindowTitle("About Graffy")
        msg.setWindowIcon(get_app_icon())
        msg.setIconPixmap(render_graffy_pixmap(64))
        msg.setText("<h3>Graffy</h3><b>Intuitive Scientific Graphing & Data Analysis Suite</b>")
        msg.setInformativeText(
            "Licensed under GNU GPL version 3. Source code: github.com/MrDotTickles/Graffy. "
            "Dependency licenses and privacy information are included with the app.\n\n"
            "Graffy delivers scientific "
            "2D graphing, linear and non-linear regression, peak deconvolution, "
            "signal smoothing, and statistical hypothesis testing.\n\n"
            "Built with PyQt6, Matplotlib, and SciPy."
        )
        msg.setStandardButtons(QMessageBox.StandardButton.Ok)
        msg.exec()
