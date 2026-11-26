import os
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from eor_control.control import ControlMode, PressureSource, ValveCommand  # noqa: E402
from eor_control.control_loop import ControlCycleResult  # noqa: E402
from eor_control.domain import (  # noqa: E402
    DataQuality,
    MeasurementRecord,
    MeasurementSnapshot,
    PumpStatus,
)
from eor_control.ui import build_simulated_dashboard  # noqa: E402


def cycle(seconds: float = 1.0) -> ControlCycleResult:
    snapshot = MeasurementSnapshot(
        recorded_at=datetime.now(UTC), monotonic_seconds=seconds,
        jacket_pump=PumpStatus(120.0, 0.0, 250.0),
        injection_pump=PumpStatus(90.0, 8.0, 240.0),
        line_pressure_bar=91.0, differential_pressure_bar=2.0,
        valve_percent=20.0, quality=DataQuality.GOOD,
    )
    return ControlCycleResult(
        MeasurementRecord(snapshot, 1.0, "Test"),
        ValveCommand(True, 20.0, ControlMode.MANUAL, PressureSource.INJECTION_PUMP),
    )


def test_hidden_curves_receive_no_data(tmp_path: Path, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3",
        settings=QSettings(str(tmp_path / "display.ini"), QSettings.Format.IniFormat),
    )
    try:
        window._jacket_curve.hide()
        calls = []
        monkeypatch.setattr(window._jacket_curve, "setData", lambda *args: calls.append(args))
        window._handle_cycle(cycle())
        assert calls == []
        assert isinstance(window._injection_curve.xData, np.ndarray)
    finally:
        window.close()
        app.processEvents()


def test_display_timer_coalesces_and_economy_is_persisted(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "display.ini"), QSettings.Format.IniFormat)
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3", settings=settings,
    )
    try:
        assert window._display_timer.interval() == 500
        window._display_timer.stop()
        for seconds in range(20):
            window._runtime_bridge.publish_cycle(cycle(float(seconds)))
        app.processEvents()
        assert len(window._times) == 0
        window._handle_latest_cycle()
        assert list(window._times) == [19.0]
        control_interval = window._runtime.control_interval_seconds
        window._economy_action.setChecked(True)
        assert window._display_timer.interval() == 1000
        assert not any(item.isVisible() for item in window._live_plot_items.values())
        assert window._runtime.control_interval_seconds == control_interval
        assert settings.value("display/economy", False, type=bool)
        window._set_live_curve_visible("injection_pressure", True)
        for seconds in range(400):
            window._handle_cycle(cycle(float(seconds + 20)))
        assert len(window._injection_curve.xData) <= 300
        assert window._injection_curve.xData[-1] == 1.0  # Measured volume, not elapsed time.
        window._economy_action.setChecked(False)
        assert window._display_timer.interval() == 500
        assert window._jacket_curve.isVisible()
    finally:
        window.close()


def test_ring_wrap_and_views() -> None:
    from eor_control.live_plot import PlotSeries

    series = PlotSeries(4)
    for value in range(10):
        series.append(float(value))
    assert list(series) == [6.0, 7.0, 8.0, 9.0]
    assert np.shares_memory(series.view(), series.view())
    series.popleft()
    assert list(series) == [7.0, 8.0, 9.0]
    series.clear()
    assert not series


def test_live_render_keeps_samples_when_volume_returns_near_start(tmp_path: Path) -> None:
    from dataclasses import replace

    app = QApplication.instance() or QApplication([])
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3",
        settings=QSettings(str(tmp_path / "display.ini"), QSettings.Format.IniFormat),
    )
    try:
        window.show()
        app.processEvents()
        volumes = [float(value) for value in range(100)] + [1e-12]
        for seconds, volume in enumerate(volumes):
            result = cycle(float(seconds))
            window._handle_cycle(replace(result, record=replace(
                result.record, injected_volume_ml=volume,
            )))
        app.processEvents()
        for curve in (window._jacket_curve, window._flow_curve):
            # getData inspects pyqtgraph's display dataset, rather than xData input.
            x_values, y_values = curve.getData()
            np.testing.assert_array_equal(x_values, volumes)
            assert len(y_values) == len(volumes)
    finally:
        window.close()
        app.processEvents()


def test_stationary_simulation_has_visible_points_inside_axes(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3",
        settings=QSettings(str(tmp_path / "display.ini"), QSettings.Format.IniFormat),
    )
    try:
        for seconds in range(3):
            window._handle_cycle(cycle(float(seconds)))
        for curve, plot in (
            (window._jacket_curve, window._plot),
            (window._flow_curve, window._flow_plot),
        ):
            assert curve.opts["symbol"] is not None
            assert curve.scatter.points().size > 0
            lower, upper = plot.viewRange()[0]
            assert lower < 1.0 < upper
    finally:
        window.close()
        app.processEvents()


def test_simulation_start_advances_measured_volume_and_rendered_curve(tmp_path: Path) -> None:
    from time import monotonic, sleep

    from eor_control.projects import ProjectRepository
    from eor_control.simulators import VirtualSimulationClock

    app = QApplication.instance() or QApplication([])
    project_path = tmp_path / "projects.sqlite3"
    with ProjectRepository(project_path) as repository:
        project = repository.create_project(
            name="Moving simulation", configuration={}, calibration_snapshot={},
        )
        stage = repository.add_stage(project.id, "Water")
    settings = QSettings(str(tmp_path / "display.ini"), QSettings.Format.IniFormat)
    settings.setValue("project/last_project_id", project.id)
    settings.setValue("project/last_stage_id", stage.id)
    window = build_simulated_dashboard(tmp_path / "raw.csv", project_path, settings=settings)
    clock = VirtualSimulationClock()
    try:
        assert window._simulation_jacket is not None
        assert window._simulation_injection is not None
        window._simulation_jacket.clock = clock
        window._simulation_injection.clock = clock
        window._set_developer_mode(True)
        # Use the same start/preflight/runtime path as the operator's Start button.
        window._start()
        deadline = monotonic() + 3.0
        while not window._times and monotonic() < deadline:
            app.processEvents()
            sleep(0.01)
        assert window._times
        initial_volume = window._injected_volumes[-1]
        clock.advance(36.0)
        deadline = monotonic() + 3.0
        while window._injected_volumes[-1] <= initial_volume and monotonic() < deadline:
            app.processEvents()
            sleep(0.01)
        assert window._runtime.running
        assert window._injected_volumes[-1] > initial_volume
        for curve in (window._jacket_curve, window._flow_curve):
            x_values, _ = curve.getData()
            assert x_values[-1] > x_values[0]
    finally:
        window.close()
        app.processEvents()


def test_direct_hardware_start_does_not_enable_simulated_pump_autostart(
    tmp_path: Path, monkeypatch,
) -> None:
    from eor_control.application import RunMode

    app = QApplication.instance() or QApplication([])
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3",
        settings=QSettings(str(tmp_path / "display.ini"), QSettings.Format.IniFormat),
    )
    try:
        starts = []
        runtime_starts = []
        monkeypatch.setattr(
            window._devices, "start",
            lambda *, start_simulated_devices: starts.append(start_simulated_devices),
        )
        monkeypatch.setattr(window._devices, "set_measurement_state", lambda _state: None)
        monkeypatch.setattr(
            window, "_start_measurement_runtime", lambda: runtime_starts.append(True),
        )
        # Device calls are spies: no physical driver or output is involved.
        window._run_mode = RunMode.HARDWARE
        window._begin_direct_measurement_after_preflight()
        assert starts == [False]
        assert runtime_starts == [True]
    finally:
        window._run_mode = RunMode.SIMULATION
        window.close()
        app.processEvents()


def test_live_volume_axis_and_time_based_marker_expiry(tmp_path: Path) -> None:
    from dataclasses import replace

    app = QApplication.instance() or QApplication([])
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3",
        settings=QSettings(str(tmp_path / "display.ini"), QSettings.Format.IniFormat),
    )
    try:
        first = cycle(10.0)
        first = replace(first, record=replace(first.record, injected_volume_ml=100.0))
        window._handle_cycle(first)
        window._add_alarm_point(0.0, first, "warning", "test")
        assert window._alarm_points[0]["pos"][0] == 100.0
        for seconds, volume in ((20.0, 100.0), (30.0, 98.0)):
            result = cycle(seconds)
            window._handle_cycle(replace(result, record=replace(
                result.record, injected_volume_ml=volume,
            )))
        assert list(window._jacket_curve.xData) == [100.0, 100.0, 98.0]
        assert list(window._flow_curve.xData) == [100.0, 100.0, 98.0]
        assert window._plot.getAxis("bottom").labelUnits == "mL"
        window._handle_cycle(cycle(700.0))
        assert window._alarm_points == []
        assert list(window._injected_volumes) == [1.0]
        window._reset_measurement_dashboard()
        assert not window._injected_volumes
    finally:
        window.close()
        app.processEvents()


def test_history_uses_recorded_volume_and_matches_events_by_timestamp() -> None:
    from datetime import timedelta

    from eor_control.data_management import MeasurementEvent, MeasurementTable
    from eor_control.storage import CsvMeasurementWriter
    from eor_control.ui import MeasurementHistoryView

    app = QApplication.instance() or QApplication([])
    view = MeasurementHistoryView()
    try:
        header = CsvMeasurementWriter.HEADER
        start = datetime(2026, 9, 16, tzinfo=UTC)
        rows = []
        for seconds, volume in ((0, 0), (10, 7), (20, 7)):
            values = ["1"] * len(header)
            values[header.index("recorded_at_utc")] = (
                start + timedelta(seconds=seconds)
            ).isoformat()
            values[header.index("injection_net_volume_ml")] = str(volume)
            values[header.index("active_stage")] = "Water"
            rows.append(tuple(values))
        view._table = MeasurementTable(header, tuple(rows))
        view._events = (MeasurementEvent(
            "event", (start + timedelta(seconds=15)).isoformat(), 999.0,
            "warning", "warning", "TEST", "test", "Water", "pump",
        ),)
        view._refresh_plot()
        assert list(view._plot.listDataItems()[0].xData) == [0.0, 7.0, 7.0]
        assert view._event_points[0]["pos"][0] == 7.0
        assert view._plot.getAxis("bottom").labelUnits == "mL"
        assert view._stage_plot.getAxis("bottom").labelUnits == "mL"
    finally:
        view.close()
        app.processEvents()


def test_history_phase_gap_keeps_both_volume_axes_continuous() -> None:
    from datetime import timedelta

    import pyqtgraph as pg

    from eor_control.data_management import MeasurementEvent, MeasurementTable
    from eor_control.storage import CsvMeasurementWriter
    from eor_control.ui import MeasurementHistoryView

    app = QApplication.instance() or QApplication([])
    view = MeasurementHistoryView()
    try:
        header = CsvMeasurementWriter.HEADER
        start = datetime(2026, 9, 16, tzinfo=UTC)
        for gap in (0, 3600, 86400):
            rows = []
            for seconds, volume, stage in (
                (0, 0, "Water"), (10, 7, "Water"),
                (20 + gap, 0, "Oil"), (30 + gap, 3, "Oil"),
                (40 + gap, 2, "Oil"),
            ):
                values = ["1"] * len(header)
                values[header.index("recorded_at_utc")] = (
                    start + timedelta(seconds=seconds)
                ).isoformat()
                values[header.index("injection_net_volume_ml")] = str(volume)
                values[header.index("active_stage")] = stage
                rows.append(tuple(values))
            view._table = MeasurementTable(header, tuple(rows))
            view._events = (MeasurementEvent(
                "event", (start + timedelta(seconds=35 + gap)).isoformat(), 999.0,
                "warning", "warning", "TEST", "test", "Oil", "pump",
            ),)
            view._refresh_plot()
            assert list(view._plot.listDataItems()[0].xData) == [0, 7, 7, 10, 9]
            assert view._event_points[0]["pos"][0] == 10
            regions = [
                item for item in view._stage_plot.items()
                if isinstance(item, pg.LinearRegionItem)
            ]
            assert sorted(region.getRegion() for region in regions) == [(0, 7), (7, 10)]
            assert view._stage_plot.getAxis("bottom").labelUnits == "mL"
            assert view._stage_plot.viewRange()[0] == view._plot.viewRange()[0]
            view._stage_filter.addItem("Oil", "Oil")
            view._stage_filter.setCurrentIndex(1)
            assert list(view._plot.listDataItems()[0].xData) == [7, 10, 9]
            assert view._event_points[0]["pos"][0] == 10
            view._stage_filter.setCurrentIndex(0)
            view._stage_filter.removeItem(1)
    finally:
        view.close()
        app.processEvents()


def test_safety_trip_is_not_overwritten_or_delayed() -> None:
    from dataclasses import replace

    from eor_control.ui import RuntimeBridge

    app = QApplication.instance() or QApplication([])
    bridge = RuntimeBridge()
    urgent = []
    bridge.safety_cycle_available.connect(lambda: urgent.append(True))
    result = cycle()
    fault = replace(result, record=replace(result.record, safety_reasons=("test trip",)))
    bridge.publish_cycle(result)
    bridge.publish_cycle(fault)
    bridge.publish_cycle(result)
    assert urgent == [True]
    assert bridge.take_latest_cycle() is fault
    app.processEvents()


def test_nas_count_does_not_read_rows(tmp_path: Path, monkeypatch) -> None:
    from eor_control.data_management import NasSyncQueue

    queue = NasSyncQueue(tmp_path / "queue.sqlite3")
    try:
        queue.enqueue(tmp_path / "a.csv", Path("a.csv"))
        queue.enqueue(tmp_path / "a.csv", Path("a.csv"))
        queries = []
        queue._connection.set_trace_callback(queries.append)
        assert queue.pending_count == 1
        assert queries == []
        queue.complete("a.csv", 1)
        assert queue.pending_count == 1
        queue.complete("a.csv", 2)
        assert queue.pending_count == 0
    finally:
        queue.close()


def test_live_cycles_do_not_load_history_or_redraw_unchanged_markers(
    tmp_path: Path, monkeypatch,
) -> None:
    from dataclasses import replace

    import eor_control.ui as ui

    app = QApplication.instance() or QApplication([])
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3",
        settings=QSettings(str(tmp_path / "display.ini"), QSettings.Format.IniFormat),
    )
    try:
        reads = []
        monkeypatch.setattr(ui, "read_measurement_tables", lambda *args: reads.append(args))
        window._handle_cycle(cycle())
        calls = []
        monkeypatch.setattr(window._alarm_scatter, "setData", lambda *args: calls.append(args))
        window._handle_cycle(cycle(2.0))
        assert calls == []
        assert reads == []
        history_updates = []
        monkeypatch.setattr(
            window._history_view, "add_event", lambda event: history_updates.append(event),
        )
        result = cycle(3.0)
        warning = replace(result.record.snapshot, quality=DataQuality.OUT_OF_RANGE)
        window._handle_cycle(replace(result, record=replace(result.record, snapshot=warning)))
        assert history_updates == []
        assert reads == []
    finally:
        window.close()
        app.processEvents()


def test_live_update_does_not_reapply_unchanged_status_styles(tmp_path: Path, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    window = build_simulated_dashboard(
        tmp_path / "raw.csv", tmp_path / "projects.sqlite3",
        settings=QSettings(str(tmp_path / "display.ini"), QSettings.Format.IniFormat),
    )
    try:
        window._handle_cycle(cycle())
        calls = []
        for label in (
            window._pid_state_label, window._pressure_margin_label,
            window._recording_status_label, *window._connection_labels.values(),
        ):
            original = label.setStyleSheet

            def record_style(style, original=original):
                calls.append(style)
                original(style)

            monkeypatch.setattr(label, "setStyleSheet", record_style)
        window._handle_cycle(cycle(2.0))
        assert calls == []
        window._set_pressure_margin_display(-1.0)
        assert calls  # A genuine status change must still update its warning color.
    finally:
        window.close()
        app.processEvents()
