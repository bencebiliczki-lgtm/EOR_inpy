import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTabWidget,
    QTextEdit,
    QWidget,
)

from eor_control.application import (  # noqa: E402
    ApplicationState,
    DeviceControlService,
    HardwareConnectionState,
    MeasurementState,
    RunMode,
)
from eor_control.control import (  # noqa: E402
    ControlMode,
    PidDiagnostics,
    PidParameters,
    PidState,
    PressureMeasurement,
    PressureSource,
    ValveCommand,
)
from eor_control.control_loop import ControlCycleResult  # noqa: E402
from eor_control.data_management import (  # noqa: E402
    BackgroundNasSynchronizer,
    MeasurementTable,
    NasConnectionTestResult,
    NasSyncQueue,
    ProjectMeasurementWriter,
)
from eor_control.device_testing import (  # noqa: E402
    DeviceTestReport,
    DeviceTestResult,
    DeviceTestStatus,
    FunctionalDeviceTestSession,
    FunctionalTestDevice,
)
from eor_control.diagnostics import DiagnosticCategory, DiagnosticLogger  # noqa: E402
from eor_control.domain import (  # noqa: E402
    AnalogPressureReading,
    DataQuality,
    MeasurementRecord,
    MeasurementSnapshot,
    PumpPressureReading,
    PumpStatus,
)
from eor_control.hardware import (  # noqa: E402
    ConnectionTestResult,
    DeviceConnectionResult,
    HardwareConfiguration,
    HardwareDiscovery,
    HardwareTestDevice,
    NiPhysicalChannelInfo,
    SerialPortInfo,
)
from eor_control.ni import NidaqmxDataAcquisition  # noqa: E402
from eor_control.preflight import PreflightReport, PreflightStatus  # noqa: E402
from eor_control.projects import ProjectRepository  # noqa: E402
from eor_control.pump_commands import (  # noqa: E402
    PumpCommand,
    PumpCommandKind,
    PumpCommandPriority,
    PumpCommandResult,
    PumpCommandStatus,
)
from eor_control.pump_control import (  # noqa: E402
    PumpControlTiming,
    PumpOperatingMode,
    PumpPreparationProgress,
    PumpPreparationState,
    PumpRole,
)
from eor_control.pump_telemetry import (  # noqa: E402
    PumpPollingIntervals,
    PumpWorkerSnapshot,
)
from eor_control.simulators import (  # noqa: E402
    SimulatedDataAcquisition,
    SimulatedPump,
    SimulatedValveActuator,
)
from eor_control.storage import CsvMeasurementWriter  # noqa: E402
from eor_control.ui import (  # noqa: E402
    ADD_STAGE_ACTION_DATA,
    DARK_STYLESHEET,
    LIGHT_STYLESHEET,
    SYSTEM_STYLESHEET,
    WINDOWS_APP_USER_MODEL_ID,
    CalibrationSettingsDialog,
    ControlCycleSettingsDialog,
    DataManagementDialog,
    DeveloperViewDialog,
    DeviceSettingsDialog,
    DeviceTestWizard,
    LoggingSettingsDialog,
    MeasurementHistoryView,
    MeasurementOverviewDialog,
    MeasurementPumpPlan,
    MeasurementPumpStartupDialog,
    MeasurementTableModel,
    NasSettingsPage,
    PreflightDialog,
    ProjectSelectionDialog,
    ProjectSettingsDialog,
    PumpCommandQueueDialog,
    PumpControlDialog,
    PumpPreparationProgressDialog,
    PumpTelemetrySettingsDialog,
    ResizableDialog,
    RuntimeBridge,
    SettingsHubDialog,
    SimulationSettingsPage,
    StageSettingsDialog,
    _authorize_physical_hardware,
    _observe_hardware_pump_connections,
    application_icon,
    application_icon_path,
    build_simulated_dashboard,
    configure_windows_application_identity,
    format_dashboard_pressure,
    global_device_profile,
    migrate_legacy_project_database,
    migrate_legacy_project_files,
    portable_user_settings,
    resolved_theme_stylesheet,
    user_data_root_path,
)


@pytest.fixture(autouse=True)
def isolated_dashboard_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Dashboard tests must neither read nor overwrite the operator's settings."""
    monkeypatch.setattr(
        "eor_control.ui.portable_user_settings",
        lambda: QSettings(str(tmp_path / "dashboard.ini"), QSettings.Format.IniFormat),
    )
    yield
    # Closed dashboards otherwise accumulate and every later theme change
    # repolishes all of them. Dispose only windows already safely shut down.
    from eor_control.ui import DashboardWindow

    app = QApplication.instance()
    if isinstance(app, QApplication):
        for widget in app.topLevelWidgets():
            if isinstance(widget, DashboardWindow) and widget._shutdown_started:
                widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_hardware_activation_only_records_connected_pumps() -> None:
    class RecordingPumpControl:
        def __init__(self) -> None:
            self.operations: list[object] = []

        def observe_connected(self, *roles: PumpRole) -> None:
            self.operations.append(("CONNECTED", roles))

    control = RecordingPumpControl()

    _observe_hardware_pump_connections(
        control,  # type: ignore[arg-type]
        jacket_enabled=True,
        injection_enabled=True,
    )

    assert control.operations == [
        ("CONNECTED", (PumpRole.JACKET, PumpRole.INJECTION)),
    ]


def test_hardware_activation_records_only_enabled_pumps() -> None:
    class RecordingPumpControl:
        connected: tuple[PumpRole, ...] = ()

        def observe_connected(self, *roles: PumpRole) -> None:
            self.connected = roles

    control = RecordingPumpControl()

    _observe_hardware_pump_connections(
        control,  # type: ignore[arg-type]
        jacket_enabled=True,
        injection_enabled=False,
    )

    assert control.connected == (PumpRole.JACKET,)


def test_concurrent_hardware_activation_request_does_not_start_second_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3"
    )
    configuration = HardwareConfiguration(
        jacket_port="COM1",
        jacket_unit_id=1,
        jacket_channel="A",
        injection_port="COM2",
        injection_unit_id=2,
        injection_channel="A",
        baud_rate=9600,
        line_pressure_channel="Dev1/ai0",
        differential_pressure_channel="Dev1/ai1",
        valve_output_channel="Dev1/ao0",
        safe_output_voltage=1.0,
        valve_zero_percent_voltage=1.0,
        valve_hundred_percent_voltage=5.0,
    )
    entered = Event()
    release = Event()
    calls: list[str] = []

    def activate(*_args: object, **_kwargs: object) -> None:
        calls.append("activation")
        entered.set()
        assert release.wait(1.0)

    monkeypatch.setattr(window, "_activate_hardware_impl", activate)
    first = Thread(target=window._activate_hardware, args=(configuration,))

    first.start()
    assert entered.wait(1.0)
    window._activate_hardware(configuration)
    release.set()
    first.join(1.0)

    assert calls == ["activation"]
    assert not window._hardware_activation_in_progress
    window.close()


def application() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def test_runtime_bridge_coalesces_pending_control_cycles() -> None:
    application()
    bridge = RuntimeBridge()
    delivered: list[object] = []
    bridge.cycle_available.connect(lambda: delivered.append(bridge.take_latest_cycle()))
    first = object()
    latest = object()

    worker = Thread(target=lambda: (bridge.publish_cycle(first), bridge.publish_cycle(latest)))
    worker.start()
    worker.join()
    application().processEvents()

    assert delivered == [latest]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (120.0, "120 bar"),
        (104.75, "104,75 bar"),
        (1.375, "1,375 bar"),
        (-0.0001, "0 bar"),
    ],
)
def test_dashboard_pressure_uses_hungarian_adaptive_decimals(value: float, expected: str) -> None:
    assert format_dashboard_pressure(value) == expected


def test_user_settings_and_projects_use_documents_eor_with_legacy_migration(
    tmp_path: Path,
) -> None:
    application_root = tmp_path / "application"
    documents_root = tmp_path / "Documents"
    user_root = user_data_root_path(documents_root)
    legacy_settings_path = application_root / "config" / "AFKI" / "EORControl.ini"
    legacy_settings_path.parent.mkdir(parents=True)
    legacy_settings = QSettings(str(legacy_settings_path), QSettings.Format.IniFormat)
    legacy_settings.setValue("appearance/theme", "dark")
    legacy_settings.sync()
    legacy_project_path = application_root / "data" / "projects.sqlite3"
    with ProjectRepository(legacy_project_path) as repository:
        repository.create_project(
            name="Migrált projekt",
            configuration={},
            calibration_snapshot={},
        )
    legacy_project_files = application_root / "data" / "projects"
    legacy_project_files.mkdir(parents=True)
    (legacy_project_files / "raw.csv").write_text("measurement", encoding="utf-8")

    settings = portable_user_settings(
        application_root,
        user_data_root=user_root,
    )
    project_path = user_root / "projects.sqlite3"
    migrated = migrate_legacy_project_database(legacy_project_path, project_path)
    project_files_path = user_root / "projects"
    files_migrated = migrate_legacy_project_files(legacy_project_files, project_files_path)

    assert user_root == documents_root / "EOR"
    assert Path(settings.fileName()) == user_root / "EORControl.ini"
    assert settings.value("appearance/theme") == "dark"
    assert migrated
    assert files_migrated
    assert (project_files_path / "raw.csv").read_text(encoding="utf-8") == ("measurement")
    with ProjectRepository(project_path) as repository:
        assert [project.name for project in repository.list_projects()] == ["Migrált projekt"]
    assert not migrate_legacy_project_database(legacy_project_path, project_path)
    assert not migrate_legacy_project_files(legacy_project_files, project_files_path)


def assert_input_fields_are_labelled(root: QWidget) -> None:
    labels = root.findChildren(QLabel)
    fields = [
        *root.findChildren(QComboBox),
        *root.findChildren(QDoubleSpinBox),
        *root.findChildren(QSpinBox),
        *root.findChildren(QLineEdit),
        *root.findChildren(QCheckBox),
    ]
    unlabelled: list[str] = []
    for field in fields:
        if isinstance(field, QLineEdit) and isinstance(
            field.parent(), (QComboBox, QDoubleSpinBox, QSpinBox)
        ):
            continue
        if field.accessibleName().strip():
            continue
        if isinstance(field, QCheckBox) and field.text().strip():
            continue
        if any(label.buddy() is field and label.text().strip() for label in labels):
            continue
        unlabelled.append(field.objectName() or type(field).__name__)
    assert unlabelled == []


def test_application_dialogs_are_resizable() -> None:
    application()
    dialog = ResizableDialog()

    assert dialog.isSizeGripEnabled()
    assert dialog.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint
    assert dialog.sizePolicy().horizontalPolicy() is QSizePolicy.Policy.Expanding
    assert dialog.sizePolicy().verticalPolicy() is QSizePolicy.Policy.Expanding
    for dialog_type in (
        StageSettingsDialog,
        ProjectSelectionDialog,
        ProjectSettingsDialog,
        DeviceSettingsDialog,
        DeviceTestWizard,
        PumpControlDialog,
        PumpCommandQueueDialog,
        LoggingSettingsDialog,
        ControlCycleSettingsDialog,
        PumpTelemetrySettingsDialog,
        DeveloperViewDialog,
        DataManagementDialog,
        CalibrationSettingsDialog,
        MeasurementOverviewDialog,
        PreflightDialog,
        SettingsHubDialog,
    ):
        assert issubclass(dialog_type, ResizableDialog)
    dialog.close()


def test_calibration_settings_scroll_without_overlapping_fields() -> None:
    application()
    dialog = CalibrationSettingsDialog()
    dialog.resize(800, 480)
    dialog.show()
    application().processEvents()

    assert dialog.minimum_margin.minimum() == pytest.approx(0.1)
    assert dialog.max_jacket.value() == pytest.approx(350.0)
    assert dialog.max_injection.value() == pytest.approx(350.0)
    assert "megfelelő ISCO pumpa MAXPRESS" in dialog.max_jacket.toolTip()
    assert dialog.max_pump_notice.objectName() == "max_pump_maxpress_notice"
    assert "FIGYELEM" in dialog.max_pump_notice.text()
    assert "megfelelő ISCO pumpa MAXPRESS" in dialog.max_pump_notice.text()
    assert not hasattr(dialog, "max_overshoot")
    assert "100" in dialog.line_calibration_preview.text()
    dialog.line_value_max.setValue(200.0)
    assert "50" in dialog.line_calibration_preview.text()
    assert "még nincs alkalmazva" in dialog.line_calibration_preview.text()

    field_groups = (
        (
            dialog.line_voltage_min,
            dialog.line_voltage_max,
            dialog.line_value_min,
            dialog.line_value_max,
        ),
        (
            dialog.delta_voltage_min,
            dialog.delta_voltage_max,
            dialog.delta_value_min,
            dialog.delta_value_max,
        ),
    )
    for fields in field_groups:
        assert all(field.height() >= 38 for field in fields)
        assert all(
            first.geometry().bottom() < second.geometry().top()
            for first, second in zip(fields, fields[1:], strict=False)
        )
        assert all(field.accessibleName() for field in fields)

    assert dialog._content_scroll.verticalScrollBar().isVisible()
    assert dialog._content_scroll.geometry().bottom() < dialog._buttons.geometry().top()
    assert dialog._buttons.geometry().bottom() <= dialog.contentsRect().bottom()
    assert dialog._buttons.button(QDialogButtonBox.StandardButton.Cancel).text() == "Mégse"
    dialog.close()


def test_hardware_authorization_precedes_ni_output_authorization() -> None:
    calls: list[str] = []

    class Devices:
        def authorize_hardware(self, confirmation: str) -> None:
            assert confirmation == DeviceControlService.HARDWARE_CONFIRMATION
            calls.append("hardware")

    class Daq:
        def authorize_output(self, confirmation: str) -> None:
            assert confirmation == NidaqmxDataAcquisition.HARDWARE_CONFIRMATION
            calls.append("ni_output")

    _authorize_physical_hardware(
        Devices(),  # type: ignore[arg-type]
        Daq(),  # type: ignore[arg-type]
        valve_output_enabled=True,
        hardware_confirmation=DeviceControlService.HARDWARE_CONFIRMATION,
    )

    assert calls == ["hardware", "ni_output"]


def test_log_retention_service_settings_are_persisted(tmp_path: Path) -> None:
    application()
    settings = QSettings(str(tmp_path / "logging.ini"), QSettings.Format.IniFormat)
    logger = DiagnosticLogger(
        tmp_path / "logs" / "application.html",
        hardware_path=tmp_path / "logs" / "hardware_communication.html",
    )
    dialog = LoggingSettingsDialog(logger, settings)
    dialog.retention_days.setValue(45)
    dialog.measurement_retention_days.setValue(90)
    dialog.maximum_file_size.setValue(12)
    dialog.maximum_rotated_files.setValue(18)
    dialog.total_storage_limit.setValue(512)
    dialog.compression_enabled.setChecked(False)
    dialog.automatic_cleanup.setChecked(False)

    dialog._save()

    retention = logger.retention_settings
    assert retention.retention_days == 45
    assert retention.measurement_retention_days == 90
    assert retention.maximum_file_size_mb == 12
    assert retention.maximum_rotated_files == 18
    assert retention.total_storage_limit_mb == 512
    assert not retention.compression_enabled
    assert not retention.automatic_cleanup_enabled
    assert int(settings.value("logging/retention_days")) == 45
    assert int(settings.value("logging/measurement_retention_days")) == 90


def test_logging_settings_scroll_without_overlapping_retention_fields(
    tmp_path: Path,
) -> None:
    application()
    logger = DiagnosticLogger(
        tmp_path / "logs" / "application.html",
        hardware_path=tmp_path / "logs" / "hardware_communication.html",
    )
    dialog = LoggingSettingsDialog(
        logger,
        QSettings(str(tmp_path / "logging.ini"), QSettings.Format.IniFormat),
    )
    dialog.resize(800, 550)
    dialog.show()
    application().processEvents()

    fields = (
        dialog.retention_days,
        dialog.measurement_retention_days,
        dialog.maximum_file_size,
        dialog.maximum_rotated_files,
        dialog.total_storage_limit,
    )
    assert all(field.height() >= 38 for field in fields)
    assert all(
        first.geometry().bottom() < second.geometry().top()
        for first, second in zip(fields, fields[1:], strict=False)
    )
    assert dialog._content_scroll.verticalScrollBar().isVisible()
    assert dialog._content_scroll.geometry().bottom() < dialog._buttons.geometry().top()
    assert dialog._buttons.geometry().bottom() <= dialog.contentsRect().bottom()
    dialog.close()


def test_simulation_settings_scroll_without_overlapping_model_fields() -> None:
    application()
    page = SimulationSettingsPage(
        jacket=SimulatedPump(pressure_bar=120.0),
        injection=SimulatedPump(pressure_bar=100.0),
        daq=SimulatedDataAcquisition(),
        valve=SimulatedValveActuator(),
        log_event=lambda _message: None,
    )
    page.resize(800, 535)
    page.show()
    application().processEvents()

    fields = (
        page.jacket_ramp,
        page.injection_ramp,
        page.response_delay,
    )
    assert all(field.height() >= 38 for field in fields)
    assert all(
        first.geometry().bottom() < second.geometry().top()
        for first, second in zip(fields, fields[1:], strict=False)
    )
    assert page.response_delay.geometry().bottom() < page.apply_model.geometry().top()
    assert page.device.height() >= 38
    assert page.fault.height() >= 38
    assert page._content_scroll.verticalScrollBar().isVisible()
    page.close()


def test_settings_hub_uses_resizable_left_navigation() -> None:
    application()
    opened: list[str] = []

    def page(key: str) -> QWidget:
        opened.append(key)
        editor = QWidget()
        editor.setObjectName(f"embedded_{key}")
        return editor

    dialog = SettingsHubDialog(
        (
            ("devices", "Eszközök", "Eszközleírás", lambda: page("devices")),
            ("logging", "Naplózás", "Naplóleírás", lambda: page("logging")),
        ),
    )
    dialog.select_page("logging")

    assert dialog.isSizeGripEnabled()
    assert dialog.minimumWidth() >= 720
    assert dialog.navigation.count() == 2
    assert dialog.navigation.currentItem().data(Qt.ItemDataRole.UserRole) == "logging"
    assert dialog.pages.currentIndex() == 1
    assert dialog.findChild(QWidget, "embedded_logging") is not None
    assert dialog.findChild(QPushButton, "open_settings_logging") is None
    assert opened == ["logging"]
    dialog.navigation.setCurrentRow(0)
    assert dialog.findChild(QWidget, "embedded_devices") is not None
    assert opened == ["logging", "devices"]
    dialog.close()


def test_dashboard_settings_hub_embeds_real_editors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
        settings=QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat),
    )
    window._set_developer_mode(True)
    hubs: list[SettingsHubDialog] = []
    monkeypatch.setattr(
        SettingsHubDialog,
        "show",
        lambda dialog: hubs.append(dialog),
    )

    for key, editor_type in (
        ("devices", DeviceSettingsDialog),
        ("logging", LoggingSettingsDialog),
        ("nas", NasSettingsPage),
        ("calibration", CalibrationSettingsDialog),
        ("control_cycle", ControlCycleSettingsDialog),
        ("pump_telemetry", PumpTelemetrySettingsDialog),
        ("simulation", SimulationSettingsPage),
    ):
        window._open_settings_hub(key)
        hub = hubs[-1]
        assert not hub.isModal()
        assert hub.windowModality() is Qt.WindowModality.NonModal
        assert window.isEnabled()
        assert hub.navigation.currentItem().data(Qt.ItemDataRole.UserRole) == key
        editor = hub.findChild(editor_type)
        assert editor is not None
        assert editor.windowType() == Qt.WindowType.Widget
        assert editor.parentWidget() is not window

    window._open_settings_hub("appearance")
    appearance_hub = hubs[-1]
    assert appearance_hub.findChild(QComboBox, "settings_theme") is not None
    assert not any(
        button.text().endswith("megnyitása")
        for hub in hubs
        for button in hub.findChildren(QPushButton)
    )
    window.close()


def test_save_and_apply_programs_separate_maxpress_on_simulated_pumps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
        settings=QSettings(str(tmp_path / "maxpress.ini"), QSettings.Format.IniFormat),
    )
    assert window._pump_control is not None
    applied: list[tuple[float, float]] = []
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        window._pump_control,
        "apply_pressure_limits",
        lambda jacket, injection: applied.append((jacket, injection)),
    )
    monkeypatch.setattr(
        window,
        "_show_information",
        lambda title, text: messages.append((title, text)),
    )
    dialog = window._create_calibration_settings_page()
    assert isinstance(dialog, CalibrationSettingsDialog)
    dialog.max_jacket.setValue(175.0)
    dialog.max_injection.setValue(160.0)

    dialog._buttons.button(QDialogButtonBox.StandardButton.Save).click()
    for _ in range(100):
        app.processEvents()
        if messages:
            break
        sleep(0.01)

    assert applied == [(175.0, 160.0)]
    assert window._max_jacket.value() == pytest.approx(175.0)
    assert window._max_injection.value() == pytest.approx(160.0)
    assert messages and "Köpeny MAXPRESS" in messages[0][1]
    window.close()


def test_hardware_maxpress_apply_requires_explicit_operator_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    assert window._pump_control is not None
    window._run_mode = RunMode.HARDWARE
    window._devices._hardware_authorized = True
    confirmations: list[str] = []
    applied: list[tuple[float, float]] = []
    completed: list[tuple[str, str]] = []

    def confirm(_parent: QWidget, _title: str, text: str, *_args: object) -> object:
        confirmations.append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm)
    monkeypatch.setattr(
        window._pump_control,
        "apply_pressure_limits",
        lambda jacket, injection: applied.append((jacket, injection)),
    )
    monkeypatch.setattr(
        window,
        "_show_information",
        lambda title, text: completed.append((title, text)),
    )
    dialog = window._create_calibration_settings_page()
    assert isinstance(dialog, CalibrationSettingsDialog)
    dialog.max_jacket.setValue(160.0)
    dialog.max_injection.setValue(150.0)

    dialog._buttons.button(QDialogButtonBox.StandardButton.Save).click()
    for _ in range(100):
        app.processEvents()
        if completed:
            break
        sleep(0.01)

    assert confirmations and "MAXPRESS=160.000 bar" in confirmations[0]
    assert "MAXPRESS=150.000 bar" in confirmations[0]
    assert applied == [(160.0, 150.0)]
    window._run_mode = RunMode.SIMULATION
    window.close()


def test_nas_settings_uses_folder_picker_and_persists_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    target = tmp_path / "nas"
    target.mkdir()
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    synchronizer = BackgroundNasSynchronizer(NasSyncQueue(tmp_path / "nas-queue.sqlite3"))
    page = NasSettingsPage(synchronizer, settings, tmp_path)
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        lambda *_args, **_kwargs: str(target),
    )

    page.findChild(QPushButton, "nas_choose_target").click()
    assert page.target_path.isReadOnly()
    assert page.target_path.text() == str(target)
    assert Path(page.file_model.rootPath()) == target

    page.enabled.setChecked(True)
    page.findChild(QPushButton, "nas_save").click()
    assert synchronizer.enabled
    assert synchronizer.target_root == target
    assert settings.value("nas/enabled") is True
    assert settings.value("nas/target_path") == str(target)

    page._test_completed(NasConnectionTestResult(target, True, 1024**3, ("projekt",)))
    assert "Sikeres kapcsolat" in page.status.text()
    page.close()
    synchronizer.close()


def test_excel_export_uses_native_file_picker_and_remembers_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    writer = ProjectMeasurementWriter(tmp_path)
    source = writer.select_project(1, "Projekt", stage_name="Víz")
    writer.write(
        MeasurementRecord(
            MeasurementSnapshot(
                datetime.now(UTC),
                1.0,
                PumpStatus(10.0, 1.0, 100.0),
                PumpStatus(5.0, 2.0, 100.0),
                4.0,
                1.0,
                20.0,
            ),
            0.0,
            "Víz",
        )
    )
    writer.close()
    destination = tmp_path / "exports" / "result.xlsx"
    destination.parent.mkdir()
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    synchronizer = BackgroundNasSynchronizer(NasSyncQueue(tmp_path / "nas-queue.sqlite3"))
    dialog = DataManagementDialog(
        source_path=source,
        project_name="Projekt",
        phase_name="Víz",
        measurement_kind="live",
        data_root=tmp_path,
        synchronizer=synchronizer,
        settings=settings,
    )
    selected_defaults: list[str] = []
    calls: list[tuple[Path, Path]] = []
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda _parent, _title, default, _filter: (
            selected_defaults.append(default) or str(destination),
            "Excel",
        ),
    )
    monkeypatch.setattr(
        "eor_control.ui.export_measurement_excel",
        lambda source_path, destination_path, **_kwargs: calls.append(
            (source_path, destination_path)
        ),
    )
    monkeypatch.setattr(
        dialog,
        "_run_background",
        lambda operation, _message: operation(),
    )

    dialog._export_excel()

    assert selected_defaults
    assert calls == [(source, destination)]
    assert settings.value("export/last_directory") == str(destination.parent)
    dialog.close()
    synchronizer.close()


def test_export_ui_lists_database_phases_and_shows_measurement_origin(
    tmp_path: Path,
) -> None:
    application()
    writer = ProjectMeasurementWriter(tmp_path, measurement_kind="simulation")
    source = writer.select_project(1, "Projekt", stage_name="Víz")
    writer.write(
        MeasurementRecord(
            MeasurementSnapshot(
                datetime.now(UTC),
                1.0,
                PumpStatus(10.0, 1.0, 100.0),
                PumpStatus(5.0, 2.0, 100.0),
                4.0,
                1.0,
                20.0,
            ),
            0.0,
            "Víz",
        )
    )
    writer.write(
        MeasurementRecord(
            MeasurementSnapshot(
                datetime.now(UTC),
                2.0,
                PumpStatus(10.0, 1.0, 100.0),
                PumpStatus(5.0, 2.0, 100.0),
                4.0,
                1.0,
                20.0,
            ),
            0.0,
            "Olaj",
        )
    )
    writer.close()
    settings = QSettings(str(tmp_path / "export-ui.ini"), QSettings.Format.IniFormat)
    synchronizer = BackgroundNasSynchronizer(NasSyncQueue(tmp_path / "nas.sqlite3"))

    dialog = DataManagementDialog(
        source_path=source,
        project_name="Projekt",
        phase_name="Olaj",
        measurement_kind="simulation",
        data_root=tmp_path,
        synchronizer=synchronizer,
        settings=settings,
    )

    assert dialog.windowTitle() == "Projektadatok exportálása"
    assert dialog.findChild(QPushButton, "export_project_excel") is not None
    assert dialog.findChild(QComboBox, "export_phase_selector") is None
    assert any(label.text() == "SZIMULÁCIÓ" for label in dialog.findChildren(QLabel))
    assert "project.sqlite" in " ".join(label.text() for label in dialog.findChildren(QLabel))
    dialog.close()
    synchronizer.close()


def test_simulation_settings_page_applies_model_and_injects_faults() -> None:
    application()
    jacket = SimulatedPump(pressure_bar=120.0)
    injection = SimulatedPump(pressure_bar=100.0)
    daq = SimulatedDataAcquisition()
    daq.inputs.update(line_pressure=2.0, differential_pressure=1.5)
    valve = SimulatedValveActuator()
    events: list[str] = []
    page = SimulationSettingsPage(
        jacket=jacket,
        injection=injection,
        daq=daq,
        valve=valve,
        log_event=events.append,
    )
    jacket.connect()
    injection.connect()
    page.jacket_ramp.setValue(3.5)
    page.response_delay.setValue(250.0)
    next(
        button
        for button in page.findChildren(QPushButton)
        if button.text() == "Szimulációs modell alkalmazása"
    ).click()

    assert jacket.pressure_ramp_bar_per_second == pytest.approx(3.5)
    assert jacket.response_delay.maximum_seconds == pytest.approx(0.25)

    next(
        button for button in page.findChildren(QPushButton) if button.text() == "Hiba injektálása"
    ).click()
    _, quality = jacket.read_cached_status()
    assert quality is DataQuality.STALE
    assert "pressure_stale" in events[-1]

    next(
        button
        for button in page.findChildren(QPushButton)
        if button.text() == "Minden szimulált hiba törlése"
    ).click()
    _, quality = jacket.read_cached_status()
    assert quality is DataQuality.GOOD
    page.close()


def test_developer_control_cycle_settings_are_persisted(tmp_path: Path) -> None:
    application()
    settings = QSettings(str(tmp_path / "cycle.ini"), QSettings.Format.IniFormat)
    dialog = ControlCycleSettingsDialog(settings)
    dialog.control_interval.setValue(1.0)
    dialog.watchdog_tolerance.setValue(0.2)

    dialog._save()

    assert float(settings.value("developer/control_interval_seconds")) == 1.0
    assert float(settings.value("developer/watchdog_tolerance_seconds")) == 0.2
    assert "1.200 s" in dialog.deadline.text()


def test_pump_telemetry_stale_settings_are_validated_and_persisted(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(str(tmp_path / "pump-telemetry.ini"), QSettings.Format.IniFormat)
    dialog = PumpTelemetrySettingsDialog(settings)
    dialog.pressure_poll.setValue(0.5)
    dialog.slow_poll.setValue(2.0)
    dialog.status_poll.setValue(4.0)
    dialog.pressure_stale.setValue(5.5)
    dialog.slow_stale.setValue(36.0)
    dialog.status_stale.setValue(12.0)
    dialog.startup_timeout.setValue(8.0)

    dialog._save()
    intervals = PumpTelemetrySettingsDialog.intervals(settings)

    assert intervals.pressure_seconds == pytest.approx(0.5)
    assert intervals.slow_telemetry_seconds == pytest.approx(2.0)
    assert intervals.status_poll_seconds == pytest.approx(4.0)
    assert intervals.pressure_stale_seconds == pytest.approx(5.5)
    assert float(settings.value("hardware/stale_timeout_seconds")) == pytest.approx(5.5)
    assert intervals.slow_telemetry_stale_seconds == pytest.approx(36.0)
    assert intervals.status_stale_seconds == pytest.approx(12.0)
    assert intervals.startup_timeout_seconds == pytest.approx(8.0)


def test_pump_telemetry_dialog_distinguishes_saved_and_active_settings(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(str(tmp_path / "active-pump-telemetry.ini"), QSettings.Format.IniFormat)
    settings.setValue("developer/pump_pressure_poll_seconds", 0.5)
    settings.setValue("developer/pump_slow_poll_seconds", 1.0)
    active = PumpPollingIntervals(
        pressure_seconds=0.7,
        slow_telemetry_seconds=1.5,
        pressure_stale_seconds=7.0,
        slow_telemetry_stale_seconds=9.0,
        startup_timeout_seconds=3.0,
    )

    dialog = PumpTelemetrySettingsDialog(settings, active_intervals=active)

    assert "Mentett" in dialog.saved_settings.text()
    assert "FLOW/VOLA teljes kör 1.000 s" in dialog.saved_settings.text()
    assert "Aktív" in dialog.active_settings.text()
    assert "PRESS 0.700 s" in dialog.active_settings.text()
    assert "FLOW/VOLA teljes kör 1.500 s" in dialog.active_settings.text()
    dialog.close()


def test_pump_telemetry_uses_serial_budget_and_legacy_stale_setting(
    tmp_path: Path,
) -> None:
    settings = QSettings(str(tmp_path / "legacy-stale.ini"), QSettings.Format.IniFormat)
    settings.setValue("hardware/stale_timeout_seconds", 7.0)
    settings.setValue("hardware/serial_command_timeout_seconds", 2.0)
    settings.setValue("hardware/serial_command_retries", 2)

    intervals = PumpTelemetrySettingsDialog.intervals(settings)

    assert intervals.pressure_stale_seconds == pytest.approx(7.0)
    assert intervals.slow_telemetry_stale_seconds == pytest.approx(52.0)
    assert intervals.status_stale_seconds == pytest.approx(8.0)
    assert intervals.startup_timeout_seconds == pytest.approx(8.0)
    assert not settings.contains("developer/pump_pressure_stale_seconds")


def test_pump_startup_timeout_covers_pressure_and_status_retry_budgets(
    tmp_path: Path,
) -> None:
    settings = QSettings(str(tmp_path / "startup-budget.ini"), QSettings.Format.IniFormat)
    settings.setValue("hardware/serial_command_timeout_seconds", 2.3)
    settings.setValue("hardware/serial_command_retries", 2)
    settings.setValue("developer/pump_startup_timeout_seconds", 3.0)

    intervals = PumpTelemetrySettingsDialog.intervals(settings)

    assert intervals.startup_timeout_seconds == pytest.approx(9.2)
    assert intervals.status_stale_seconds == pytest.approx(8.0)


def test_pump_telemetry_menu_rejects_stale_limit_below_poll_interval(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(
        str(tmp_path / "invalid-pump-telemetry.ini"),
        QSettings.Format.IniFormat,
    )
    dialog = PumpTelemetrySettingsDialog(settings)
    dialog.pressure_poll.setValue(2.0)
    dialog.pressure_stale.setValue(1.0)

    assert not dialog._save_button.isEnabled()
    assert "HIBÁS BEÁLLÍTÁS" in dialog.validation.text()
    dialog.close()


def test_pump_telemetry_menu_rejects_slow_stale_below_one_round(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(str(tmp_path / "invalid-slow-stale.ini"), QSettings.Format.IniFormat)
    dialog = PumpTelemetrySettingsDialog(settings)
    dialog.slow_poll.setValue(2.0)
    dialog.slow_stale.setValue(5.0)

    assert not dialog._save_button.isEnabled()
    assert "FLOW/VOLA stale limit" in dialog.validation.text()
    dialog.close()


def test_pump_telemetry_menu_rejects_status_stale_below_retry_budget(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(str(tmp_path / "invalid-status-stale.ini"), QSettings.Format.IniFormat)
    dialog = PumpTelemetrySettingsDialog(settings)
    dialog.status_stale.setValue(5.0)

    assert not dialog._save_button.isEnabled()
    assert "STATUS stale limit" in dialog.validation.text()
    dialog.close()


def test_dashboard_runtime_uses_developer_cycle_settings(tmp_path: Path) -> None:
    application()
    settings = QSettings(str(tmp_path / "runtime.ini"), QSettings.Format.IniFormat)
    settings.setValue("developer/control_interval_seconds", 1.0)
    settings.setValue("developer/watchdog_tolerance_seconds", 0.2)

    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3", settings=settings
    )

    assert window._runtime._interval == pytest.approx(1.0)
    assert window._runtime._watchdog_tolerance == pytest.approx(0.2)
    window.close()


def test_stage_settings_input_fields_are_labelled() -> None:
    application()
    dialog = StageSettingsDialog()
    assert_input_fields_are_labelled(dialog)
    dialog.close()


def test_manual_control_queues_command_during_telemetry_and_shows_success() -> None:
    app = application()
    dialog = PumpControlDialog(  # type: ignore[arg-type]
        object(),
        object(),
        lambda: "Teszt szakasz",
    )
    dialog._telemetry_timer.stop()
    executed: list[str] = []
    dialog._telemetry_active = True

    dialog._execute(lambda: executed.append("RUN"), "tesztparancs")

    assert executed == []
    assert len(dialog._pending_commands) == 1
    assert "várakozik" in dialog._operation_status.text()
    dialog._telemetry_failed("teszt telemetriahiba")
    for _ in range(20):
        app.processEvents()
        if executed:
            break
        sleep(0.01)
    for _ in range(20):
        app.processEvents()
        if "SIKERES" in dialog._operation_status.text():
            break
        sleep(0.01)

    assert executed == ["RUN"]
    assert dialog._operation_status.text() == "SIKERES — tesztparancs"
    assert all(button.isEnabled() for button in dialog._buttons)
    dialog.close()


def test_manual_control_queues_multiple_commands_in_order() -> None:
    app = application()
    dialog = PumpControlDialog(  # type: ignore[arg-type]
        object(),
        object(),
        lambda: "Teszt szakasz",
    )
    dialog._telemetry_timer.stop()
    executed: list[str] = []
    dialog._telemetry_active = True

    dialog._execute(lambda: executed.append("REMOTE"), "remote")
    dialog._execute(lambda: executed.append("CONFIGURE"), "configure")
    dialog._execute(lambda: executed.append("RUN"), "run")

    assert len(dialog._pending_commands) == 3
    dialog._telemetry_failed("teszt telemetriahiba")
    for _ in range(100):
        app.processEvents()
        if executed == ["REMOTE", "CONFIGURE", "RUN"]:
            break
        sleep(0.01)

    assert executed == ["REMOTE", "CONFIGURE", "RUN"]
    assert not dialog._pending_commands
    dialog.close()


def test_manual_command_queue_can_be_viewed_reordered_and_deleted() -> None:
    application()
    dialog = PumpControlDialog(  # type: ignore[arg-type]
        object(),
        object(),
        lambda: "Teszt szakasz",
    )
    dialog._telemetry_timer.stop()
    dialog._telemetry_active = True

    assert dialog._manual_tabs.count() == 2
    assert dialog._manual_tabs.tabText(0) == "Manuális vezérlés"
    assert dialog._manual_tabs.tabText(1) == "Parancssor"
    queue_page = dialog.findChild(QWidget, "manual_command_queue_page")
    control_page = dialog.findChild(QWidget, "manual_device_control_page")
    assert queue_page is not None
    assert control_page is not None
    assert queue_page.isAncestorOf(dialog._command_queue_table)
    assert not control_page.isAncestorOf(dialog._command_queue_table)

    dialog._execute(lambda: None, "remote")
    dialog._execute(lambda: None, "configure")
    dialog._execute(lambda: None, "run")

    assert dialog._command_queue_table.rowCount() == 3
    assert [dialog._command_queue_table.item(row, 1).text() for row in range(3)] == [
        "remote",
        "configure",
        "run",
    ]

    dialog._command_queue_table.selectRow(2)
    dialog._move_selected_command(-1)
    assert [command.success_message for command in dialog._pending_commands] == [
        "remote",
        "run",
        "configure",
    ]

    dialog._command_queue_table.selectRow(1)
    dialog._remove_selected_command()
    assert [command.success_message for command in dialog._pending_commands] == [
        "remote",
        "configure",
    ]
    dialog.close()


def test_manual_flow_target_uses_ml_per_hour_and_pressure_uses_bar() -> None:
    application()
    dialog = PumpControlDialog(  # type: ignore[arg-type]
        object(),
        object(),
        lambda: "Teszt szakasz",
    )
    dialog._telemetry_timer.stop()
    role = PumpRole.JACKET

    assert "ml/h" in dialog._modes[role].currentText()
    assert "ml/min" not in dialog._modes[role].currentText()
    assert dialog._targets[role].suffix() == " ml/h"

    dialog._modes[role].setCurrentIndex(1)

    assert dialog._targets[role].suffix() == " bar"
    dialog.close()


def test_manual_command_queue_does_not_edit_or_delete_safety_stop() -> None:
    application()
    dialog = PumpControlDialog(  # type: ignore[arg-type]
        object(),
        object(),
        lambda: "Teszt szakasz",
    )
    dialog._telemetry_timer.stop()
    dialog._telemetry_active = True

    dialog._execute(lambda: None, "normal")
    dialog._execute(lambda: None, "STOP ALL", priority=True)

    dialog._command_queue_table.selectRow(0)
    dialog._remove_selected_command()
    dialog._move_selected_command(1)

    assert [command.success_message for command in dialog._pending_commands] == [
        "STOP ALL",
        "normal",
    ]
    assert "ZÁROLT" in dialog._command_queue_table.item(0, 0).text()
    dialog.close()


def test_manual_physical_outputs_use_button_confirmation_without_text_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application()
    run_calls: list[tuple[PumpRole, str]] = []
    valve_calls: list[float] = []

    class ManualService:
        @staticmethod
        def run(role: PumpRole, confirmation: str) -> None:
            run_calls.append((role, confirmation))

    class ManualLoop:
        @staticmethod
        def write_manual_output(target: float) -> float:
            valve_calls.append(target)
            return target

    dialog = PumpControlDialog(  # type: ignore[arg-type]
        ManualService(),
        ManualLoop(),
        lambda: "Teszt szakasz",
    )
    dialog._telemetry_timer.stop()

    class EquivalentYes:
        """Equal to the Qt Yes value without being the same Python object."""

        def __eq__(self, other: object) -> bool:
            return other == QMessageBox.StandardButton.Yes

    monkeypatch.setattr(
        QInputDialog,
        "getText",
        lambda *_args, **_kwargs: pytest.fail(
            "a fizikai kimenet nem kérhet begépelendő megerősítő szöveget"
        ),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: EquivalentYes(),
    )
    monkeypatch.setattr(
        dialog,
        "_execute",
        lambda operation, _description, **_kwargs: operation(),
    )

    dialog._run(PumpRole.JACKET)
    dialog._valve_target.setValue(37.5)
    dialog._set_valve()

    assert run_calls == [
        (PumpRole.JACKET, "RUN JACKET PUMP"),
    ]
    assert valve_calls == [37.5]
    dialog.close()


def test_manual_control_connects_without_remote_and_closes_ports() -> None:
    app = application()

    class ManualService:
        def __init__(self) -> None:
            self.connect_calls: list[PumpRole] = []
            self.shutdown_calls = 0

        def connect(self, role: PumpRole) -> PumpStatus:
            self.connect_calls.append(role)
            return PumpStatus(10.0, 0.0, 100.0)

        def shutdown_connections(self) -> tuple[str, ...]:
            self.shutdown_calls += 1
            return ()

    service = ManualService()
    dialog = PumpControlDialog(  # type: ignore[arg-type]
        service,
        object(),
        lambda: "Teszt szakasz",
    )
    dialog._telemetry_timer.stop()
    button_texts = {button.text() for button in dialog.findChildren(QPushButton)}

    assert "CSATLAKOZÁS" in button_texts
    assert "CSATLAKOZÁS + REMOTE" not in button_texts
    assert "REMOTE" not in button_texts
    assert "LOCAL" not in button_texts

    dialog._connect_pump(PumpRole.JACKET)
    for _ in range(100):
        app.processEvents()
        if service.connect_calls:
            break
        sleep(0.01)
    assert service.connect_calls == [PumpRole.JACKET]

    dialog._request_close()
    for _ in range(100):
        app.processEvents()
        if dialog._shutdown_complete:
            break
        sleep(0.01)
    assert service.shutdown_calls == 1
    assert dialog._shutdown_complete


def test_borrowed_manual_control_stops_safely_without_disconnecting_ports() -> None:
    app = application()

    class BorrowedService:
        shutdown_calls = 0
        safe_stop_observed = False

        def shutdown_connections(self) -> tuple[str, ...]:
            self.shutdown_calls += 1
            return ()

        def observe_safe_stop(self) -> None:
            self.safe_stop_observed = True

    class BorrowedLoop:
        safe_state_calls = 0

        def request_safe_state(self) -> None:
            self.safe_state_calls += 1

    service = BorrowedService()
    loop = BorrowedLoop()
    dialog = PumpControlDialog(  # type: ignore[arg-type]
        service,
        loop,  # type: ignore[arg-type]
        lambda: "Teszt szakasz",
        disconnect_on_close=False,
        connection_changes_enabled=False,
    )
    dialog._telemetry_timer.stop()

    dialog._request_close()
    for _ in range(100):
        app.processEvents()
        if dialog._shutdown_complete:
            break
        sleep(0.01)

    assert loop.safe_state_calls == 1
    assert service.safe_stop_observed
    assert service.shutdown_calls == 0
    connection_buttons = [
        button
        for button in dialog.findChildren(QPushButton)
        if button.text() in {"CSATLAKOZÁS", "LEVÁLASZTÁS"}
    ]
    assert connection_buttons
    assert all(not button.isEnabled() for button in connection_buttons)


def test_manual_control_retains_partial_pump_status_when_sensor_is_missing() -> None:
    app = application()
    full_safety_checks: list[str] = []

    class PartialService:
        @staticmethod
        def read_available_statuses() -> tuple[dict[PumpRole, PumpStatus], dict[PumpRole, str]]:
            return (
                {PumpRole.JACKET: PumpStatus(120.0, 0.0, 200.0)},
                {PumpRole.INJECTION: "nincs csatlakoztatva"},
            )

    class MissingSensorLoop:
        @staticmethod
        def read_pressure_inputs_individually() -> tuple[dict[str, float], dict[str, str]]:
            return (
                {"line_pressure": 12.5},
                {"differential_pressure": "sensor is not connected"},
            )

        @staticmethod
        def observe_once(*, active_stage: str) -> object:
            full_safety_checks.append(active_stage)
            raise ConnectionError(f"{active_stage}: differential pressure sensor is not connected")

    dialog = PumpControlDialog(  # type: ignore[arg-type]
        PartialService(),
        MissingSensorLoop(),
        lambda: "Teszt szakasz",
    )
    dialog._telemetry_timer.stop()

    dialog._refresh_statuses()
    for _ in range(100):
        app.processEvents()
        if not dialog._telemetry_active:
            break
        sleep(0.01)

    assert "KAPCSOLÓDVA" in dialog._status_labels[PumpRole.JACKET].text()
    assert "120.000 bar" in dialog._status_labels[PumpRole.JACKET].text()
    assert "NINCS KAPCSOLAT" in dialog._status_labels[PumpRole.INJECTION].text()
    assert dialog._line_pressure_status.text() == "KAPCSOLÓDVA | 12.500 bar"
    assert "sensor is not connected" in dialog._differential_pressure_status.text()
    assert "EGYES ESZKÖZÖK NEM ÉRHETŐK EL" in dialog._safety_status.text()
    assert "manuális biztonsági profil" in dialog._safety_status.text()
    assert full_safety_checks == []
    dialog.close()


def test_developer_menu_does_not_duplicate_direct_device_control(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    window._set_developer_mode(True)
    developer_action = next(
        action for action in window.menuBar().actions() if action.text() == "Developer"
    )
    developer_menu = developer_action.menu()

    assert developer_menu is not None
    assert "Közvetlen eszközkezelés…" not in (action.text() for action in developer_menu.actions())
    window.close()


def test_guided_device_test_window_close_uses_central_safe_shutdown(
    tmp_path: Path,
) -> None:
    application()
    safe_actions: list[str] = []
    connections = ConnectionTestResult(
        tuple(DeviceConnectionResult(device, True, device.value) for device in HardwareTestDevice)
    )
    session = FunctionalDeviceTestSession(
        run_mode=RunMode.HARDWARE,
        application_state=lambda: ApplicationState.READY,
        runtime_running=lambda: False,
        pumps_running=lambda: False,
        active_fault=lambda: False,
        connection_result=connections,
        stop_pumps=lambda: safe_actions.append("STOP ALL") or (),
        set_safe_output=lambda: safe_actions.append("SAFE OUTPUT"),
        write_voltage=lambda _value: None,
        write_valve_percent=lambda _value: None,
        report=DeviceTestReport.create(application_version="test", configuration_hash="abc"),
    )
    dialog = DeviceTestWizard(session, report_path=tmp_path / "guided-test.json")
    for checkbox in dialog._checklist:
        checkbox.setChecked(True)
    dialog._begin()

    dialog.close()

    assert safe_actions == ["STOP ALL", "SAFE OUTPUT"]
    assert (tmp_path / "guided-test.json").is_file()


def test_guided_ao_write_uses_button_confirmation_without_text_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    voltages: list[float] = []
    connections = ConnectionTestResult(
        tuple(DeviceConnectionResult(device, True, device.value) for device in HardwareTestDevice)
    )
    session = FunctionalDeviceTestSession(
        run_mode=RunMode.HARDWARE,
        application_state=lambda: ApplicationState.READY,
        runtime_running=lambda: False,
        pumps_running=lambda: False,
        active_fault=lambda: False,
        connection_result=connections,
        stop_pumps=lambda: (),
        set_safe_output=lambda: None,
        write_voltage=voltages.append,
        write_valve_percent=lambda _value: None,
        report=DeviceTestReport.create(application_version="test", configuration_hash="abc"),
    )
    dialog = DeviceTestWizard(session, report_path=tmp_path / "guided-test.json")
    for checkbox in dialog._checklist:
        checkbox.setChecked(True)
    dialog._begin()
    monkeypatch.setattr(
        QInputDialog,
        "getText",
        lambda *_args, **_kwargs: pytest.fail(
            "az AO-írás nem kérhet begépelendő megerősítő szöveget"
        ),
    )
    monkeypatch.setattr(
        QInputDialog,
        "getDouble",
        lambda *_args, **_kwargs: (1.0, True),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )

    operation = dialog._prepare_ao_operation()

    assert operation is not None
    assert operation().status.value == "PASSED"
    assert voltages == [1.0]
    dialog.close()


def test_successful_guided_valve_test_persists_direction_for_current_mapping(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(str(tmp_path / "valve-direction.ini"), QSettings.Format.IniFormat)
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
        settings=settings,
    )
    configuration = HardwareConfiguration(
        jacket_port="COM1",
        jacket_unit_id=1,
        jacket_channel="A",
        injection_port="COM2",
        injection_unit_id=2,
        injection_channel="A",
        baud_rate=9600,
        line_pressure_channel="Dev1/ai0",
        differential_pressure_channel="Dev1/ai1",
        valve_output_channel="Dev1/ao0",
        safe_output_voltage=1.0,
        valve_zero_percent_voltage=1.0,
        valve_hundred_percent_voltage=5.0,
    )
    window._active_hardware_configuration = configuration
    report = DeviceTestReport.create(
        application_version="test", configuration_hash="full-profile-hash"
    )
    report.device_results.append(
        DeviceTestResult(
            device=FunctionalTestDevice.HANBAY_VALVE.value,
            test_type="position_step",
            status=DeviceTestStatus.PASSED,
        )
    )
    successful_session = SimpleNamespace(report=report, valve_complete=True)

    window._store_valve_direction_test_result(  # type: ignore[arg-type]
        configuration, successful_session
    )

    assert window._valve_direction_is_validated()
    window._source.setCurrentIndex(
        window._source.findData(PressureSource.LINE_SENSOR)
    )
    assert not window._valve_direction_is_validated()
    window._source.setCurrentIndex(
        window._source.findData(PressureSource.INJECTION_PUMP)
    )
    window._active_hardware_configuration = replace(
        configuration, valve_hundred_percent_voltage=4.0
    )
    assert not window._valve_direction_is_validated()

    window._active_hardware_configuration = configuration
    failed_session = SimpleNamespace(report=report, valve_complete=False)
    window._store_valve_direction_test_result(  # type: ignore[arg-type]
        configuration, failed_session
    )
    assert not window._valve_direction_is_validated()
    assert not settings.contains("hardware/valve_direction_validation_hash")
    window.close()


def test_text_labels_have_no_theme_background_fill() -> None:
    transparent_rule = "QLabel { background: transparent; }"
    for stylesheet in (LIGHT_STYLESHEET, DARK_STYLESHEET, SYSTEM_STYLESHEET):
        assert transparent_rule in stylesheet
        assert "QLineEdit, QTextEdit, QPlainTextEdit" in stylesheet
        assert "background: transparent" in stylesheet


def test_measurement_pump_startup_dialog_requires_all_values_without_text_confirmation() -> None:
    application()
    dialog = MeasurementPumpStartupDialog(
        MeasurementPumpPlan(
            120.0,
            0.0,
            100.0,
            10.0,
            jacket_pressure_limit_bar=350.0,
            injection_pressure_limit_bar=325.0,
            minimum_jacket_margin_bar=12.0,
        ),
        maximum_jacket_pressure_bar=350.0,
        maximum_injection_pressure_bar=325.0,
    )

    assert not dialog.start_button.isEnabled()
    dialog.jacket_buildup_flow.setValue(60.0)

    assert dialog.start_button.isEnabled()
    assert any("12.000 bar" in label.text() for label in dialog.findChildren(QLabel))
    assert dialog.plan() == MeasurementPumpPlan(
        120.0,
        60.0,
        100.0,
        10.0,
        jacket_pressure_limit_bar=350.0,
        injection_pressure_limit_bar=325.0,
        minimum_jacket_margin_bar=12.0,
    )
    assert dialog.findChild(QDoubleSpinBox, "startup_jacket_pressure_limit") is None
    assert dialog.findChild(QDoubleSpinBox, "startup_injection_pressure_limit") is None
    dialog.minimum_margin.setValue(21.0)
    assert not dialog.start_button.isEnabled()
    dialog.minimum_margin.setValue(12.0)
    dialog.injection_start_pressure.setValue(101.0)
    assert dialog.start_button.isEnabled()


def test_pump_preparation_progress_dialog_shows_live_state_and_cancels() -> None:
    application()
    cancel_event = Event()
    dialog = PumpPreparationProgressDialog(cancel_event)
    progress = PumpPreparationProgress(
        phase="build_pressures",
        jacket_pressure_bar=131.25,
        jacket_target_pressure_bar=140.0,
        injection_pressure_bar=105.5,
        injection_target_pressure_bar=115.0,
        pressure_margin_bar=25.75,
        minimum_margin_bar=20.0,
        jacket_state="RUN REMOTE",
        injection_state="RUN REMOTE",
        jacket_quality=DataQuality.GOOD,
        injection_quality=DataQuality.GOOD,
        jacket_age_seconds=0.125,
        injection_age_seconds=0.25,
        pending_command="injection: RUN",
    )

    dialog.update_progress(progress)

    assert dialog.findChild(QLabel, "preparation_phase").text() == "build_pressures"
    assert "131.250 / 140.000 bar" in dialog.findChild(QLabel, "preparation_jacket_pressure").text()
    assert dialog.findChild(QLabel, "preparation_pending").text() == "injection: RUN"
    dialog.findChild(QPushButton, "cancel_pump_preparation").click()
    assert cancel_event.is_set()
    dialog.close()


def test_dashboard_shows_all_preparation_details_without_automatic_popup(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )
    cancel_event = Event()
    window._pump_preparation_cancel_event = cancel_event
    window._cancel_preparation_button.setEnabled(True)
    progress = PumpPreparationProgress(
        phase="build_pressures",
        jacket_pressure_bar=131.25,
        jacket_target_pressure_bar=140.0,
        injection_pressure_bar=105.5,
        injection_target_pressure_bar=115.0,
        pressure_margin_bar=25.75,
        minimum_margin_bar=20.0,
        jacket_state="RUN REMOTE",
        injection_state="RUN REMOTE",
        jacket_quality=DataQuality.GOOD,
        injection_quality=DataQuality.GOOD,
        jacket_age_seconds=0.125,
        injection_age_seconds=0.25,
        pending_command="injection: RUN",
    )

    window._pump_preparation_progress(progress)

    values = window._preparation_dashboard_values
    assert values["phase"].text() == "build_pressures"
    assert values["jacket_pressure"].text() == "131.250 / 140.000 bar"
    assert values["injection_pressure"].text() == "105.500 / 115.000 bar"
    assert values["margin"].text() == "25.750 / 20.000 bar"
    assert values["jacket_state"].text() == "RUN REMOTE"
    assert values["injection_state"].text() == "RUN REMOTE"
    assert values["jacket_quality"].text() == "GOOD, kor: 0.125 s"
    assert values["injection_quality"].text() == "GOOD, kor: 0.250 s"
    assert values["pending"].text() == "injection: RUN"
    assert not any(
        isinstance(widget, PumpPreparationProgressDialog) and widget.isVisible()
        for widget in QApplication.topLevelWidgets()
    )
    window._cancel_preparation_button.click()
    assert cancel_event.is_set()
    window.close()


def test_device_communication_exposes_preparation_and_exact_worker_queue(
    tmp_path: Path,
) -> None:
    application()
    logger = DiagnosticLogger(tmp_path / "app.html")
    opened: list[QWidget] = []
    command = PumpCommand(
        PumpCommandKind.RUN,
        PumpCommandPriority.HIGH,
        queue_timeout_seconds=5.0,
        execution_timeout_seconds=4.0,
        verification_timeout_seconds=3.0,
        reason="margin recovered",
    )
    result = PumpCommandResult(
        "jacket-000001",
        command,
        PumpCommandStatus.QUEUED,
        submitted_monotonic=1.0,
    )

    def provider() -> dict[PumpRole, tuple[PumpCommandResult, ...]]:
        return {
            PumpRole.JACKET: (result,),
            PumpRole.INJECTION: (),
        }

    communication = DeveloperViewDialog(
        logger,
        preparation_available=lambda: True,
        open_preparation=opened.append,
        command_queue_provider=provider,
        worker_snapshot_provider=lambda: {
            PumpRole.JACKET: PumpWorkerSnapshot(
                name="jacket",
                serial_port="COM1",
                worker_name="eor-jacket-pump-poll",
                worker_ident=123,
                running=True,
                queue_size=1,
                active_command="RUN",
                pressure_age_seconds=0.2,
                status_age_seconds=1.5,
                last_transaction="PRESS",
                last_transaction_seconds=0.08,
                polling_deadline_misses=2,
            ),
            PumpRole.INJECTION: None,
        },
    )

    preparation_button = communication.findChild(
        QPushButton,
        "open_pump_preparation_status",
    )
    queue_button = communication.findChild(
        QPushButton,
        "open_physical_pump_command_queue",
    )
    assert preparation_button.isEnabled()
    assert queue_button.isEnabled()
    preparation_button.click()
    assert opened == [communication]
    worker_table = communication.findChild(QTableWidget, "physical_pump_worker_status")
    assert worker_table.rowCount() == 2
    assert worker_table.item(0, 3).text() == "COM1"
    assert worker_table.item(0, 6).text() == "RUN"
    assert "qmax=0" in worker_table.item(0, 9).text()
    assert worker_table.item(0, 9).text().endswith("miss=2")

    logger.configure(enabled=True, categories=DiagnosticCategory)
    for index in range(101):
        logger.emit(DiagnosticCategory.RUNTIME, "CYCLE", str(index))
    communication._refresh()
    assert communication._table.rowCount() == DeveloperViewDialog.MAXIMUM_EVENT_ROWS

    queue_dialog = PumpCommandQueueDialog(provider)
    table = queue_dialog.findChild(QTableWidget, "physical_pump_command_queue")
    assert table.rowCount() == 1
    assert table.item(0, 0).text() == "jacket"
    assert table.item(0, 2).text() == "jacket-000001"
    assert table.item(0, 4).text() == "RUN"
    assert table.item(0, 6).text() == str(int(PumpCommandPriority.HIGH))
    assert table.item(0, 13).text() == "margin recovered"
    queue_dialog.close()
    communication.close()


def test_changed_pressure_margin_is_applied_to_simulation_pump_control(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    assert window._pump_control is not None

    window._minimum_margin.setValue(7.5)
    window._apply_measurement_settings()

    assert window._pump_control.minimum_jacket_margin_bar == pytest.approx(7.5)
    window.close()


def test_legacy_separate_pressure_limits_are_preserved(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(str(tmp_path / "legacy-limits.ini"), QSettings.Format.IniFormat)
    settings.setValue("safety/max_jacket", 400.0)
    settings.setValue("safety/max_injection", 350.0)
    settings.setValue("safety/max_overshoot", 5.0)
    settings.setValue("pump_startup/jacket_pressure_limit_bar", 390.0)
    settings.setValue("pump_startup/injection_pressure_limit_bar", 340.0)

    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
        settings=settings,
    )

    assert window._max_jacket.value() == pytest.approx(400.0)
    assert window._max_injection.value() == pytest.approx(350.0)
    assert float(settings.value("safety/max_jacket")) == pytest.approx(400.0)
    assert float(settings.value("safety/max_injection")) == pytest.approx(350.0)
    assert not settings.contains("safety/max_pump")
    assert not settings.contains("safety/max_overshoot")
    assert not settings.contains("pump_startup/jacket_pressure_limit_bar")
    assert not settings.contains("pump_startup/injection_pressure_limit_bar")
    window.close()


def test_measurement_table_model_uses_excel_columns_and_hungarian_time() -> None:
    application()
    header = CsvMeasurementWriter.HEADER
    values = ["1"] * len(header)
    values[0] = "2026-07-13T10:30:00+00:00"
    values[header.index("active_stage")] = "víz"
    table = MeasurementTable(header, (tuple(values),))
    model = MeasurementTableModel()

    model.set_page(table, (0,))

    assert model.columnCount() == len(header)
    assert (
        tuple(
            model.headerData(index, Qt.Orientation.Horizontal)
            for index in range(model.columnCount())
        )
        == header
    )
    assert model.data(model.index(0, 0)) == "2026-07-13 12:30:00.000 CEST"


def test_measurement_history_table_shares_stage_and_time_filters() -> None:
    application()
    header = CsvMeasurementWriter.HEADER
    stage_index = header.index("active_stage")
    start = datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
    rows: list[tuple[str, ...]] = []
    for index in range(1001):
        values = ["1"] * len(header)
        values[0] = (start + timedelta(seconds=index)).isoformat()
        values[stage_index] = "víz" if index % 2 == 0 else "olaj"
        rows.append(tuple(values))
    view = MeasurementHistoryView()
    view._table = MeasurementTable(header, tuple(rows))
    view._stage_filter.addItem("víz", "víz")
    view._stage_filter.addItem("olaj", "olaj")

    view._refresh_plot()

    assert view._content_tabs.tabText(0) == "Grafikon"
    assert view._content_tabs.tabText(1) == "Táblázat"
    assert view._table_model.rowCount() == view.TABLE_PAGE_SIZE
    assert view._next_page.isEnabled()
    assert view._table_model.columnCount() == len(CsvMeasurementWriter.HEADER)

    view._stage_filter.setCurrentIndex(view._stage_filter.findData("olaj"))

    assert len(view._filtered_row_indices) == 500
    assert view._table_model.rowCount() == 500
    assert not view._next_page.isEnabled()

    view._time_range.setCurrentIndex(view._time_range.findData(600.0))

    assert len(view._filtered_row_indices) == 300
    assert view._table_model.rowCount() == 300


def test_diagram_axes_and_series_show_the_recorded_measurement_units(
    tmp_path: Path,
) -> None:
    application()
    history = MeasurementHistoryView()
    history_axis = history._plot.getAxis("left")

    assert history_axis.labelText == "Érték"
    assert history_axis.labelUnits == "bar"
    assert history._checks["jacket_pressure_bar"].text().endswith("[bar]")
    assert history._checks["jacket_flow_ml_per_hour"].text().endswith("[mL/h]")
    assert history._checks["jacket_remaining_volume_ml"].text().endswith("[mL]")
    assert history._checks["valve_percent"].text().endswith("[%]")

    for key in (
        "jacket_pressure_bar",
        "injection_pressure_bar",
        "line_pressure_bar",
        "differential_pressure_bar",
    ):
        history._checks[key].setChecked(False)
    history._checks["jacket_flow_ml_per_hour"].setChecked(True)
    assert history_axis.labelText == "Érték"
    assert history_axis.labelUnits == "mL/h"

    history._checks["jacket_pressure_bar"].setChecked(True)
    assert history_axis.labelText == "Érték — vegyes mértékegységek"
    assert history_axis.labelUnits == ""

    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )
    pressure_axis = window._plot.getAxis("left")
    flow_axis = window._flow_plot.getAxis("left")
    assert pressure_axis.labelText == "Nyomás"
    assert pressure_axis.labelUnits == "bar"
    assert flow_axis.labelText == "Térfogatáram"
    assert flow_axis.labelUnits == "mL/h"
    history.close()
    window.close()


def test_completed_stage_does_not_create_excel_before_manual_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "data" / "measurement.csv",
        tmp_path / "projects.sqlite3",
    )
    calls: list[tuple[Path, Path]] = []
    monkeypatch.setattr(
        "eor_control.ui.export_measurement_excel",
        lambda source, destination, **_kwargs: calls.append((source, destination)),
    )

    window._measurement_writer.complete_current_phase()
    application().processEvents()

    assert calls == []
    assert not tuple(window._data_directory.rglob("*.xlsx"))
    window.close()


def test_windows_application_identity_is_set_for_taskbar_icon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class FakeSetter:
        argtypes: list[object] = []
        restype: object = None

        def __call__(self, app_id: str) -> None:
            calls.append(app_id)

    class FakeShell:
        SetCurrentProcessExplicitAppUserModelID = FakeSetter()

    monkeypatch.setattr("eor_control.ui.sys.platform", "win32")
    monkeypatch.setattr(
        "eor_control.ui.ctypes.WinDLL",
        lambda *_args, **_kwargs: FakeShell(),
        raising=False,
    )

    configure_windows_application_identity()

    assert calls == [WINDOWS_APP_USER_MODEL_ID]


def test_form_control_subbuttons_are_covered_by_both_themes() -> None:
    for theme, stylesheet in (("light", LIGHT_STYLESHEET), ("dark", DARK_STYLESHEET)):
        assert "border-top-left-radius: 6px" in stylesheet
        assert "border-top-right-radius: 6px" in stylesheet
        assert "QComboBox::drop-down" in stylesheet
        assert "QComboBox QAbstractItemView" in stylesheet
        assert "QDoubleSpinBox::up-button" in stylesheet
        assert "QDoubleSpinBox::down-button" in stylesheet
        assert "QSpinBox::up-button" in stylesheet
        assert "QSpinBox::down-button" in stylesheet
        assert "QComboBox:focus" in stylesheet
        assert "QDoubleSpinBox:disabled" in stylesheet
        resolved = resolved_theme_stylesheet(stylesheet, theme)
        assert "__THEME_" not in resolved
        assert f"arrow-down-{theme}.svg" in resolved
        assert f"arrow-up-{theme}.svg" in resolved


def test_scrollbars_are_covered_by_both_themes() -> None:
    for stylesheet in (LIGHT_STYLESHEET, DARK_STYLESHEET):
        assert "QScrollBar:vertical" in stylesheet
        assert "QScrollBar:horizontal" in stylesheet
        assert "QScrollBar::handle:vertical" in stylesheet
        assert "QTableWidget" in stylesheet
        assert "QHeaderView::section" in stylesheet
        assert "QScrollBar::handle:horizontal" in stylesheet
        assert "QScrollBar::add-line" in stylesheet
        assert "QScrollBar::sub-line" in stylesheet
        assert "QAbstractScrollArea::corner" in stylesheet
        assert "QSplitter::handle" in stylesheet


class UnusedTester:
    def test(self, configuration: object) -> ConnectionTestResult:
        raise AssertionError("test should not be called directly")


def test_device_settings_discovers_dropdown_choices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = application()
    settings = QSettings(str(tmp_path / "hardware.ini"), QSettings.Format.IniFormat)
    log_path = tmp_path / "communication.html"
    diagnostics = DiagnosticLogger(log_path)
    diagnostics.configure(enabled=True, categories=[DiagnosticCategory.SYSTEM])
    direct_configurations: list[HardwareConfiguration] = []
    dialog = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=settings,
        current_mode=RunMode.SIMULATION,
        diagnostics=diagnostics,
        developer_mode=True,
        direct_control_opener=direct_configurations.append,
        discoverer=lambda: HardwareDiscovery(
            serial_ports=(
                SerialPortInfo("COM8", "USB Serial Port", "FTDI", "FT232R"),
                SerialPortInfo("COM9", "PCI Serial Port"),
            ),
            ni_input_channels=(
                NiPhysicalChannelInfo("Dev2/ai0", "Dev2", "NI USB-6001", "1234"),
                NiPhysicalChannelInfo("Dev2/ai1", "Dev2", "NI USB-6001", "1234"),
            ),
            ni_output_channels=(NiPhysicalChannelInfo("Dev2/ao0", "Dev2", "NI USB-6001", "1234"),),
        ),
    )

    assert isinstance(dialog.jacket_port, QComboBox)
    assert_input_fields_are_labelled(dialog)
    dialog.show()
    app.processEvents()
    expected_pump_labels = {
        dialog.jacket_port: "Köpenypumpa soros portja (COM)",
        dialog.jacket_id: "Köpenypumpa DASNET eszközazonosítója (0–9)",
        dialog.jacket_channel: "Köpenypumpa pumpacsatornája (A–D)",
        dialog.injection_port: "Besajtolópumpa soros portja (COM)",
        dialog.injection_id: "Besajtolópumpa DASNET eszközazonosítója (0–9)",
        dialog.injection_channel: "Besajtolópumpa pumpacsatornája (A–D)",
        dialog.baud_rate: "Soros kommunikáció sebessége (baud)",
        dialog.pump_cabling_notes: "Pumpák kábelezési megjegyzése",
    }
    all_labels = dialog.findChildren(QLabel)
    for field, expected_text in expected_pump_labels.items():
        label = next(item for item in all_labels if item.buddy() is field)
        assert label.text() == expected_text
        assert label.isVisible()
        assert label.width() > 0
        assert label.height() > 0
    assert dialog.device_tabs.count() == 2
    assert dialog.device_tabs.tabText(0) == "Pumpák"
    assert dialog.device_tabs.tabText(1) == "NI mérés és szelep"
    assert not dialog.jacket_port.isEditable()
    assert dialog.jacket_port.findData("COM8") >= 0
    assert dialog.jacket_port.itemText(dialog.jacket_port.findData("COM8")) == (
        "USB Serial Port (COM8)"
    )
    assert dialog.injection_port.findData("COM9") >= 0
    dialog.jacket_port.setCurrentIndex(dialog.jacket_port.findData("COM8"))
    dialog.injection_port.setCurrentIndex(dialog.injection_port.findData("COM9"))
    assert dialog.ni_device.currentData() is None
    assert not dialog.line_channel.isEnabled()
    assert not dialog.delta_channel.isEnabled()
    assert not dialog.valve_channel.isEnabled()
    dialog.ni_device.setCurrentIndex(dialog.ni_device.findData("Dev2"))
    assert dialog.line_channel.isEnabled()
    assert dialog.delta_channel.isEnabled()
    assert dialog.valve_channel.isEnabled()
    dialog.delta_channel.setCurrentIndex(dialog.delta_channel.findData("Dev2/ai0"))
    assert dialog.line_channel.currentData() != dialog.delta_channel.currentData()
    assert dialog._read_configuration().jacket_port == "COM8"
    assert dialog._read_configuration().injection_port == "COM9"
    assert dialog.line_channel.findData("Dev2/ai0") >= 0
    assert dialog.line_channel.itemText(dialog.line_channel.findData("Dev2/ai0")) == (
        "1. analóg bemenet (AI0)"
    )
    assert dialog.delta_channel.findData("Dev2/ai1") >= 0
    assert dialog.valve_channel.findData("Dev2/ao0") >= 0
    dialog._replace_ni_choices(
        dialog.line_channel,
        dialog._discovered_ni_inputs,
        " dev2/AI0 ",
        0,
    )
    assert dialog.line_channel.currentData() == "Dev2/ai0"
    assert dialog.line_channel.currentText() == "1. analóg bemenet (AI0)"
    assert dialog.line_channel.findText(" dev2/AI0 ") == -1
    dialog.line_channel.setCurrentIndex(dialog.line_channel.findData("Dev2/ai0"))
    dialog.delta_channel.setCurrentIndex(dialog.delta_channel.findData("Dev2/ai1"))
    dialog.valve_channel.setCurrentIndex(dialog.valve_channel.findData("Dev2/ao0"))
    assert dialog._read_configuration().line_pressure_channel == "Dev2/ai0"
    assert "2 soros csatlakozó" in dialog._discovery_status.text()
    assert not dialog._discovery_status.isHidden()
    diagnostics.flush()
    discovery_log = log_path.read_text(encoding="utf-8")
    assert 'data-category="system"' in discovery_log
    assert "2 COM-port" in discovery_log
    assert set(dialog._device_test_buttons) == set(HardwareTestDevice)
    dialog._test_passed(
        ConnectionTestResult(
            (
                DeviceConnectionResult(HardwareTestDevice.JACKET_PUMP, False, "pump unavailable"),
                DeviceConnectionResult(HardwareTestDevice.INJECTION_PUMP, True, "260D injection"),
                DeviceConnectionResult(
                    HardwareTestDevice.LINE_PRESSURE, True, "Dev2/ai0: 2.0 V", 2.0
                ),
                DeviceConnectionResult(
                    HardwareTestDevice.DIFFERENTIAL_PRESSURE,
                    True,
                    "Dev2/ai1: 1.5 V",
                    1.5,
                ),
            )
        )
    )
    assert not dialog._activate_button.isEnabled()
    assert dialog._direct_control_button.isEnabled()
    assert "SIKERTELEN" in dialog._connection_result_labels[HardwareTestDevice.JACKET_PUMP].text()
    assert "SIKERES" in dialog._connection_result_labels[HardwareTestDevice.INJECTION_PUMP].text()
    assert "Sikeres kapcsolatok: 3/4" in dialog._result_label.text()
    dialog._open_direct_control()
    assert direct_configurations == [dialog._read_configuration()]
    assert dialog.result() != QDialog.DialogCode.Accepted
    dialog.close()


def test_device_settings_shows_when_no_device_is_available(tmp_path: Path) -> None:
    application()
    dialog = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=QSettings(str(tmp_path / "empty.ini"), QSettings.Format.IniFormat),
        current_mode=RunMode.SIMULATION,
        discoverer=HardwareDiscovery,
    )

    assert dialog.jacket_port.currentText() == "Nincs elérhető soros eszköz"
    assert not dialog.jacket_port.isEnabled()
    assert dialog.injection_port.currentText() == "Nincs elérhető soros eszköz"
    assert dialog.ni_device.currentText() == "Nincs elérhető NI eszköz"
    assert not dialog.ni_device.isEnabled()
    assert dialog.line_channel.currentText() == "Előbb válassz NI eszközt"
    assert not dialog.line_channel.isEnabled()
    assert dialog._discovery_status.isHidden()
    dialog.close()


def test_device_settings_can_remove_optional_line_pressure_device(
    tmp_path: Path,
) -> None:
    application()
    dialog = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=QSettings(str(tmp_path / "modular.ini"), QSettings.Format.IniFormat),
        current_mode=RunMode.SIMULATION,
        discoverer=lambda: HardwareDiscovery(
            serial_ports=(SerialPortInfo("COM1"), SerialPortInfo("COM2")),
            ni_input_channels=(NiPhysicalChannelInfo("Dev1/ai1", "Dev1"),),
            ni_output_channels=(NiPhysicalChannelInfo("Dev1/ao0", "Dev1"),),
        ),
    )
    dialog.jacket_port.setCurrentIndex(dialog.jacket_port.findData("COM1"))
    dialog.injection_port.setCurrentIndex(dialog.injection_port.findData("COM2"))
    dialog.ni_device.setCurrentIndex(dialog.ni_device.findData("Dev1"))

    dialog.line_enabled.setChecked(False)
    configuration = dialog._read_configuration()

    assert not configuration.line_pressure_enabled
    assert configuration.line_pressure_channel == ""
    assert configuration.measurement_ready
    assert not dialog.line_channel.isEnabled()
    assert not dialog._device_test_buttons[HardwareTestDevice.LINE_PRESSURE].isEnabled()
    assert (
        "NINCS HOZZÁADVA"
        in dialog._connection_result_labels[HardwareTestDevice.LINE_PRESSURE].text()
    )
    dialog.close()


def test_device_settings_persists_analog_processing_configuration(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(
        str(tmp_path / "analog-processing.ini"), QSettings.Format.IniFormat
    )
    discovery = lambda: HardwareDiscovery(  # noqa: E731
        serial_ports=(SerialPortInfo("COM1"), SerialPortInfo("COM2")),
        ni_input_channels=(
            NiPhysicalChannelInfo("Dev1/ai0", "Dev1"),
            NiPhysicalChannelInfo("Dev1/ai1", "Dev1"),
        ),
        ni_output_channels=(NiPhysicalChannelInfo("Dev1/ao0", "Dev1"),),
    )
    dialog = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=settings,
        current_mode=RunMode.SIMULATION,
        developer_mode=True,
        discoverer=discovery,
    )
    dialog.jacket_port.setCurrentIndex(dialog.jacket_port.findData("COM1"))
    dialog.injection_port.setCurrentIndex(dialog.injection_port.findData("COM2"))
    dialog.ni_device.setCurrentIndex(dialog.ni_device.findData("Dev1"))
    dialog.line_channel.setCurrentIndex(dialog.line_channel.findData("Dev1/ai0"))
    dialog.delta_channel.setCurrentIndex(dialog.delta_channel.findData("Dev1/ai1"))
    dialog.valve_channel.setCurrentIndex(dialog.valve_channel.findData("Dev1/ao0"))
    dialog.line_ema_alpha.setValue(0.35)
    dialog.line_electrical_min_voltage.setValue(0.45)
    dialog.line_stale_timeout_seconds.setValue(1.7)
    dialog.analog_diagnostic_interval_seconds.setValue(8.0)
    dialog.differential_ema_alpha.setValue(0.4)
    dialog.differential_electrical_min_voltage.setValue(0.55)
    dialog.differential_physical_max_pressure_bar.setValue(52.0)
    dialog.differential_stale_timeout_seconds.setValue(1.9)
    dialog._store_configuration(dialog._read_configuration())
    dialog.close()

    restored = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=settings,
        current_mode=RunMode.SIMULATION,
        developer_mode=True,
        discoverer=discovery,
    )

    assert restored.line_ema_alpha.value() == pytest.approx(0.35)
    assert restored.line_electrical_min_voltage.value() == pytest.approx(0.45)
    assert restored.line_stale_timeout_seconds.value() == pytest.approx(1.7)
    assert restored.analog_diagnostic_interval_seconds.value() == pytest.approx(8.0)
    assert restored.differential_ema_alpha.value() == pytest.approx(0.4)
    assert restored.differential_electrical_min_voltage.value() == pytest.approx(0.55)
    assert restored.differential_physical_max_pressure_bar.value() == pytest.approx(52.0)
    assert restored.differential_stale_timeout_seconds.value() == pytest.approx(1.9)
    restored.close()


def test_device_settings_uses_global_device_profile(tmp_path: Path) -> None:
    application()
    settings = QSettings(
        str(tmp_path / "global-profile.ini"), QSettings.Format.IniFormat
    )
    settings.setValue("hardware/jacket_pump_enabled", True)
    settings.setValue("hardware/injection_pump_enabled", False)
    settings.setValue("hardware/line_pressure_enabled", False)
    settings.setValue("hardware/differential_pressure_enabled", True)
    settings.setValue("hardware/valve_output_enabled", True)
    dialog = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=settings,
        current_mode=RunMode.SIMULATION,
        discoverer=HardwareDiscovery,
    )

    assert dialog.jacket_enabled.isChecked()
    assert not dialog.injection_enabled.isChecked()
    assert not dialog.line_enabled.isChecked()
    assert dialog.delta_enabled.isChecked()
    assert dialog.valve_enabled.isChecked()
    dialog.close()


def test_valve_only_profile_can_open_independent_direct_control(
    tmp_path: Path,
) -> None:
    application()
    direct_configurations: list[HardwareConfiguration] = []
    settings = QSettings(str(tmp_path / "valve-only.ini"), QSettings.Format.IniFormat)
    for key in (
        "jacket_pump_enabled",
        "injection_pump_enabled",
        "line_pressure_enabled",
        "differential_pressure_enabled",
    ):
        settings.setValue(f"hardware/{key}", False)
    settings.setValue("hardware/valve_output_enabled", True)
    dialog = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=settings,
        current_mode=RunMode.SIMULATION,
        developer_mode=True,
        direct_control_opener=direct_configurations.append,
        discoverer=lambda: HardwareDiscovery(
            ni_output_channels=(NiPhysicalChannelInfo("Dev1/ao0", "Dev1"),)
        ),
    )
    dialog.ni_device.setCurrentIndex(dialog.ni_device.findData("Dev1"))

    assert dialog._direct_control_button.isEnabled()
    assert "ÖNÁLLÓAN KEZELHETŐ" in dialog._valve_test_status.text()
    dialog._open_direct_control()

    assert dialog.result() != QDialog.DialogCode.Accepted
    assert len(direct_configurations) == 1
    assert direct_configurations[0].valve_output_enabled
    assert direct_configurations[0].enabled_test_devices() == ()


def test_device_settings_warns_but_accepts_finite_ni_read_outside_calibration(
    tmp_path: Path,
) -> None:
    application()
    dialog = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=QSettings(str(tmp_path / "range.ini"), QSettings.Format.IniFormat),
        current_mode=RunMode.SIMULATION,
        discoverer=HardwareDiscovery,
    )

    dialog._test_passed(
        ConnectionTestResult(
            (
                DeviceConnectionResult(HardwareTestDevice.JACKET_PUMP, True, "260D jacket"),
                DeviceConnectionResult(HardwareTestDevice.INJECTION_PUMP, True, "260D injection"),
                DeviceConnectionResult(
                    HardwareTestDevice.LINE_PRESSURE,
                    True,
                    "Dev1/ai0: -1.188 V",
                    -1.188,
                ),
                DeviceConnectionResult(
                    HardwareTestDevice.DIFFERENTIAL_PRESSURE,
                    True,
                    "Dev1/ai1: -0.806 V",
                    -0.806,
                ),
            )
        )
    )

    assert dialog._activate_button.isEnabled()
    assert "Sikeres kapcsolatok: 4/4" in dialog._result_label.text()
    assert "1–5 V" in dialog._connection_result_labels[HardwareTestDevice.LINE_PRESSURE].text()
    assert (
        "diagnosztikai"
        in dialog._connection_result_labels[HardwareTestDevice.DIFFERENTIAL_PRESSURE].text()
    )
    dialog.close()


def test_device_settings_keeps_actions_visible_on_small_screen(tmp_path: Path) -> None:
    app = application()
    simulation_requests: list[bool] = []
    dialog = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=QSettings(str(tmp_path / "small-screen.ini"), QSettings.Format.IniFormat),
        current_mode=RunMode.SIMULATION,
        discoverer=HardwareDiscovery,
        developer_mode=True,
        direct_control_opener=lambda _configuration: None,
        simulation_mode_opener=lambda: simulation_requests.append(True),
    )
    dialog.resize(480, 420)
    dialog.show()
    app.processEvents()

    assert dialog._content_scroll.verticalScrollBar().maximum() > 0
    assert dialog._content_scroll.horizontalScrollBar().maximum() == 0
    assert dialog._content_widget.minimumWidth() == 0
    assert dialog._content_widget.sizePolicy().horizontalPolicy() == (QSizePolicy.Policy.Ignored)
    action_buttons = (
        dialog._save_button,
        dialog._test_button,
        dialog._activate_button,
        dialog._direct_control_button,
        dialog._simulation_mode_button,
        dialog._cancel_button,
    )
    for button in action_buttons:
        assert button.isVisible()
        assert button.geometry().bottom() <= dialog.contentsRect().bottom()
    assert len({button.geometry().center().y() for button in action_buttons}) == 1
    assert [button.geometry().left() for button in action_buttons] == sorted(
        button.geometry().left() for button in action_buttons
    )
    dialog._simulation_mode_button.click()
    assert simulation_requests == [True]

    dialog.close()


def test_project_selector_lists_last_stage_and_can_create_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    settings = QSettings(str(tmp_path / "selector.ini"), QSettings.Format.IniFormat)
    with ProjectRepository(tmp_path / "selector.sqlite3") as repository:
        older = repository.create_project(
            name="Korábbi projekt",
            configuration={},
            calibration_snapshot={},
        )
        repository.add_stage(older.id, "Első fázis")
        last_stage = repository.add_stage(older.id, "Olajkiszorítás")
        repository.create_project(
            name="Újabb projekt",
            configuration={},
            calibration_snapshot={},
        )
        settings.setValue(f"project/last_stage_by_project/{older.id}", last_stage.id)
        dialog = ProjectSelectionDialog(
            repository,
            settings=settings,
            selected_project_id=older.id,
            selected_stage_id=last_stage.id,
            configuration={"mode": "simulation"},
            calibration_snapshot={},
        )

        older_row = next(
            row
            for row in range(dialog.project_table.rowCount())
            if dialog.project_table.item(row, 0).data(Qt.ItemDataRole.UserRole) == older.id
        )
        assert dialog.project_table.rowCount() == 2
        assert dialog.project_table.item(older_row, 1).text() == "Olajkiszorítás"
        assert dialog.selected_project_id == older.id
        assert dialog.selected_stage_id == last_stage.id

        monkeypatch.setattr(QInputDialog, "getText", lambda *_args, **_kwargs: ("Új projekt", True))
        monkeypatch.setattr(
            QInputDialog,
            "getMultiLineText",
            lambda *_args, **_kwargs: ("Megjegyzés", True),
        )
        dialog._create_project()
        assert dialog.project_table.item(dialog.project_table.currentRow(), 0).text() == (
            "Új projekt"
        )
        assert dialog.stage_selector.currentText() == "Hidegvizes mérés"
        dialog.close()


def test_project_selector_can_delete_project_but_keeps_raw_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    settings = QSettings(str(tmp_path / "delete.ini"), QSettings.Format.IniFormat)
    raw_file = tmp_path / "data" / "projects" / "archived_raw.csv"
    raw_file.parent.mkdir(parents=True)
    raw_file.write_text("measurement", encoding="utf-8")
    with ProjectRepository(tmp_path / "delete.sqlite3") as repository:
        project = repository.create_project(
            name="Törlendő projekt",
            configuration={},
            calibration_snapshot={},
        )
        stage = repository.add_stage(project.id, "Mérési fázis")
        settings.setValue("project/last_project_id", project.id)
        settings.setValue("project/last_stage_id", stage.id)
        settings.setValue(f"project/last_stage_by_project/{project.id}", stage.id)
        dialog = ProjectSelectionDialog(
            repository,
            settings=settings,
            selected_project_id=project.id,
            selected_stage_id=stage.id,
            configuration={},
            calibration_snapshot={},
        )
        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
        )

        dialog._delete_project()

        assert repository.list_projects() == ()
        assert dialog.project_table.rowCount() == 0
        assert settings.value("project/last_project_id") is None
        assert settings.value("project/last_stage_id") is None
        assert settings.value(f"project/last_stage_by_project/{project.id}") is None
        assert raw_file.read_text(encoding="utf-8") == "measurement"
        dialog.close()


def test_project_settings_does_not_override_global_device_profile(
    tmp_path: Path,
) -> None:
    application()
    with ProjectRepository(tmp_path / "project-devices.sqlite3") as repository:
        project = repository.create_project(
            name="Moduláris projekt",
            configuration={
                "mode": "simulation",
                "devices": {
                    "jacket_pump_enabled": True,
                    "injection_pump_enabled": True,
                    "line_pressure_enabled": False,
                    "differential_pressure_enabled": True,
                    "valve_output_enabled": True,
                },
            },
            calibration_snapshot={},
        )
        stage = repository.add_stage(project.id, "Víz")
        dialog = ProjectSettingsDialog(
            repository,
            selected_project_id=project.id,
            selected_stage_id=stage.id,
            configuration={},
            calibration_snapshot={},
        )

        assert dialog.findChild(QWidget, "global_device_settings_notice") is not None
        assert dialog.findChild(QPushButton, "save_project_device_profile") is None
        dialog._accept_if_complete()

        saved = repository.get_project(project.id).configuration["devices"]
        assert isinstance(saved, dict)
        assert saved["injection_pump_enabled"] is True
        assert saved["line_pressure_enabled"] is False
        dialog.close()


def test_legacy_project_device_profile_migrates_once_to_global_settings(
    tmp_path: Path,
) -> None:
    settings = QSettings(
        str(tmp_path / "device-profile-migration.ini"),
        QSettings.Format.IniFormat,
    )
    first_project = {
        "devices": {
            "jacket_pump_enabled": True,
            "injection_pump_enabled": False,
            "line_pressure_enabled": False,
            "differential_pressure_enabled": True,
            "valve_output_enabled": True,
        }
    }
    second_project = {
        "devices": {
            "jacket_pump_enabled": False,
            "injection_pump_enabled": True,
            "line_pressure_enabled": True,
            "differential_pressure_enabled": False,
            "valve_output_enabled": False,
        }
    }

    migrated = global_device_profile(
        settings,
        legacy_project_configuration=first_project,
    )
    after_project_change = global_device_profile(
        settings,
        legacy_project_configuration=second_project,
    )

    assert migrated == first_project["devices"]
    assert after_project_change == migrated
    assert settings.value("hardware/injection_pump_enabled", type=bool) is False


def test_dashboard_requires_project_selector_without_last_project(tmp_path: Path) -> None:
    application()
    project_path = tmp_path / "startup-projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="Választható projekt",
            configuration={},
            calibration_snapshot={},
        )
        repository.add_stage(project.id, "Hidegvizes mérés")
    window = build_simulated_dashboard(
        tmp_path / "startup.csv",
        project_path,
        settings=QSettings(str(tmp_path / "startup.ini"), QSettings.Format.IniFormat),
    )

    assert window._project_selector_required
    assert window._project.currentData() is None
    assert window._active_project_label.text() == "Nincs kiválasztva"
    assert window._stage.currentText() == "Nincs kiválasztott projekt"
    assert not window._stage.isEnabled()
    window.close()


def test_stage_selector_last_item_creates_stage_with_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    project_path = tmp_path / "stage-projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="Szakasz projekt", configuration={}, calibration_snapshot={}
        )
        original = repository.add_stage(project.id, "Első szakasz")
    settings = QSettings(str(tmp_path / "stage.ini"), QSettings.Format.IniFormat)
    settings.setValue("project/last_project_id", project.id)
    settings.setValue("project/last_stage_id", original.id)
    window = build_simulated_dashboard(tmp_path / "raw.csv", project_path, settings=settings)
    selector = window._stage

    assert selector.itemData(selector.count() - 1) == ADD_STAGE_ACTION_DATA
    assert selector.itemText(selector.count() - 1) == "+ Új szakasz hozzáadása…"
    monkeypatch.setattr(
        StageSettingsDialog,
        "show",
        lambda dialog: dialog.accept(),
    )
    monkeypatch.setattr(
        StageSettingsDialog,
        "values",
        lambda _dialog: {
            "name": "Új tesztszakasz",
            "fluid": "tesztfolyadék",
            "target_pressure_bar": 75.0,
            "target_flow_ml_per_hour": 4.0,
            "notes": "Operátori megjegyzés",
        },
    )

    selector.setCurrentIndex(selector.count() - 1)

    created_id = selector.currentData()
    assert isinstance(created_id, int)
    created = window._projects.get_stage(created_id)
    assert created.name == "Új tesztszakasz"
    assert created.notes == "Operátori megjegyzés"
    assert selector.itemData(selector.count() - 1) == ADD_STAGE_ACTION_DATA

    monkeypatch.setattr(
        StageSettingsDialog,
        "show",
        lambda dialog: dialog.reject(),
    )
    selector.setCurrentIndex(selector.count() - 1)
    assert selector.currentData() == created_id
    window.close()


def test_pid_profile_can_be_saved_loaded_overwritten_and_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    project_path = tmp_path / "pid-projects.sqlite3"
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        project_path,
        settings=QSettings(str(tmp_path / "pid.ini"), QSettings.Format.IniFormat),
    )
    window._kp.setValue(2.5)
    window._ki.setValue(0.15)
    window._kd.setValue(0.01)
    window._output_min.setValue(5.0)
    window._output_max.setValue(75.0)
    window._direction.setCurrentIndex(window._direction.findData("reverse"))
    window._source.setCurrentIndex(window._source.findData("line_sensor"))
    monkeypatch.setattr(
        QInputDialog,
        "getText",
        lambda *_args, **_kwargs: ("Olaj profil", True),
    )

    window._save_pid_profile()

    profile_id = window._pid_profile.currentData()
    assert isinstance(profile_id, int)
    saved = window._projects.get_pid_profile(profile_id)
    assert saved.name == "Olaj profil"
    assert saved.kp == 2.5
    assert saved.direction == "reverse"
    assert saved.pressure_source == "line_sensor"

    window._kp.setValue(9.0)
    assert window._pid_profile.currentData() is None
    window._pid_profile.setCurrentIndex(window._pid_profile.findData(profile_id))
    assert window._kp.value() == 2.5
    assert window._source.currentData() == "line_sensor"

    window._kp.setValue(3.5)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(
        QInputDialog,
        "getText",
        lambda *_args, **_kwargs: pytest.fail(
            "a hardver újracsatlakoztatása nem kérhet begépelendő megerősítést"
        ),
    )
    window._save_pid_profile(profile_name="Olaj profil")
    assert window._projects.get_pid_profile(profile_id).kp == 3.5
    settings_path = Path(window._user_settings.fileName())
    window.close()

    restored = build_simulated_dashboard(
        tmp_path / "restored.csv",
        project_path,
        settings=QSettings(str(settings_path), QSettings.Format.IniFormat),
    )
    assert restored._pid_profile.currentData() == profile_id
    assert restored._kp.value() == 3.5
    assert restored._source.currentData() == "line_sensor"

    restored._delete_pid_profile()
    assert restored._projects.list_pid_profiles() == ()
    assert restored._pid_profile.currentData() is None
    restored.close()


def test_legacy_direct_pid_default_is_migrated_to_reverse_once(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(str(tmp_path / "legacy-pid.ini"), QSettings.Format.IniFormat)
    settings.setValue("pid/direction", "direct")

    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
        settings=settings,
    )

    assert window._direction.currentData() == "reverse"
    assert settings.value("pid/direction") == "reverse"
    assert int(settings.value("pid/valve_direction_model_version")) == 1
    window.close()


def test_developer_can_switch_back_to_persistent_simulation(tmp_path: Path) -> None:
    application()
    settings = QSettings(str(tmp_path / "simulation.ini"), QSettings.Format.IniFormat)
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3", settings=settings
    )
    window._set_developer_mode(True)
    window._run_mode = RunMode.HARDWARE
    window._sync_simulation_mode_action()

    window._simulation_mode_action.setChecked(True)

    assert window._run_mode is RunMode.SIMULATION
    assert window._devices.status.mode is RunMode.SIMULATION
    assert window._measurement_writer.persistence_enabled
    assert window._measurement_writer.current_path is None
    assert "adatmentés aktív" in window._current_mode_message
    assert "szimulált eredetjelöléssel" in window._current_mode_message
    assert "szimuláció" in window.windowTitle().lower()
    assert not (tmp_path / "projects").exists()
    assert settings.value("application/last_run_mode") == RunMode.SIMULATION.value
    window.close()


def test_last_hardware_mode_restores_saved_profile_without_opening_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    settings = QSettings(str(tmp_path / "hardware.ini"), QSettings.Format.IniFormat)
    settings.setValue("application/last_run_mode", RunMode.HARDWARE.value)
    hardware = HardwareConfiguration(
        jacket_port="COM1",
        jacket_unit_id=1,
        jacket_channel="A",
        injection_port="COM2",
        injection_unit_id=2,
        injection_channel="A",
        baud_rate=9600,
        line_pressure_channel="Dev1/ai0",
        differential_pressure_channel="Dev1/ai1",
        valve_output_channel="Dev1/ao0",
        safe_output_voltage=1.0,
        valve_zero_percent_voltage=1.0,
        valve_hundred_percent_voltage=5.0,
    )
    for key, value in hardware.to_settings().items():
        settings.setValue(f"hardware/{key}", value)
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3", settings=settings
    )
    window._project_selector_required = False
    opened: list[bool] = []
    restored: list[HardwareConfiguration] = []
    monkeypatch.setattr(window, "_open_settings_hub", lambda _page: opened.append(True))
    monkeypatch.setattr(
        window,
        "_schedule_hardware_reconnect",
        lambda configuration, **_kwargs: restored.append(configuration),
    )

    window._restore_startup_mode()
    window._restore_startup_mode()

    assert restored == [hardware]
    assert opened == []
    assert window._run_mode is RunMode.SIMULATION
    window.close()


def test_startup_hardware_reconnect_runs_connection_test_before_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3"
    )
    hardware = HardwareConfiguration(
        jacket_port="COM1",
        jacket_unit_id=1,
        jacket_channel="A",
        injection_port="COM2",
        injection_unit_id=2,
        injection_channel="A",
        baud_rate=9600,
        line_pressure_channel="Dev1/ai0",
        differential_pressure_channel="Dev1/ai1",
        valve_output_channel="Dev1/ao0",
        safe_output_voltage=1.0,
        valve_zero_percent_voltage=1.0,
        valve_hundred_percent_voltage=5.0,
    )
    connection_result = ConnectionTestResult(
        tuple(
            DeviceConnectionResult(device, True, device.value)
            for device in hardware.enabled_test_devices()
        ),
        hardware.enabled_test_devices(),
    )
    tested: list[HardwareConfiguration] = []
    activated: list[ConnectionTestResult | None] = []

    class FakeTester:
        def __init__(self, **_kwargs: object) -> None:
            return

        def test(self, configuration: HardwareConfiguration) -> ConnectionTestResult:
            tested.append(configuration)
            return connection_result

    monkeypatch.setattr("eor_control.ui.PhysicalHardwareConnectionTester", FakeTester)
    monkeypatch.setattr(
        window,
        "_activate_hardware",
        lambda _configuration, result=None, **_kwargs: activated.append(result),
    )
    monkeypatch.setattr(QTimer, "singleShot", lambda _delay, callback: callback())

    window._schedule_hardware_reconnect(hardware, run_connection_test=True)

    assert tested == [hardware]
    assert activated == [connection_result]
    window.close()


def test_invalid_last_run_mode_falls_back_to_simulation(tmp_path: Path) -> None:
    application()
    settings = QSettings(str(tmp_path / "invalid.ini"), QSettings.Format.IniFormat)
    settings.setValue("application/last_run_mode", "unknown")

    window = build_simulated_dashboard(tmp_path / "raw.csv", settings=settings)

    assert window._preferred_run_mode is RunMode.SIMULATION
    window.close()


def test_hardware_disconnect_releases_and_reconnects_without_settings_dialog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    jacket = SimulatedPump()
    injection = SimulatedPump()
    daq = SimulatedDataAcquisition()
    devices = DeviceControlService(
        jacket_pump=jacket,
        injection_pump=injection,
        daq=daq,
        mode=RunMode.HARDWARE,
    )
    devices.authorize_hardware(DeviceControlService.HARDWARE_CONFIRMATION)
    devices.connect()
    window._devices = devices
    window._run_mode = RunMode.HARDWARE

    window._disconnect_devices()

    assert not jacket.connected
    assert not injection.connected
    assert not devices.status.hardware_authorized
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )

    window._connect_devices()

    assert jacket.connected
    assert injection.connected
    assert devices.status.hardware_authorized
    window._disconnect_devices()
    window.close()


def test_critical_hardware_fault_stays_latched_without_recheck_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    window._hardware_status_timer.stop()
    application().processEvents()
    jacket = SimulatedPump()
    injection = SimulatedPump()
    devices = DeviceControlService(
        jacket_pump=jacket,
        injection_pump=injection,
        daq=SimulatedDataAcquisition(),
        mode=RunMode.HARDWARE,
    )
    devices.authorize_hardware(DeviceControlService.HARDWARE_CONFIRMATION)
    devices.connect()

    class PumpControl:
        safe_stopped = False

        def set_remote_supervision_active(self, _active: bool) -> None:
            return

        def observe_safe_stop(self) -> None:
            self.safe_stopped = True

    pump_control = PumpControl()
    window._devices = devices
    window._pump_control = pump_control  # type: ignore[assignment]
    window._run_mode = RunMode.HARDWARE
    window._preferred_run_mode = RunMode.HARDWARE
    simulation_calls: list[tuple[bool, bool]] = []
    errors: list[str] = []
    opened: list[bool] = []
    status_rechecks: list[bool] = []
    monkeypatch.setattr(
        window,
        "_activate_simulation",
        lambda *, preserve_preferred_mode, ignore_cleanup_errors: simulation_calls.append(
            (preserve_preferred_mode, ignore_cleanup_errors)
        ),
    )
    monkeypatch.setattr(window, "_show_error", errors.append)
    monkeypatch.setattr(window, "_open_device_settings", lambda: opened.append(True))
    monkeypatch.setattr(
        window,
        "_refresh_active_hardware_status",
        lambda: status_rechecks.append(True),
    )

    window._emergency_stop()
    application().processEvents()

    assert jacket.connected
    assert injection.connected
    assert devices.status.state is ApplicationState.FAULT
    assert devices.status.measurement is MeasurementState.STOPPED_BY_FAULT
    assert devices.status.fault_reason is not None
    assert "vészleállítás" in devices.status.fault_reason
    assert devices.status.hardware_authorized
    assert pump_control.safe_stopped
    assert simulation_calls == []
    assert errors and "HARDWARE mód" in errors[0]
    assert opened == []
    assert status_rechecks == []
    assert not window._alarm_label.isHidden()
    window._alarm_close_button.click()
    application().processEvents()
    assert devices.status.state is ApplicationState.READY
    assert status_rechecks == [True]
    assert window._alarm_label.isHidden()
    window._pump_control = None
    window._run_mode = RunMode.SIMULATION
    window.close()


def test_alarm_close_restores_simulation_ready_state(tmp_path: Path) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")

    assert all(button.text() != "Hiba nyugtázása" for button in window.findChildren(QPushButton))
    window._emergency_stop()

    assert window._devices.status.state is ApplicationState.FAULT
    assert not window._alarm_close_button.isHidden()

    window._alarm_close_button.click()

    assert window._devices.status.state is ApplicationState.READY
    assert window._alarm_label.isHidden()
    assert window._active_alarm_text == "Nincs aktív riasztás"
    window.close()


def test_alarm_close_refuses_unsafe_fresh_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    injection = window._devices._injection_pump
    assert isinstance(injection, SimulatedPump)
    injection.pressure_bar = 500.0
    errors: list[str] = []
    monkeypatch.setattr(window, "_show_error", errors.append)
    window._emergency_stop()

    window._alarm_close_button.click()

    assert window._devices.status.state is ApplicationState.FAULT
    assert not window._alarm_label.isHidden()
    assert errors and "továbbra is hibát jelez" in errors[-1]

    application().processEvents()
    injection.pressure_bar = 100.0
    window._alarm_close_button.click()
    application().processEvents()

    assert window._devices.status.state is ApplicationState.READY
    assert window._alarm_label.isHidden()
    window.close()


def test_background_alert_flashes_taskbar_once_per_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    taskbar_alerts: list[bool] = []
    window._last_notification_key = None
    monkeypatch.setattr(window, "isMinimized", lambda: True)
    monkeypatch.setattr(window, "_request_taskbar_attention", lambda: taskbar_alerts.append(True))

    window._notify_user(
        "Biztonsági riasztás",
        "Teszt hiba",
        critical=True,
        notification_key="alarm:test",
    )
    window._notify_user(
        "Biztonsági riasztás",
        "Teszt hiba",
        critical=True,
        notification_key="alarm:test",
    )

    assert taskbar_alerts == [True]
    window.close()


def test_system_tray_menu_offers_safe_application_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")

    assert window._tray_icon.contextMenu() is window._tray_menu
    assert [
        action.text() for action in window._tray_menu.actions() if not action.isSeparator()
    ] == ["Ablak megnyitása", "Program bezárása"]
    assert window._tray_quit_action.objectName() == "system_tray_quit_action"
    close_requests: list[bool] = []
    monkeypatch.setattr(window, "close", lambda: close_requests.append(True) or False)

    window._quit_from_tray()

    assert close_requests == [True]
    window._control_loop.close()
    window._projects.close()
    window._nas_sync.close()
    window._tray_icon.hide()


def test_window_shutdown_requests_safe_state_from_ready_devices(tmp_path: Path) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    jacket = window._devices._jacket_pump
    injection = window._devices._injection_pump
    daq = window._devices._daq

    window.close()

    assert window._devices.status.state is ApplicationState.IDLE
    assert jacket.stop_requested
    assert injection.stop_requested
    assert daq.safe_state_requested
    assert window._valve.safe_state_requested
    # A cycle signal queued before closeEvent may be delivered after the NAS
    # queue has closed; shutdown callbacks must become harmless no-ops.
    window._refresh_recording_status()


def test_dashboard_places_jacket_pressure_control_below_bes_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    service = window._pump_control
    assert service is not None
    window._run_mode = RunMode.HARDWARE
    window._devices.start()
    window._devices.set_measurement_state(MeasurementState.RUNNING)
    applied: list[tuple[float, float]] = []
    monkeypatch.setattr(
        service,
        "apply_jacket_holding_pressure",
        lambda requested, *, maximum_pressure_bar: (
            applied.append((requested, maximum_pressure_bar)) or requested
        ),
    )
    window._refresh_state()

    assert window.findChild(QWidget, "dashboard_pump_start_controls") is None
    assert window._jacket_pressure_box.title() == "KÖP tartási nyomás"
    assert window._jacket_holding_state.text() == "NEM AKTÍV"
    service._states[PumpRole.JACKET] = PumpPreparationState(
        remote=True,
        configured=True,
        running=True,
        mode=PumpOperatingMode.CONSTANT_PRESSURE,
        target=135.0,
    )
    window._refresh_state()
    assert window._jacket_holding_state.text() == "NYOMÁSTARTÁS"
    sidebar_layout = window._jacket_pressure_box.parentWidget().layout()
    assert sidebar_layout is not None
    assert sidebar_layout.indexOf(window._jacket_pressure_box) == (
        sidebar_layout.indexOf(window._dashboard_boxes["measurement_flow"]) + 1
    )
    window._new_jacket_pressure.setValue(135.0)
    window._apply_jacket_pressure_button.click()
    for _ in range(100):
        application().processEvents()
        if applied:
            break
        sleep(0.01)

    assert applied == [(135.0, window._max_jacket.value())]
    assert window._current_jacket_pressure.text() == "135.000 bar"
    window.close()


def test_measurement_start_preflight_accepts_finite_voltage_outside_nominal_span(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    project_path = tmp_path / "projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="Preflight project",
            configuration={},
            calibration_snapshot={},
        )
        stage = repository.add_stage(project.id, "Preflight stage")
    settings = QSettings(str(tmp_path / "preflight.ini"), QSettings.Format.IniFormat)
    settings.setValue("project/last_project_id", project.id)
    settings.setValue("project/last_stage_id", stage.id)
    window = build_simulated_dashboard(tmp_path / "raw.csv", project_path, settings=settings)
    window._set_developer_mode(True)
    window._devices._daq.inputs["line_pressure"] = -1.188189
    errors: list[str] = []
    monkeypatch.setattr(window, "_show_error", errors.append)
    assert window._pump_control is not None
    monkeypatch.setattr(
        window._pump_control,
        "apply_measurement_flow",
        lambda _requested: pytest.fail("measurement start must not issue a pump flow command"),
    )
    monkeypatch.setattr(
        window._pump_control,
        "prepare_measurement_pumps",
        lambda *_args, **_kwargs: pytest.fail(
            "direct measurement start must not prepare the pumps"
        ),
    )
    window._start()

    for _ in range(100):
        application().processEvents()
        if errors:
            break
        sleep(0.01)

    assert window._devices.status.state is ApplicationState.RUNNING
    assert window._runtime.running
    assert not errors
    window._stop()
    window.close()


def test_simulation_measurement_start_requires_developer_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    project_path = tmp_path / "projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="Simulation preparation",
            configuration={},
            calibration_snapshot={},
        )
        stage = repository.add_stage(project.id, "Preparation stage")
    settings = QSettings(str(tmp_path / "simulation-preparation.ini"), QSettings.Format.IniFormat)
    settings.setValue("project/last_project_id", project.id)
    settings.setValue("project/last_stage_id", stage.id)
    window = build_simulated_dashboard(tmp_path / "raw.csv", project_path, settings=settings)
    preflight_requests: list[bool] = []
    errors: list[str] = []
    monkeypatch.setattr(window, "_show_error", errors.append)
    monkeypatch.setattr(
        window,
        "_start_measurement_preflight",
        lambda *, start_measurement: preflight_requests.append(start_measurement),
    )

    window._refresh_state()

    assert window._devices.status.state is ApplicationState.READY
    assert window._prepare_button.isEnabled()
    assert not window._start_button.isEnabled()
    window._prepare()
    window._start()
    assert preflight_requests == [False]
    assert errors == ["Szimulációs mérés csak bekapcsolt Developer módban indítható."]

    window._set_developer_mode(True)

    assert window._start_button.isEnabled()
    window._start()
    assert preflight_requests == [False, True]
    assert len(errors) == 1
    window.close()


def test_measurement_starts_with_preselected_automatic_valve_mode(
    tmp_path: Path,
) -> None:
    application()
    project_path = tmp_path / "projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="Automatic start project",
            configuration={},
            calibration_snapshot={},
        )
        stage = repository.add_stage(project.id, "Automatic stage")
    settings = QSettings(str(tmp_path / "automatic-start.ini"), QSettings.Format.IniFormat)
    settings.setValue("project/last_project_id", project.id)
    settings.setValue("project/last_stage_id", stage.id)
    window = build_simulated_dashboard(tmp_path / "raw.csv", project_path, settings=settings)
    window._set_developer_mode(True)
    window._mode.setCurrentIndex(window._mode.findData(ControlMode.AUTOMATIC))

    window._start()
    deadline = monotonic() + 2.0
    while monotonic() < deadline:
        application().processEvents()
        result = window._last_cycle_result
        if result is not None and result.command.mode is ControlMode.AUTOMATIC:
            break
        sleep(0.01)

    assert window._runtime.running
    assert window._runtime._current_settings().mode is ControlMode.AUTOMATIC
    assert window._last_cycle_result is not None
    assert window._last_cycle_result.command.mode is ControlMode.AUTOMATIC
    assert window._last_cycle_result.command.source is PressureSource.INJECTION_PUMP
    window._stop()
    window.close()


def test_simulation_preparation_unlocks_measurement_start_only_after_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = application()
    project_path = tmp_path / "projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="Prepared simulation",
            configuration={},
            calibration_snapshot={},
        )
        stage = repository.add_stage(project.id, "Prepared stage")
    settings = QSettings(str(tmp_path / "prepared-simulation.ini"), QSettings.Format.IniFormat)
    settings.setValue("project/last_project_id", project.id)
    settings.setValue("project/last_stage_id", stage.id)
    window = build_simulated_dashboard(tmp_path / "raw.csv", project_path, settings=settings)
    assert window._pump_control is not None
    monkeypatch.setattr(
        MeasurementPumpStartupDialog,
        "show",
        lambda dialog: dialog.accept(),
    )
    preparation_calls: list[tuple[MeasurementPumpPlan, PumpControlTiming]] = []

    def capture_preparation(plan: MeasurementPumpPlan, **kwargs: object) -> None:
        timing = kwargs["timing"]
        assert isinstance(timing, PumpControlTiming)
        preparation_calls.append((plan, timing))

    monkeypatch.setattr(
        window._pump_control,
        "prepare_measurement_pumps",
        capture_preparation,
    )

    window._begin_measurement_after_preflight()
    assert window.isEnabled()
    for _ in range(100):
        app.processEvents()
        if window._devices.status.measurement is MeasurementState.WAITING_CONFIRMATION:
            break
        sleep(0.01)

    assert window._devices.status.state is ApplicationState.RUNNING
    assert window._devices.status.measurement is MeasurementState.WAITING_CONFIRMATION
    assert not window._start_button.isEnabled()
    window._set_developer_mode(True)
    assert window._start_button.isEnabled()
    assert not window._prepare_button.isEnabled()
    assert len(preparation_calls) == 1
    assert preparation_calls[0][0] == window._pending_measurement_pump_plan
    assert preparation_calls[0][1].control_interval_seconds == pytest.approx(
        window._runtime.control_interval_seconds
    )
    window._devices.stop()
    window.close()


def test_active_hardware_ready_state_refreshes_dashboard_without_measurement(
    tmp_path: Path,
) -> None:
    app = application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )
    window._hardware_status_timer.stop()
    window._run_mode = RunMode.HARDWARE
    window._hardware_status_generation += 1

    window._refresh_active_hardware_status()
    for _ in range(100):
        app.processEvents()
        if window._last_hardware_status_record is not None:
            break
        sleep(0.01)

    assert window._devices.status.state is ApplicationState.READY
    assert not window._runtime.running
    assert window._last_cycle_result is None
    jacket_value, jacket_unit = window._jacket_label.text().split()
    injection_value, injection_unit = window._injection_label.text().split()
    assert jacket_unit == injection_unit == "bar"
    assert len(jacket_value.partition(",")[2]) <= 3
    assert len(injection_value.partition(",")[2]) <= 3
    assert float(jacket_value.replace(",", ".")) == pytest.approx(120.0, abs=0.01)
    assert float(injection_value.replace(",", ".")) == pytest.approx(100.0, abs=0.01)
    assert window._connection_labels["jacket"].text() == "KAPCSOLÓDVA"
    assert window._connection_labels["line_daq"].text().startswith("GOOD")
    assert window._valve_label.text() == "SAFE | 1.000 V"
    assert len(window._times) == 0
    window._run_mode = RunMode.SIMULATION
    window.close()


def test_pressure_dashboard_connections_use_sample_quality_not_enabled_flag(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3"
    )
    snapshot = MeasurementSnapshot(
        recorded_at=datetime(2026, 8, 14, 10, 30, tzinfo=UTC),
        monotonic_seconds=5.0,
        jacket_pump=PumpStatus(120.0, 0.0, 250.0),
        injection_pump=PumpStatus(100.0, 0.0, 250.0),
        line_pressure_bar=100.0,
        differential_pressure_bar=2.0,
        valve_percent=0.0,
        line_pressure_reading=AnalogPressureReading(
            2.0,
            2.0,
            2.0,
            100.0,
            100.0,
            datetime(2026, 8, 14, 10, 30, tzinfo=UTC),
            5.0,
            1.2,
            DataQuality.STALE,
            "sample timeout",
            20,
            2.0,
            2.0,
            "Dev1/ai0",
            "DIFFERENTIAL",
        ),
        differential_pressure_reading=AnalogPressureReading(
            1.2,
            1.2,
            1.2,
            2.0,
            2.0,
            datetime(2026, 8, 14, 10, 30, tzinfo=UTC),
            5.0,
            1.4,
            DataQuality.OUT_OF_RANGE,
            "differential electrical limit",
            20,
            1.2,
            1.2,
            "Dev1/ai1",
            "DIFFERENTIAL",
        ),
    )

    window._apply_idle_hardware_record(MeasurementRecord(snapshot, 0.0, "Teszt"))

    status = window._connection_labels["line_daq"].text()
    assert status.startswith("STALE")
    assert "1.200 s" in status
    assert "sample timeout" in status
    differential_status = window._connection_labels["delta_daq"].text()
    assert differential_status.startswith("OUT_OF_RANGE")
    assert "1.400 s" in differential_status
    assert "differential electrical limit" in differential_status
    window.close()


def test_hardware_preparation_progress_refreshes_dashboard_values(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )
    window._run_mode = RunMode.HARDWARE
    window._preflight_active = True
    window._devices.start()
    snapshot = MeasurementSnapshot(
        recorded_at=datetime(2026, 8, 6, 10, 30, tzinfo=UTC),
        monotonic_seconds=1.0,
        jacket_pump=PumpStatus(135.125, 4.0, 249.0),
        injection_pump=PumpStatus(104.75, 3.0, 248.0),
        line_pressure_bar=88.625,
        differential_pressure_bar=1.375,
        valve_percent=0.0,
        quality=DataQuality.GOOD,
    )
    record = MeasurementRecord(snapshot, 0.0, "Előkészítés")

    window._measurement_pump_startup_progress(record)

    assert window._last_hardware_status_record is record
    assert window._jacket_label.text() == "135,125 bar"
    assert window._injection_label.text() == "104,75 bar"
    assert window._line_label.text() == "88,625 bar"
    assert window._delta_label.text() == "1,375 bar"
    assert window._pressure_margin_label.text() == "30,375 bar"
    assert not window._times
    window._preflight_active = False
    window._run_mode = RunMode.SIMULATION
    window._devices.stop()
    window.close()


def test_dashboard_marks_negative_pressure_margin_as_non_latching_warning(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )
    snapshot = MeasurementSnapshot(
        recorded_at=datetime(2026, 8, 28, 10, 30, tzinfo=UTC),
        monotonic_seconds=1.0,
        jacket_pump=PumpStatus(90.0, 0.0, 250.0),
        injection_pump=PumpStatus(100.0, 8.0, 240.0),
        line_pressure_bar=100.0,
        differential_pressure_bar=2.0,
        valve_percent=0.0,
        quality=DataQuality.GOOD,
    )

    window._apply_idle_hardware_record(MeasurementRecord(snapshot, 0.0, "Teszt"))

    assert window._pressure_margin_label.text() == "-10 bar"
    assert "#f57f17" in window._pressure_margin_label.styleSheet()
    assert "FIGYELMEZTETÉS" in window._pressure_margin_label.toolTip()
    assert window._active_alarm_text == "Nincs aktív riasztás"
    assert window._devices.status.state is not ApplicationState.FAULT
    window.close()


def test_hardware_start_supports_manual_and_prepared_pump_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )
    window._run_mode = RunMode.HARDWARE
    preflight_requests: list[bool] = []
    runtime_starts: list[bool] = []
    monkeypatch.setattr(
        window,
        "_start_measurement_preflight",
        lambda *, start_measurement: preflight_requests.append(start_measurement),
    )
    monkeypatch.setattr(
        window,
        "_start_measurement_runtime",
        lambda: runtime_starts.append(True),
    )

    assert window._primary_control_buttons[:2] == (
        window._start_button,
        window._prepare_button,
    )
    assert window._prepare_button.text() == "Előkészítés"
    window._start()
    assert preflight_requests == [True]
    assert not runtime_starts

    window._devices.start()
    window._devices.set_measurement_state(MeasurementState.WAITING_CONFIRMATION)
    window._pending_measurement_pump_plan = window._default_measurement_pump_plan()
    window._refresh_state()
    assert window._state_label.text() == "ELŐKÉSZÍTVE"
    window._start()

    assert runtime_starts == [True]
    window._run_mode = RunMode.SIMULATION
    window._devices.stop()
    window.close()


def test_automatic_hardware_activation_enables_start_and_preparation_buttons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    project_path = tmp_path / "projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="Automatic hardware activation",
            configuration={},
            calibration_snapshot={},
        )
        stage = repository.add_stage(project.id, "Hardware stage")
    settings = QSettings(str(tmp_path / "automatic-hardware.ini"), QSettings.Format.IniFormat)
    settings.setValue("project/last_project_id", project.id)
    settings.setValue("project/last_stage_id", stage.id)
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", project_path, settings=settings
    )
    window._run_mode = RunMode.HARDWARE
    window._devices._hardware_authorized = True
    window._devices.set_connection_state(HardwareConnectionState.CONNECTED)
    window._hardware_connection_result = None
    monkeypatch.setattr(window, "_hardware_matches_global_profile", lambda: True)

    window._refresh_state()

    assert window._prepare_button.isEnabled()
    assert window._start_button.isEnabled()
    window._run_mode = RunMode.SIMULATION
    window._devices.stop()
    window.close()


def test_valve_card_always_shows_current_safe_or_commanded_state(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )

    assert window._valve_label.text() == "SAFE | 1.000 V"
    assert window._connection_labels["valve"].text() == "SZIMULÁCIÓ — SAFE"

    snapshot = MeasurementSnapshot(
        recorded_at=datetime(2026, 8, 6, 10, 30, tzinfo=UTC),
        monotonic_seconds=1.0,
        jacket_pump=PumpStatus(120.0, 0.0, 250.0),
        injection_pump=PumpStatus(90.0, 8.0, 240.0),
        line_pressure_bar=91.0,
        differential_pressure_bar=2.0,
        valve_percent=0.0,
        quality=DataQuality.GOOD,
    )
    record = MeasurementRecord(snapshot, 0.0, "Teszt szakasz")
    command = ValveCommand(True, 37.5, ControlMode.MANUAL, PressureSource.INJECTION_PUMP)
    window._devices.start()
    window._handle_cycle(ControlCycleResult(record, command))

    assert window._valve_label.text() == "37.5 % | 2.500 V"
    assert window._connection_labels["valve"].text() == "KAPCSOLÓDVA"

    window._devices.stop()
    window._reset_measurement_dashboard()
    window._refresh_state()

    assert window._valve_label.text() == "SAFE | 1.000 V"
    assert window._connection_labels["valve"].text() == "SZIMULÁCIÓ — SAFE"
    window.close()


def test_unavailable_line_pid_source_is_not_selectable(tmp_path: Path) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3"
    )

    window._set_line_pressure_source_available(False)
    assert window._source.findData(PressureSource.LINE_SENSOR) == -1
    window._set_line_pressure_source_available(True)
    assert window._source.findData(PressureSource.LINE_SENSOR) >= 0
    window.close()


def test_pid_diagnostics_copy_contains_source_timing_quality_and_configuration(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3"
    )
    window._set_developer_mode(False)
    pressure_reading = PumpPressureReading(
        91.0,
        5.0,
        0.2,
        12,
        DataQuality.GOOD,
        status_quality=DataQuality.GOOD,
    )
    snapshot = MeasurementSnapshot(
        recorded_at=datetime(2026, 8, 6, 10, 30, tzinfo=UTC),
        monotonic_seconds=5.2,
        jacket_pump=PumpStatus(120.0, 0.0, 250.0),
        injection_pump=PumpStatus(91.0, 8.0, 240.0),
        line_pressure_bar=92.0,
        differential_pressure_bar=2.0,
        valve_percent=25.0,
        injection_pressure_reading=pressure_reading,
    )
    pressure = PressureMeasurement(
        PressureSource.INJECTION_PUMP,
        91.0,
        91.0,
        5.0,
        0.2,
        12,
        DataQuality.GOOD,
    )
    command = ValveCommand(
        True,
        25.0,
        ControlMode.AUTOMATIC,
        PressureSource.INJECTION_PUMP,
        pid_state=PidState.ACTIVE,
        pressure_measurement=pressure,
        pid_measurement_bar=90.5,
    )
    diagnostics = PidDiagnostics(
        state=PidState.ACTIVE,
        measurement_dt_seconds=1.0,
        error_bar=9.5,
        p_term_percent=1.0,
        i_term_percent=2.0,
        d_term_percent=0.0,
        applied_output_percent=25.0,
        filtered_measurement_bar=90.5,
        reversal_count=2,
    )

    window._handle_cycle(
        ControlCycleResult(
            MeasurementRecord(snapshot, 0.0, "Teszt"),
            command,
            valve_voltage=2.0,
            pid_diagnostics=diagnostics,
            applied_output_percent=25.0,
        )
    )
    window._copy_pid_diagnostics()
    copied = QApplication.clipboard().text()

    for field in (
        "source=injection_pump",
        "prefiltered_pressure_bar=91.0",
        "quality=good",
        "pump_status_quality=good",
        "reversal_count=2",
        "configuration_kp=",
        "configuration_filter_time_constant_seconds=",
    ):
        assert field in copied
    assert "Felügyeleti ciklus:" in window._pid_timing_label.text()
    assert "Forrás mintavételi/polling ideje:" in window._pid_timing_label.text()
    assert len(window._pid_event_points) == 0  # Hidden PID markers are not constructed.
    assert window._pid_valve_outputs[-1] == pytest.approx(25.0)
    assert not window._pid_valve_curve.isVisible()
    assert not window._pid_event_scatter.isVisible()
    assert window._plot.plotItem.legend is not None
    assert len(window._plot.plotItem.legend.items) == 5
    assert not {
        "PID nyers",
        "PID szűrt",
        "PID célérték",
        "Szelepállás",
        "PID-frissítések és állapotok",
    }.intersection(checkbox.text() for checkbox in window.findChildren(QCheckBox))
    window._set_developer_mode(True)
    assert window._pid_raw_curve.isVisible()
    assert window._pid_filtered_curve.isVisible()
    assert window._pid_setpoint_curve.isVisible()
    assert window._pid_valve_curve.isVisible()
    assert window._pid_event_scatter.isVisible()
    assert len(window._plot.plotItem.legend.items) == 10
    window._set_developer_mode(False)
    assert not window._pid_raw_curve.isVisible()
    assert not window._pid_event_scatter.isVisible()
    assert len(window._plot.plotItem.legend.items) == 5
    window.close()


def test_running_source_switch_rejects_stale_source_without_changing_active_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3"
    )
    stale_line = AnalogPressureReading(
        last_raw_voltage=2.0,
        median_voltage=2.0,
        filtered_voltage=2.0,
        raw_pressure_bar=100.0,
        filtered_pressure_bar=100.0,
        measured_at=datetime.now(UTC),
        monotonic_seconds=1.0,
        sample_age_seconds=3.0,
        quality=DataQuality.STALE,
        sequence=4,
    )
    snapshot = MeasurementSnapshot(
        recorded_at=datetime.now(UTC),
        monotonic_seconds=4.0,
        jacket_pump=PumpStatus(120.0, 0.0, 250.0),
        injection_pump=PumpStatus(90.0, 8.0, 240.0),
        line_pressure_bar=100.0,
        differential_pressure_bar=2.0,
        valve_percent=25.0,
        line_pressure_reading=stale_line,
    )
    window._last_cycle_result = ControlCycleResult(
        MeasurementRecord(snapshot, 0.0, "Teszt"),
        ValveCommand(True, 25.0, ControlMode.AUTOMATIC, PressureSource.INJECTION_PUMP),
    )
    monkeypatch.setattr(type(window._runtime), "running", property(lambda _self: True))
    errors: list[str] = []
    monkeypatch.setattr(window, "_show_error", errors.append)
    window._source.setCurrentIndex(window._source.findData(PressureSource.LINE_SENSOR))

    assert not window._confirm_pending_pressure_source()
    assert window._confirmed_pressure_source is PressureSource.INJECTION_PUMP
    assert errors and "nincs friss, GOOD mintája" in errors[-1]
    window.close()


def test_right_side_control_inputs_explain_when_changes_take_effect(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )

    fields = (
        window._stage,
        window._new_measurement_flow,
        window._mode,
        window._source,
        window._manual_output,
        window._setpoint,
        window._recording_interval,
        window._pid_profile,
        window._kp,
        window._ki,
        window._kd,
        window._direction,
        window._output_min,
        window._output_max,
        window._pid_deadband,
        window._pid_output_rate,
        window._pid_filter_alpha,
        window._pid_reversal_interval,
        window._pid_reversal_deadband,
        window._pid_max_reversals,
    )
    assert all(field.toolTip().strip() for field in fields)
    assert "önmagában nem mozgatja" in window._mode.toolTip()
    assert "Kézi módban" in window._manual_output.toolTip()
    assert "Automata módban" in window._setpoint.toolTip()
    assert "automatikusan" in window._kp.toolTip()
    assert "nem változtatja meg azonnal" in window._new_measurement_flow.toolTip()
    assert window._apply_pid_button.toolTip().strip()
    assert window._apply_measurement_flow_button.toolTip().strip()
    window.close()


def test_pid_application_status_has_non_overlapping_wrapped_area(tmp_path: Path) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )
    window._pid_application_status.setText(
        "A PID-paraméterek mérés közben automatikusan frissülnek, és a következő "
        "felügyelt vezérlési ciklusban lépnek életbe."
    )

    status = window._pid_application_status
    form = window._pid_settings_panel.layout()
    assert isinstance(form, QFormLayout)
    _row, role = form.getWidgetPosition(window._pid_application_status_block)
    minimum_lines_height = status.fontMetrics().lineSpacing() * 3
    assert role == QFormLayout.ItemRole.SpanningRole
    assert status.isReadOnly()
    assert status.lineWrapMode() == QTextEdit.LineWrapMode.WidgetWidth
    assert status.height() >= minimum_lines_height
    assert status.maximumHeight() >= minimum_lines_height
    assert status.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Fixed
    window.close()


def test_dashboard_layout_editor_hides_restores_and_persists_elements(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(str(tmp_path / "layout.ini"), QSettings.Format.IniFormat)
    project_path = tmp_path / "projects.sqlite3"
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        project_path,
        settings=settings,
    )
    appearance = window._create_appearance_settings_page()
    left_toggle = appearance.findChild(QCheckBox, "appearance_left_sidebar_visible")
    right_toggle = appearance.findChild(QCheckBox, "appearance_right_sidebar_visible")
    assert left_toggle is not None
    assert right_toggle is not None
    assert left_toggle.isChecked()
    assert right_toggle.isChecked()
    apply_appearance = appearance.findChild(QPushButton, "apply_appearance_settings")
    editor_button = appearance.findChild(QPushButton, "open_dashboard_layout_editor")
    assert apply_appearance is not None
    assert editor_button is not None
    left_toggle.setChecked(False)
    apply_appearance.click()
    assert window._dashboard_sidebars["left"].isHidden()
    left_toggle.setChecked(True)
    apply_appearance.click()
    assert not window._dashboard_sidebars["left"].isHidden()

    window._enter_layout_editor()

    assert not window._layout_editor_bar.isHidden()
    assert window._dashboard_boxes
    assert all(not box.editor_close_button.isHidden() for box in window._dashboard_boxes.values())
    line_box = window._dashboard_boxes["line_pressure"]
    line_box.editor_close_button.click()
    assert line_box.isHidden()
    assert not window._layout_element_buttons["box:line_pressure"].isChecked()

    window._layout_element_buttons["box:line_pressure"].click()
    assert not line_box.isHidden()
    assert window._layout_element_buttons["box:line_pressure"].isChecked()

    window._set_dashboard_box_visible("line_pressure", False)
    window._set_dashboard_sidebar_visible("left", False)
    window._leave_layout_editor()
    assert window._layout_editor_bar.isHidden()
    window.close()

    restored = build_simulated_dashboard(
        tmp_path / "restored.csv",
        project_path,
        settings=QSettings(str(tmp_path / "layout.ini"), QSettings.Format.IniFormat),
    )
    assert restored._dashboard_boxes["line_pressure"].isHidden()
    assert restored._dashboard_sidebars["left"].isHidden()
    restored._reset_dashboard_layout()
    assert not restored._dashboard_boxes["line_pressure"].isHidden()
    assert not restored._dashboard_sidebars["left"].isHidden()
    restored.close()


def test_legacy_pid_filter_and_deadband_settings_are_migrated(tmp_path: Path) -> None:
    application()
    settings = QSettings(str(tmp_path / "legacy-pid.ini"), QSettings.Format.IniFormat)
    settings.setValue("pid/filter_alpha", 0.25)
    settings.setValue("pid/deadband_bar", 0.4)
    settings.setValue("developer/control_interval_seconds", 0.2)

    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
        settings=settings,
    )

    assert window._pid_filter_enabled.isChecked()
    assert window._pid_filter_time_constant.value() == pytest.approx(0.6952, abs=0.0001)
    assert window._pid_deadband.value() == pytest.approx(0.4)
    assert window._pid_deadband_exit.value() == pytest.approx(0.56)
    assert settings.value("pid/configuration_schema", type=int) == 2
    assert settings.value("pid/migrated_unvalidated", type=bool) is True
    window.close()


def test_running_measurement_keeps_critical_right_controls_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )
    errors: list[str] = []
    monkeypatch.setattr(window, "_show_error", errors.append)
    window._devices.start()

    window._set_dashboard_sidebar_visible("right", False)
    window._set_dashboard_box_visible("measurement_controls", False)

    assert not window._dashboard_sidebars["right"].isHidden()
    assert not window._dashboard_boxes["measurement_controls"].isHidden()
    assert len(errors) == 2
    window._devices.stop()
    window.close()


def test_running_pid_changes_require_explicit_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application()
    project_path = tmp_path / "projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="Élő PID projekt",
            configuration={},
            calibration_snapshot={},
        )
        stage = repository.add_stage(project.id, "PID szakasz")
    settings = QSettings(str(tmp_path / "pid.ini"), QSettings.Format.IniFormat)
    settings.setValue("project/last_project_id", project.id)
    settings.setValue("project/last_stage_id", stage.id)
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        project_path,
        settings=settings,
    )
    settings.setValue("pid/profile_validated", True)
    queued: list[PidParameters] = []
    monkeypatch.setattr(window._runtime, "update_pid", queued.append)
    window._devices.start()
    window._runtime.start(window._runtime_settings())

    automatic_index = window._mode.findData(ControlMode.AUTOMATIC)
    window._mode.setCurrentIndex(automatic_index)
    assert window._runtime._current_settings().mode is ControlMode.AUTOMATIC

    original_source = window._runtime._current_settings().source
    new_source = (
        PressureSource.LINE_SENSOR
        if original_source is PressureSource.INJECTION_PUMP
        else PressureSource.INJECTION_PUMP
    )
    window._source.setCurrentIndex(window._source.findData(new_source))
    window._kp.setValue(window._kp.value() + 0.5)
    deadline = monotonic() + 0.25
    while monotonic() < deadline:
        application().processEvents()
        sleep(0.01)

    assert queued == []
    assert window._runtime._current_settings().source is original_source
    assert window._apply_pid_button.isEnabled()
    assert "változatlan" in window._pid_application_status.toPlainText()

    monkeypatch.setattr(window, "_confirm_pending_pressure_source", lambda: True)
    window._apply_pid_button.click()

    assert len(queued) == 1
    assert queued[0].proportional_gain == window._kp.value()
    assert window._runtime._current_settings().source is new_source
    assert not window._apply_pid_button.isEnabled()
    assert settings.value("pid/profile_validated", type=bool) is True
    assert "következő vezérlési ciklus" in (window._pid_application_status.toPlainText())
    window._runtime.stop()
    window._devices.stop()
    window.close()


def test_preflight_does_not_require_safe_voltage_or_pid_validation_flags(
    tmp_path: Path,
) -> None:
    application()
    settings = QSettings(str(tmp_path / "obsolete-validation.ini"), QSettings.Format.IniFormat)
    settings.setValue("hardware/safe_output_validated", False)
    settings.setValue("pid/profile_validated", False)
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
        settings=settings,
    )
    assert not settings.contains("hardware/safe_output_validated")
    assert not settings.contains("pid/profile_validated")
    window._run_mode = RunMode.HARDWARE
    snapshot = MeasurementSnapshot(
        recorded_at=datetime(2026, 8, 6, 10, 30, tzinfo=UTC),
        monotonic_seconds=1.0,
        jacket_pump=PumpStatus(120.0, 0.0, 250.0),
        injection_pump=PumpStatus(90.0, 8.0, 240.0),
        line_pressure_bar=91.0,
        differential_pressure_bar=2.0,
        valve_percent=0.0,
        quality=DataQuality.GOOD,
    )

    report = window._build_preflight_report(MeasurementRecord(snapshot, 0.0, "Teszt szakasz"))
    physical_validation = report.for_key("physical_validation")

    assert report.for_key("pid_validation") is None
    assert physical_validation is not None
    assert physical_validation.status is PreflightStatus.WARNING
    assert PreflightReport((physical_validation,)).can_start
    assert "szelepirány" in physical_validation.detail
    assert "biztonsági nyomáshatárok" in physical_validation.detail
    assert "szenzorkalibrációk" in physical_validation.detail
    assert "pumpa MAX PRESS/SHUTDOWN" in physical_validation.detail
    assert "SAFE feszültség" not in physical_validation.detail
    summary = window._configuration_summary_text()
    assert "Nincs validált PID-hangolás" not in summary
    assert "PID-paraméterek: számszakilag érvényes" in summary
    window._run_mode = RunMode.SIMULATION
    window.close()


def test_preflight_reports_injection_pressure_above_jacket_as_warning(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        tmp_path / "projects.sqlite3",
    )
    snapshot = MeasurementSnapshot(
        recorded_at=datetime(2026, 8, 28, 10, 30, tzinfo=UTC),
        monotonic_seconds=1.0,
        jacket_pump=PumpStatus(90.0, 0.0, 250.0),
        injection_pump=PumpStatus(100.0, 8.0, 240.0),
        line_pressure_bar=100.0,
        differential_pressure_bar=2.0,
        valve_percent=0.0,
        quality=DataQuality.GOOD,
    )

    report = window._build_preflight_report(
        MeasurementRecord(snapshot, 0.0, "Teszt szakasz")
    )

    pressure_margin = report.for_key("pressure_margin")
    safety = report.for_key("safety")
    assert pressure_margin is not None
    assert pressure_margin.status is PreflightStatus.WARNING
    assert "Aktuális: -10.000 bar" in pressure_margin.detail
    assert safety is not None
    assert safety.status is PreflightStatus.PASSED
    pressure_report = PreflightReport((pressure_margin, safety))
    assert pressure_report.can_start
    assert pressure_report.has_warnings
    window.close()


def test_measurement_fields_follow_runtime_editability(tmp_path: Path) -> None:
    application()
    project_path = tmp_path / "projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="Mezőzárolási projekt",
            configuration={},
            calibration_snapshot={},
        )
        stage = repository.add_stage(project.id, "Aktív szakasz")
    settings = QSettings(str(tmp_path / "locking.ini"), QSettings.Format.IniFormat)
    settings.setValue("project/last_project_id", project.id)
    settings.setValue("project/last_stage_id", stage.id)
    window = build_simulated_dashboard(
        tmp_path / "raw.csv",
        project_path,
        settings=settings,
    )

    assert window._new_measurement_flow.isEnabled()
    window._devices.start()
    window._refresh_state()

    assert all(not field.isEnabled() for field in window._live_measurement_fields)
    assert not window._stage.isEnabled()
    assert not window._new_measurement_flow.isEnabled()

    window._runtime.start(window._runtime_settings())
    window._refresh_state()

    assert all(field.isEnabled() for field in window._live_measurement_fields)
    assert not window._stage.isEnabled()
    assert not window._new_measurement_flow.isEnabled()

    original_stage_id = window._stage.currentData()
    window._stage.addItem("Tiltott szakaszváltás", 999999)
    window._stage.setCurrentIndex(window._stage.findData(999999))

    assert window._stage.currentData() == original_stage_id

    window._runtime.pause()
    window._refresh_state()
    assert not window._stage.isEnabled()

    window._runtime.stop()
    window._devices.stop()
    window.close()


def test_dashboard_loads_projects_and_stages_from_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    application()
    assert application_icon_path().name == "icon.png"
    assert not application_icon().isNull()
    project_path = tmp_path / "projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="UI project",
            configuration={},
            calibration_snapshot={},
        )
        stage = repository.add_stage(
            project.id,
            "Water stage",
            fluid="water",
            target_pressure_bar=88.0,
            target_flow_ml_per_hour=10.0,
        )
        alternate_stage = repository.add_stage(project.id, "Oil stage", fluid="oil")

    settings_path = tmp_path / "config" / "AFKI" / "EORControl.ini"
    user_settings = QSettings(str(settings_path), QSettings.Format.IniFormat)
    user_settings.setValue("project/last_project_id", project.id)
    user_settings.setValue("project/last_stage_id", stage.id)
    window = build_simulated_dashboard(tmp_path / "raw.csv", project_path, settings=user_settings)
    project_selector = window.findChild(QComboBox, "project_selector")
    stage_selector = window.findChild(QComboBox, "stage_selector")

    assert project_selector is not None
    assert project_selector.currentText() == "UI project"
    assert stage_selector is not None
    assert stage_selector.currentText() == "Water stage"
    project_summary = window.findChild(QGroupBox, "active_project_summary")
    assert project_summary is not None
    assert project_summary.findChild(QComboBox, "stage_selector") is stage_selector
    assert stage_selector.isEnabled()
    stage_selector.setCurrentIndex(stage_selector.findData(alternate_stage.id))
    assert window._runtime_settings().active_stage == "Oil stage"
    assert window._active_stage_label.text() == "Oil stage"
    stage_selector.setCurrentIndex(stage_selector.findData(stage.id))
    assert window._active_project_label.text() == "UI project"
    assert window._active_stage_label.text() == "Water stage"
    pump_plan = window._default_measurement_pump_plan()
    assert pump_plan.jacket_target_pressure_bar == 108.0
    assert pump_plan.jacket_buildup_flow_ml_per_hour == 0.0
    assert pump_plan.injection_start_pressure_bar == 88.0
    assert pump_plan.injection_target_flow_ml_per_hour == 10.0
    window._max_jacket.setValue(155.0)
    window._max_injection.setValue(145.0)
    window._minimum_margin.setValue(12.0)
    remembered_plan = MeasurementPumpPlan(
        115.0,
        45.0,
        90.0,
        8.0,
        injection_measurement_flow_ml_per_hour=8.0,
        jacket_pressure_limit_bar=155.0,
        injection_pressure_limit_bar=145.0,
        minimum_jacket_margin_bar=12.0,
    )
    window._remember_measurement_pump_plan(remembered_plan)
    assert window._default_measurement_pump_plan() == remembered_plan
    assert not window._project_selector_required
    assert "SZIMULÁCIÓ" in window._current_mode_message
    assert "adatmentés aktív" in window._current_mode_message
    mode_banner = window.findChild(QLabel, "dashboard_mode_label")
    alarm_banner = window.findChild(QLabel, "dashboard_alarm_label")
    assert mode_banner is None
    assert alarm_banner is not None
    assert alarm_banner.isHidden()
    assert alarm_banner.text() == ""
    assert window._alarm_close_button.isHidden()
    assert window._active_alarm_text == "Nincs aktív riasztás"
    window._set_active_alarm("teszt biztonsági ok")
    retained_alarm = alarm_banner.text()
    assert not alarm_banner.isHidden()
    assert not window._alarm_close_button.isHidden()
    application().processEvents()
    window._set_active_alarm("teszt biztonsági ok")
    assert alarm_banner.text() == retained_alarm
    assert "Automatikus művelet" in retained_alarm
    assert "Következő lépés" in retained_alarm
    window._alarm_close_button.click()
    assert alarm_banner.isHidden()
    assert alarm_banner.text() == ""
    assert not window._developer_mode
    assert window._pid_settings_panel.isHidden()
    window._pid_settings_toggle.click()
    assert not window._pid_settings_panel.isHidden()
    assert not window._kp.isHidden()
    window._set_developer_mode(True)
    assert not window._kp.isHidden()
    window._set_developer_mode(False)
    assert not window._kp.isHidden()
    window._set_developer_mode(True)
    assert window._developer_view_action.isVisible()
    assert window._simulation_mode_action.isVisible()
    assert window._simulation_mode_action.isChecked()
    assert not any(button.text() == "Pumpavezérlés…" for button in window.findChildren(QPushButton))
    settings_action = next(
        action for action in window.menuBar().actions() if action.text() == "Beállítások"
    )
    assert settings_action.menu() is not None
    assert "Felügyelt pumpavezérlés…" not in (
        action.text() for action in settings_action.menu().actions()
    )
    assert user_settings.value("developer/enabled") is True
    assert window._setpoint.value() == 88.0
    assert "water" in window._active_stage_label.toolTip()
    assert "Projekt" in [action.text() for action in window.menuBar().actions()]
    assert "Megjelenítés" in [action.text() for action in window.menuBar().actions()]
    splitter = window.findChild(QSplitter, "dashboard_splitter")
    assert splitter is not None
    assert splitter.count() == 3
    assert splitter.handleWidth() == 5
    assert splitter.opaqueResize()
    assert splitter.widget(0).objectName() == "status_scroll_area"
    status_scroll = splitter.widget(0)
    assert isinstance(status_scroll, QScrollArea)
    assert status_scroll.widgetResizable()
    assert status_scroll.sizeAdjustPolicy() == (QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored)
    assert status_scroll.minimumWidth() == 170
    assert status_scroll.verticalScrollBarPolicy() == (Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    assert status_scroll.horizontalScrollBarPolicy() == (Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    assert status_scroll.widget() is not None
    assert status_scroll.widget().minimumWidth() == 0
    assert window._injection_flow_label.wordWrap()
    for label in (
        window._state_label,
        window._jacket_label,
        window._jacket_remaining_label,
        window._jacket_net_volume_label,
        window._injection_label,
        window._injection_remaining_label,
        window._injection_flow_label,
        window._injected_volume_label,
        window._line_label,
        window._delta_label,
        window._valve_label,
        *window._connection_labels.values(),
    ):
        assert "background:transparent" in label.styleSheet()
    banner_labels = {alarm_banner}
    for label in window.findChildren(QLabel):
        if label in banner_labels:
            continue
        assert "background:#" not in label.styleSheet().replace(" ", "").lower()
    assert splitter.widget(1).objectName() == "dashboard_measurement_tabs"
    assert splitter.widget(2).objectName() == "control_scroll_area"
    control_scroll = splitter.widget(2)
    assert isinstance(control_scroll, QScrollArea)
    assert control_scroll.widgetResizable()
    assert control_scroll.sizeAdjustPolicy() == (QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored)
    assert control_scroll.minimumWidth() == 260
    assert control_scroll.horizontalScrollBarPolicy() == (Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    assert control_scroll.verticalScrollBarPolicy() == (Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    assert control_scroll.widget() is not None
    assert control_scroll.widget().minimumWidth() == 0
    assert control_scroll.widget().sizePolicy().horizontalPolicy() == (QSizePolicy.Policy.Ignored)
    for wrapping_label in (
        window._recording_details_label,
        window._nas_runtime_label,
        window._configuration_summary_label,
        window._active_project_label,
    ):
        assert wrapping_label.wordWrap()
        assert wrapping_label.minimumWidth() == 0
        assert wrapping_label.sizePolicy().horizontalPolicy() == (QSizePolicy.Policy.Ignored)
    valve_settings = window.findChild(QGroupBox, "valve_control_settings")
    assert valve_settings is not None
    control_form = valve_settings.layout()
    assert isinstance(control_form, QFormLayout)
    assert control_form.rowWrapPolicy() == QFormLayout.RowWrapPolicy.WrapAllRows
    window.resize(1200, 420)
    window.show()
    application().processEvents()
    assert_input_fields_are_labelled(window)
    control_fields = (
        window._mode,
        window._source,
        window._manual_output,
        window._setpoint,
        window._recording_interval,
        window._pid_profile,
        window._kp,
        window._ki,
        window._kd,
        window._direction,
        window._output_min,
        window._output_max,
    )
    assert all(160 <= field.width() <= 240 for field in control_fields)
    assert 160 <= window._new_measurement_flow.width() <= 240
    assert len({button.width() for button in window._primary_control_buttons}) == 1
    assert all(
        button.width() >= control_scroll.viewport().width() - 40
        for button in window._primary_control_buttons
    )
    assert status_scroll.verticalScrollBar().isVisible()
    assert control_scroll.verticalScrollBar().isVisible()
    left_width = status_scroll.width()
    splitter.moveSplitter(splitter.handle(1).x() + 50, 1)
    application().processEvents()
    assert status_scroll.width() > left_width
    right_width = control_scroll.width()
    splitter.moveSplitter(splitter.handle(2).x() - 50, 2)
    application().processEvents()
    assert control_scroll.width() > right_width
    assert all(160 <= field.width() <= 240 for field in control_fields)
    assert window._new_measurement_flow.width() <= 240
    assert len({button.width() for button in window._primary_control_buttons}) == 1
    chart_splitter = window.findChild(QSplitter, "live_chart_splitter")
    assert chart_splitter is not None
    assert chart_splitter.count() == 2
    assert chart_splitter.widget(0).objectName() == "live_measurement_plot"
    assert chart_splitter.widget(1).objectName() == "live_injection_flow_plot"
    measurement_tabs = window.findChild(QTabWidget, "dashboard_measurement_tabs")
    assert measurement_tabs is not None
    assert measurement_tabs.count() == 2
    assert measurement_tabs.tabText(0) == "Élő mérés"
    assert measurement_tabs.tabText(1) == "Teljes mérés"
    assert isinstance(measurement_tabs.widget(1), MeasurementHistoryView)
    configuration = window._current_configuration()
    assert configuration["pid"]["direction"] == "reverse"
    window._apply_pid()
    context = window._selected_measurement_context()
    assert context is not None
    window._control_loop.start_or_resume_volume_tracking(context)
    window._devices.start()
    window._runtime.start(window._runtime_settings())
    # Display updates deliberately run at 2 Hz, independently of control I/O.
    deadline = monotonic() + 2.0
    while window._last_cycle_result is None and monotonic() < deadline:
        application().processEvents()
        sleep(0.01)
    assert window._last_cycle_result is not None
    assert window._valve.output_percent is not None
    assert window._connection_labels["jacket"].text() == "KAPCSOLÓDVA"
    assert window._connection_labels["line_daq"].text() == "KAPCSOLÓDVA"
    assert "ml" in window._jacket_remaining_label.text()
    assert "ml" in window._injection_remaining_label.text()
    assert "ml/h" in window._injection_flow_label.text()
    assert "Indítás óta nettó besajtolt:" in window._injected_volume_label.text()
    assert "Indítás óta nettó köpenytérfogat:" in (window._jacket_net_volume_label.text())
    x_values, _ = window._jacket_curve.getData()
    assert x_values is not None
    assert all(value >= 0.0 for value in x_values)
    assert window._plot.viewRange()[0][0] >= 0.0
    flow_x_values, flow_values = window._flow_curve.getData()
    assert flow_x_values is not None
    assert flow_values is not None
    assert len(flow_values) == len(flow_x_values)
    assert all(value >= 0.0 for value in flow_x_values)
    assert window._connect_button.isHidden()
    assert window._disconnect_button.isHidden()
    window._refresh_state()
    window._pause_measurement()
    paused_points = len(window._times)
    sleep(0.12)
    application().processEvents()
    assert window._runtime.paused
    assert len(window._times) == paused_points
    assert window._pause_button.text() == "Mérés folytatása"
    window._pause_measurement()
    assert not window._runtime.paused
    window._stop()
    assert window._devices.status.state is ApplicationState.READY
    assert not window._runtime.running
    assert window._start_button.text() == "Mérés folytatása"
    assert len(window._times) == 0
    assert window._jacket_label.text() == "— bar"
    measurement_path = window._measurement_writer.current_path
    assert measurement_path is not None
    assert measurement_path.name == "project.sqlite"
    assert measurement_path.is_file()
    assert tuple((tmp_path / "projects").rglob("project.sqlite"))
    assert not tuple((tmp_path / "projects").rglob("*_simulation_live_raw.csv"))
    window._open_measurement_history()
    assert window._measurement_tabs.currentWidget() is window._history_view
    history = window._history_view
    assert history._table.rows
    assert "Nincs rögzített minta" not in history._status.text()
    assert history._stage_plot.objectName() == "measurement_stage_timeline"
    assert history._checks["jacket_pressure_bar"].isChecked()
    assert not history._settings_panel.isHidden()
    history._settings_toggle.setChecked(False)
    assert not history._settings_panel.isVisible()
    assert history._settings_toggle.text() == "Beállítások megjelenítése ▼"
    history._settings_toggle.setChecked(True)
    assert not history._settings_panel.isHidden()
    assert history._settings_toggle.text() == "Beállítások elrejtése ▲"
    history._time_range.setCurrentIndex(4)
    assert history._custom_minutes.isEnabled()
    history._auto_y.setChecked(False)
    assert history._y_min.isEnabled()

    dialog = ProjectSettingsDialog(
        window._projects,
        selected_project_id=project.id,
        selected_stage_id=stage_selector.currentData(),
        configuration={},
        calibration_snapshot={},
        parent=window,
    )
    assert dialog.project_selector.currentText() == "UI project"
    assert dialog.stage_selector.currentText() == "Water stage"
    assert_input_fields_are_labelled(dialog)
    dialog.close()

    assert not window._measurement_settings_action.isCheckable()
    calibration_tabs = window._measurement_settings.findChild(
        QTabWidget, "calibration_settings_tabs"
    )
    assert calibration_tabs is not None
    assert calibration_tabs.count() == 2
    assert calibration_tabs.tabText(0) == "Érzékelők kalibrációja"
    assert calibration_tabs.tabText(1) == "Biztonsági határértékek"
    assert window._minimum_margin.minimum() == 0.1
    window._minimum_margin.setValue(10.0)
    assert window._minimum_margin.value() == 10.0
    assert window._pump_control is not None
    window._apply_measurement_settings()
    assert window._pump_control.minimum_jacket_margin_bar == pytest.approx(10.0)
    window._open_measurement_overview()
    overview = window._overview_dialog
    assert overview is not None
    overview.refresh()
    assert overview.value_labels["project"].text() == "UI project"
    assert overview.value_labels["stage"].text() == "Water stage"
    assert overview.value_labels["line_calibration"].text() == ("1–5 V → 0.000–400.000 bar")
    assert overview.value_labels["minimum_margin"].text() == "10.000 bar"
    overview.close()
    window._manual_output.setValue(33.0)
    window._recording_interval.setValue(7)
    window._set_theme("dark")
    assert "#11151a" in application().styleSheet()
    settings_path = Path(window._user_settings.fileName())
    assert settings_path.is_file()
    persisted_settings = QSettings(str(settings_path), QSettings.Format.IniFormat)
    assert persisted_settings.value("theme") == "dark"
    window.close()
    restored = build_simulated_dashboard(
        tmp_path / "restored.csv",
        project_path,
        settings=QSettings(str(settings_path), QSettings.Format.IniFormat),
    )
    assert restored._active_project_label.text() == "UI project"
    assert restored._active_stage_label.text() == "Water stage"
    assert restored._manual_output.value() == 33.0
    assert restored._recording_interval.value() == 7
    assert restored._theme_actions["dark"].isChecked()
    restored._set_theme("light")
    assert "#f5f7fa" in application().styleSheet()
    restored._set_theme("system")
    assert application().styleSheet() == SYSTEM_STYLESHEET

    def dev7_discovery() -> HardwareDiscovery:
        return HardwareDiscovery(
            serial_ports=(
                SerialPortInfo("COM3", "Kommunikációs port"),
                SerialPortInfo("COM4", "PCI Serial Port"),
            ),
            ni_input_channels=(
                NiPhysicalChannelInfo("Dev7/ai3", "Dev7", "NI USB-6001"),
                NiPhysicalChannelInfo("Dev7/ai4", "Dev7", "NI USB-6001"),
            ),
            ni_output_channels=(NiPhysicalChannelInfo("Dev7/ao1", "Dev7", "NI USB-6001"),),
        )

    device_dialog = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=restored._user_settings,
        current_mode=RunMode.SIMULATION,
        discoverer=dev7_discovery,
        parent=restored,
    )
    device_dialog.jacket_port.setCurrentIndex(device_dialog.jacket_port.findData("COM3"))
    device_dialog.injection_port.setCurrentIndex(device_dialog.injection_port.findData("COM4"))
    device_dialog.ni_device.setCurrentIndex(device_dialog.ni_device.findData("Dev7"))
    device_dialog.line_channel.setText("Dev7/ai3")
    device_dialog.delta_channel.setText("Dev7/ai4")
    device_dialog.valve_channel.setText("Dev7/ao1")
    device_dialog.terminal_configuration.setCurrentIndex(
        device_dialog.terminal_configuration.findData("DIFFERENTIAL")
    )
    device_dialog.pump_cabling_notes.setText("Gyári null-modem kábel")
    device_dialog.ni_wiring_notes.setText("Differenciális, közös föld nélkül")
    device_dialog._save_only()
    reopened_devices = DeviceSettingsDialog(
        UnusedTester(),  # type: ignore[arg-type]
        settings=restored._user_settings,
        current_mode=RunMode.SIMULATION,
        discoverer=dev7_discovery,
        parent=restored,
    )
    assert reopened_devices.line_channel.text() == "Dev7/ai3"
    assert reopened_devices.delta_channel.text() == "Dev7/ai4"
    assert reopened_devices.valve_channel.text() == "Dev7/ao1"
    assert reopened_devices.terminal_configuration.currentData() == "DIFFERENTIAL"
    assert reopened_devices.pump_cabling_notes.text() == "Gyári null-modem kábel"
    assert reopened_devices.ni_wiring_notes.text() == "Differenciális, közös föld nélkül"
    assert all(
        group.title() != "Helyszíni validáció felhasználói adatai"
        for group in reopened_devices.findChildren(QGroupBox)
    )
    assert reopened_devices._functional_test_button.isHidden()
    reopened_devices.close()
    device_dialog._configuration = device_dialog._read_configuration()
    device_dialog._test_passed(
        ConnectionTestResult(
            (
                DeviceConnectionResult(HardwareTestDevice.JACKET_PUMP, True, "260D jacket"),
                DeviceConnectionResult(HardwareTestDevice.INJECTION_PUMP, True, "260D injection"),
                DeviceConnectionResult(
                    HardwareTestDevice.LINE_PRESSURE, True, "Dev7/ai3: 2.0 V", 2.0
                ),
                DeviceConnectionResult(
                    HardwareTestDevice.DIFFERENTIAL_PRESSURE,
                    True,
                    "Dev7/ai4: 1.5 V",
                    1.5,
                ),
            )
        )
    )
    assert device_dialog._activate_button.isEnabled()
    device_dialog._activate()
    assert device_dialog.result() == device_dialog.DialogCode.Accepted

    logging_dialog = LoggingSettingsDialog(
        restored._diagnostics, restored._user_settings, parent=restored
    )
    assert_input_fields_are_labelled(logging_dialog)
    logging_dialog.enabled.setChecked(True)
    for category, checkbox in logging_dialog.category_checks.items():
        checkbox.setChecked(category is DiagnosticCategory.JACKET_PUMP)
    logging_dialog._save()
    restored._diagnostics.emit(DiagnosticCategory.NI_LINE, "RX", "hidden")
    restored._diagnostics.emit(DiagnosticCategory.JACKET_PUMP, "TX", "visible")
    restored._diagnostics.emit(DiagnosticCategory.JACKET_PUMP, "RX", "READY")
    developer = DeveloperViewDialog(restored._diagnostics, parent=restored)
    assert_input_fields_are_labelled(developer)
    developer.resize(700, 420)
    developer.show()
    application().processEvents()
    developer._refresh()
    assert developer.objectName() == "device_communication_dialog"
    assert developer._table.objectName() == "device_communication_table"
    assert developer._table.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
    assert developer._table.selectionBehavior() == (QAbstractItemView.SelectionBehavior.SelectRows)
    assert developer._table.sizeAdjustPolicy() == (
        QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored
    )
    assert developer._table.minimumWidth() == 0
    assert developer._table.horizontalHeader().sectionResizeMode(3) == (
        developer._table.horizontalHeader().ResizeMode.Stretch
    )
    assert developer._buttons.isVisible()
    assert developer._buttons.geometry().bottom() <= developer.contentsRect().bottom()
    developer._filter.setCurrentIndex(
        developer._filter.findData(DiagnosticCategory.JACKET_PUMP.value)
    )
    developer._rebuild()
    assert developer._table.rowCount() == 2
    assert developer._table.item(0, 3).text() == "EOR vezérlőalkalmazás"
    assert developer._table.item(0, 4).text() == "TX"
    assert developer._table.item(0, 5).text() == "Köpenypumpa"
    assert developer._table.item(0, 6).text() == "DASNET / RS-232"
    assert developer._table.item(0, 7).text() == "visible"
    assert developer._table.item(1, 3).text() == "Köpenypumpa"
    assert developer._table.item(1, 4).text() == "RX"
    assert developer._table.item(1, 5).text() == "EOR vezérlőalkalmazás"
    assert developer._table.item(1, 7).text() == "READY"
    assert "Köpenypumpa → EOR vezérlőalkalmazás" in (developer._table.item(1, 7).toolTip())
    developer.close()
    restored.close()


def test_dashboard_marks_warning_and_critical_alarms_on_graph(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    snapshot = MeasurementSnapshot(
        recorded_at=datetime(2026, 7, 23, 10, 30, tzinfo=UTC),
        monotonic_seconds=15.0,
        jacket_pump=PumpStatus(120.0, 0.0, 250.0),
        injection_pump=PumpStatus(90.0, 8.0, 240.0),
        line_pressure_bar=91.0,
        differential_pressure_bar=2.0,
        valve_percent=20.0,
        quality=DataQuality.STALE,
    )
    record = MeasurementRecord(snapshot, 1.0, "Teszt szakasz")
    command = ValveCommand(True, 20.0, ControlMode.MANUAL, PressureSource.INJECTION_PUMP)

    window._handle_cycle(ControlCycleResult(record, command))

    differential_x, differential_values = window._differential_curve.getData()
    assert differential_x is not None
    assert differential_values is not None
    assert differential_x.tolist() == [1.0]  # Recorded injected volume in mL.
    assert differential_values.tolist() == [2.0]
    assert len(window._alarm_points) == 1
    assert "FIGYELMEZTETÉS" in str(window._alarm_points[0]["data"])
    assert "Adatminőség: stale" in str(window._alarm_points[0]["data"])
    assert "Teszt szakasz" in str(window._alarm_points[0]["data"])

    critical_record = replace(record, safety_reasons=("nyomáshatár túllépve",))
    window._handle_cycle(ControlCycleResult(critical_record, command))

    assert len(window._alarm_points) == 2
    assert "KRITIKUS" in str(window._alarm_points[-1]["data"])
    assert "nyomáshatár túllépve" in str(window._alarm_points[-1]["data"])
    line_limit_record = replace(
        record,
        safety_reasons=(
            "line pressure limit exceeded: measured=401.000 bar; "
            "limit=400.000 bar; source=raw",
        ),
    )
    window._handle_cycle(ControlCycleResult(line_limit_record, command))
    line_alarm = str(window._alarm_points[-1]["data"])
    assert "LINE_PRESSURE_LIMIT" in line_alarm
    assert "measured=401.000 bar" in line_alarm
    assert "limit=400.000 bar" in line_alarm
    window._reset_measurement_dashboard()
    assert window._alarm_points == []
    window.close()


def test_plot_selection_survives_dashboard_reset_and_application_restart(tmp_path: Path) -> None:
    application()
    settings_path = tmp_path / "display.ini"
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3",
        settings=QSettings(str(settings_path), QSettings.Format.IniFormat),
    )
    window._set_developer_mode(True)
    legend = window._plot.plotItem.legend
    for curve in (window._jacket_curve, window._pid_raw_curve):
        sample = next(sample for sample, _label in legend.items if sample.item is curve)
        sample.mouseClickEvent(SimpleNamespace(
            button=lambda: Qt.MouseButton.LeftButton, accept=lambda: None,
        ))
        assert not curve.isVisible()
    window._history_view._checks["line_pressure_bar"].setChecked(False)
    window._history_view._checks["valve_percent"].setChecked(True)
    window._reset_measurement_dashboard()
    window._refresh_state()
    assert not window._jacket_curve.isVisible()
    assert not window._pid_raw_curve.isVisible()
    window._set_developer_mode(False)
    window._set_developer_mode(True)
    assert not window._pid_raw_curve.isVisible()
    window.close()

    restored = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3",
        settings=QSettings(str(settings_path), QSettings.Format.IniFormat),
    )
    restored._set_developer_mode(True)
    assert not restored._jacket_curve.isVisible()
    assert not restored._pid_raw_curve.isVisible()
    assert restored._injection_curve.isVisible()
    assert restored._pid_filtered_curve.isVisible()
    assert not restored._history_view._checks["line_pressure_bar"].isChecked()
    assert restored._history_view._checks["valve_percent"].isChecked()
    restored.close()


def test_live_plots_show_only_the_latest_ten_minutes(
    tmp_path: Path,
) -> None:
    application()
    window = build_simulated_dashboard(tmp_path / "raw.csv", tmp_path / "projects.sqlite3")
    snapshot = MeasurementSnapshot(
        recorded_at=datetime(2026, 8, 14, 10, 30, tzinfo=UTC),
        monotonic_seconds=10.0,
        jacket_pump=PumpStatus(120.0, 0.0, 250.0),
        injection_pump=PumpStatus(90.0, 8.0, 240.0),
        line_pressure_bar=91.0,
        differential_pressure_bar=2.0,
        valve_percent=20.0,
        quality=DataQuality.GOOD,
    )
    command = ValveCommand(True, 20.0, ControlMode.MANUAL, PressureSource.INJECTION_PUMP)

    window._handle_cycle(ControlCycleResult(MeasurementRecord(snapshot, 1.0, "Teszt"), command))
    later = replace(snapshot, monotonic_seconds=730.0)
    window._handle_cycle(ControlCycleResult(MeasurementRecord(later, 2.0, "Teszt"), command))

    assert list(window._times) == [730.0]
    assert window._plot.viewRange()[0] == pytest.approx([1.5, 2.5])
    assert window._flow_plot.viewRange()[0] == pytest.approx([1.5, 2.5])

    newest = replace(snapshot, monotonic_seconds=910.0)
    window._handle_cycle(ControlCycleResult(MeasurementRecord(newest, 4.0, "Teszt"), command))

    assert list(window._times) == [730.0, 910.0]
    assert window._plot.viewRange()[0] == pytest.approx([2.0, 4.0])
    assert window._flow_plot.viewRange()[0] == pytest.approx([2.0, 4.0])
    window.close()
