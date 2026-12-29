from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox
from qgis.core import Qgis, QgsMessageLog

from .hpc_survey_dialog import HPCSurveyDialog, qt_exec


class HPCSurveyPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.action_self_test = None
        self.dialog = None

    def initGui(self):
        self.action = QAction(
            QIcon(),
            "HPC Level Survey Analyzer",
            self.iface.mainWindow(),
        )
        self.action.setToolTip("Open HPC Level Survey Analyzer")
        self.action.triggered.connect(self.run)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToVectorMenu("&HPC Level Survey", self.action)

        self.action_self_test = QAction(
            QIcon(),
            "Arithmetic Self-Test",
            self.iface.mainWindow(),
        )
        self.action_self_test.setToolTip("Run the levelling arithmetic regression checks")
        self.action_self_test.triggered.connect(self.run_self_test)
        self.iface.addPluginToVectorMenu("&HPC Level Survey", self.action_self_test)

    def unload(self):
        # Close and release the dialog: leaving it alive kept a stale iface and
        # a second dialog alive after a plugin reload.
        if self.dialog is not None:
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None
        if self.action is not None:
            self.iface.removeToolBarIcon(self.action)
            self.iface.removePluginVectorMenu("&HPC Level Survey", self.action)
            self.action = None
        if self.action_self_test is not None:
            self.iface.removePluginVectorMenu("&HPC Level Survey", self.action_self_test)
            self.action_self_test = None

    def run_self_test(self):
        """Run the arithmetic regression cases and report the result."""
        from .hpc_selftest import format_report, run_self_test as run_checks, summary_line

        records, (passed, total) = run_checks()
        report = format_report(records)
        level = Qgis.Info if passed == total else Qgis.Warning
        QgsMessageLog.logMessage(report, "HPC Survey", level)

        box = QMessageBox(self.iface.mainWindow())
        box.setWindowTitle("Arithmetic Self-Test")
        box.setIcon(QMessageBox.Information if passed == total else QMessageBox.Warning)
        box.setText(summary_line(records))
        box.setDetailedText(report)
        qt_exec(box)

    def run(self):
        if self.dialog is None:
            self.dialog = HPCSurveyDialog(self.iface, self.iface.mainWindow())
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
