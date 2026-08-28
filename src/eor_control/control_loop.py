from dataclasses import dataclass

from eor_control.calibration import LinearCalibration
from eor_control.control import (
    ControlMode,
    PidDiagnostics,
    PidParameters,
    PressureSource,
    ValveCommand,
    ValveController,
)
from eor_control.devices import ValveActuator
from eor_control.domain import AnalogPressureReading, MeasurementRecord
from eor_control.measurement import MeasurementService
from eor_control.safety import ManualSafetyMonitor, SafetyDecision, SafetyLimits


@dataclass(frozen=True, slots=True)
class ControlCycleResult:
    record: MeasurementRecord
    command: ValveCommand
    valve_voltage: float | None = None
    pid_diagnostics: PidDiagnostics | None = None
    applied_output_percent: float | None = None


class ControlLoop:
    def __init__(
        self,
        *,
        measurement: MeasurementService,
        controller: ValveController,
        actuator: ValveActuator,
        initial_output_percent: float = 0.0,
    ) -> None:
        if not 0.0 <= initial_output_percent <= 100.0:
            raise ValueError("initial valve output must be between 0 and 100 percent")
        self._measurement = measurement
        self._controller = controller
        self._actuator = actuator
        self._last_output_percent = initial_output_percent

    @property
    def last_output_percent(self) -> float:
        return self._last_output_percent

    @property
    def pid_diagnostics(self) -> PidDiagnostics:
        return self._controller.diagnostics

    def execute_once(
        self,
        *,
        active_stage: str,
        mode: ControlMode,
        dt_seconds: float,
        manual_output_percent: float | None = None,
        source: PressureSource | None = None,
        setpoint_bar: float | None = None,
        persist: bool = True,
        control_deadline_missed: bool = False,
    ) -> ControlCycleResult:
        record = self._measurement.sample_once(
            active_stage=active_stage,
            valve_percent=self._last_output_percent,
            persist=persist,
            control_deadline_missed=control_deadline_missed,
            use_line_pressure_for_control=source is PressureSource.LINE_SENSOR,
        )
        safety = SafetyDecision(
            safe=not record.safety_reasons,
            reasons=record.safety_reasons,
            latched=bool(record.safety_reasons),
        )
        command = self._controller.command(
            snapshot=record.snapshot,
            safety=safety,
            mode=mode,
            manual_output_percent=manual_output_percent,
            source=source,
            setpoint_bar=setpoint_bar,
            dt_seconds=dt_seconds,
        )
        if not command.enabled or command.output_percent is None:
            self._actuator.set_safe_state()
            safe_percent = getattr(self._actuator, "safe_output_percent", 0.0)
            self._last_output_percent = float(safe_percent)
            self._controller.enter_safe(self._last_output_percent)
        else:
            self._actuator.write_percent(command.output_percent)
            self._last_output_percent = command.output_percent
        voltage = getattr(self._actuator, "last_voltage", None)
        return ControlCycleResult(
            record=record,
            command=command,
            valve_voltage=float(voltage) if isinstance(voltage, (int, float)) else None,
            pid_diagnostics=self._controller.diagnostics,
            applied_output_percent=self._last_output_percent,
        )

    def configure_pid(self, parameters: PidParameters) -> None:
        self._controller.configure_pid(
            parameters, current_output_percent=self._last_output_percent
        )

    def begin_measurement(self, mode: ControlMode) -> None:
        """Activate the selected valve mode before the first runtime cycle."""
        self._controller.begin_measurement(mode)

    def observe_once(self, *, active_stage: str) -> MeasurementRecord:
        """Acquire a non-persistent, safety-supervised telemetry snapshot."""
        return self._measurement.sample_once(
            active_stage=active_stage,
            valve_percent=self._last_output_percent,
            persist=False,
        )

    def verify_safe_fault_clear(self, *, active_stage: str) -> SafetyDecision:
        """Use fresh telemetry before allowing an operator to close a fault."""

        record = self.observe_once(active_stage=active_stage)
        return self._measurement.reset_safety_latch(record.snapshot)

    def supervise_hold_once(
        self,
        *,
        active_stage: str,
        mode: ControlMode,
        source: PressureSource,
        setpoint_bar: float,
    ) -> ControlCycleResult:
        """Supervise a paused measurement without changing its held output."""
        record = self._measurement.sample_once(
            active_stage=active_stage,
            valve_percent=self._last_output_percent,
            persist=False,
            use_line_pressure_for_control=source is PressureSource.LINE_SENSOR,
        )
        if record.safety_reasons:
            self._actuator.set_safe_state()
            self._last_output_percent = float(
                getattr(self._actuator, "safe_output_percent", 0.0)
            )
            self._controller.enter_safe(self._last_output_percent)
            command = ValveCommand(
                False,
                None,
                mode,
                source,
                "paused measurement safety interlock",
            )
        else:
            command = ValveCommand(
                True,
                self._last_output_percent,
                mode,
                source,
                "measurement paused; physical output held",
            )
        voltage = getattr(self._actuator, "last_voltage", None)
        return ControlCycleResult(
            record=record,
            command=command,
            valve_voltage=float(voltage) if isinstance(voltage, (int, float)) else None,
            pid_diagnostics=self._controller.diagnostics,
            applied_output_percent=self._last_output_percent,
        )

    def observe_pump_startup_once(self, *, active_stage: str) -> MeasurementRecord:
        """Supervise jacket pressure buildup before injection is allowed to run."""
        return self._measurement.sample_once(
            active_stage=active_stage,
            valve_percent=self._last_output_percent,
            persist=False,
            enforce_minimum_margin=False,
        )

    def write_manual_output(self, output_percent: float) -> float:
        """Apply one confirmed manual output without requiring unrelated sensors."""
        decision = ManualSafetyMonitor.evaluate_valve(output_percent)
        if not decision.safe:
            raise PermissionError("manual safety: " + "; ".join(decision.reasons))
        self._actuator.write_percent(output_percent)
        self._last_output_percent = output_percent
        return output_percent

    def read_pressure_inputs_individually(
        self,
    ) -> tuple[dict[str, float], dict[str, str]]:
        """Return partial NI telemetry without weakening the safety decision path."""

        return self._measurement.read_pressure_inputs_individually()

    def latest_pressure_readings(self) -> dict[str, AnalogPressureReading]:
        return self._measurement.latest_pressure_readings()

    def configure_measurement(
        self,
        *,
        line_calibration: LinearCalibration,
        differential_calibration: LinearCalibration,
        safety_limits: SafetyLimits,
    ) -> None:
        self._measurement.configure_measurement(
            line_calibration=line_calibration,
            differential_calibration=differential_calibration,
            safety_limits=safety_limits,
        )

    def close(self) -> None:
        self._actuator.set_safe_state()
        self._measurement.close()

    def reset_injected_volume_tracking(self) -> None:
        self._measurement.reset_injected_volume_tracking()

    def start_or_resume_volume_tracking(self, context: tuple[int, int]) -> bool:
        return self._measurement.start_or_resume_volume_tracking(context)

    def suspend_volume_tracking(self) -> None:
        self._measurement.suspend_volume_tracking()

    def can_resume_volume_tracking(self, context: tuple[int, int]) -> bool:
        return self._measurement.can_resume_volume_tracking(context)

    def request_safe_state(self) -> None:
        self._actuator.set_safe_state()
        self._last_output_percent = float(
            getattr(self._actuator, "safe_output_percent", 0.0)
        )
        self._controller.enter_safe(self._last_output_percent)
        self._measurement.request_safe_state()

    def request_fault_state(self) -> None:
        self._actuator.set_safe_state()
        self._last_output_percent = float(
            getattr(self._actuator, "safe_output_percent", 0.0)
        )
        self._controller.enter_safe(self._last_output_percent)
        self._measurement.request_fault_state()
