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
        assert window._injection_curve.xData[-1] == 400.0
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
