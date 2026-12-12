"""Deterministic dry-race strategy simulation from one known driver state."""

import math
from dataclasses import dataclass, replace

from f1_strategy.models.lap_prediction import LapPredictor, RaceState, Scenario, Tyres, snapshot
from f1_strategy.models.tyre_wear import TyreWearPredictor


@dataclass(frozen=True)
class Stop:
    after_lap: int
    tyres: Tyres


@dataclass(frozen=True)
class Strategy:
    name: str
    stops: tuple[Stop, ...] = ()
    starting_tyres: Tyres | None = None


@dataclass(frozen=True)
class Neutralization:
    first_lap: int
    last_lap: int
    phase: str
    pit_loss_factor: float


@dataclass(frozen=True)
class SimulatedLap:
    number: int
    compound: str
    tyre_age: int
    fuel_delta_s: float
    tyre_delta_s: float
    pit_phase: str
    pit_loss_s: float
    track_phase: str
    neutralization_loss_s: float
    lap_time_s: float
    elapsed_s: float


@dataclass(frozen=True)
class StrategyResult:
    name: str
    elapsed_s: float
    pit_loss_s: float
    laps: tuple[SimulatedLap, ...]


def _seconds(prediction):
    point = prediction.expected_seconds
    if point is None or not math.isfinite(point) or point <= 0:
        raise ValueError(f"Rundenzeitmodell liefert keine nutzbare Prognose für {prediction.route}.")
    return point


class RaceSimulator:
    """Freeze model versions, observed pace and dry weather once for all comparisons."""

    def __init__(self, lap_model: LapPredictor, wear_model: TyreWearPredictor, state: RaceState,
                 finish_lap: int, condition: Scenario | None = None,
                 neutralizations: tuple[Neutralization, ...] = ()):
        condition = condition or Scenario()
        frame, route, tyres, track = snapshot(state, condition)
        if route not in {"opening", "ordinary"} or track != "green" or frame.rainfall.iloc[0] != 0:
            raise ValueError("Die Simulation benötigt einen grünen, trockenen Startzustand ohne Boxenphase.")
        if tyres is None:
            raise ValueError("Zum Start muss die aktuelle Reifenmischung samt Alter bekannt sein.")
        if type(finish_lap) is not int or finish_lap < state.lap_number:
            raise ValueError("Die Zielrunde muss mindestens der Startrunde entsprechen.")
        self.first_lap = state.lap_number
        self.finish_lap = finish_lap
        self.initial_tyres = tyres
        self.profile = wear_model.profile_at(state)
        self.curves = {curve.compound: curve for curve in self.profile.curves}
        self.opening_loss = 0.0
        # At a standing start, use the upcoming regular lap as the stationary
        # pace query and isolate the standing-start correction separately.
        reference = replace(state, tyres=None, tyres_available_at=None,
                            lap_number=2 if self.first_lap == 1 else self.first_lap)
        dry = Scenario(weather=condition.weather, track_state="green")
        baseline = lap_model.predict(reference, dry)
        self.lap_model_version = baseline.version
        self.base_pace = _seconds(baseline)
        if self.first_lap == 1:
            opening = lap_model.predict(replace(reference, lap_number=1), dry)
            self.opening_loss = _seconds(opening) - self.base_pace
        self.pit_losses = {}
        for phase in ("pit_in", "pit_out"):
            prediction = lap_model.predict(reference, replace(dry, pit_phase=phase))
            # The model can lack support for a stop. A strategy without stops
            # remains usable, while those needing that phase must abstain.
            self.pit_losses[phase] = None if prediction.expected_seconds is None else max(
                0.0, _seconds(prediction) - self.base_pace
            )
        self.neutralized_laps = {}
        self.neutralization_losses = {}
        for period in neutralizations:
            if (
                period.phase not in {"sc", "vsc"}
                or type(period.first_lap) is not int
                or type(period.last_lap) is not int
                or not math.isfinite(period.pit_loss_factor)
                or not 0 <= period.pit_loss_factor <= 1
                or not self.first_lap <= period.first_lap <= period.last_lap <= self.finish_lap
            ):
                raise ValueError("Ungültige Neutralisierung oder Boxenverlustfaktor.")
            numbers = range(period.first_lap, period.last_lap + 1)
            if self.neutralized_laps.keys() & set(numbers):
                raise ValueError("Neutralisierungszeiträume dürfen sich nicht überschneiden.")
            if period.phase not in self.neutralization_losses:
                neutralized = lap_model.predict(reference, replace(dry, track_state=period.phase))
                self.neutralization_losses[period.phase] = max(0.0, _seconds(neutralized) - self.base_pace)
            self.neutralized_laps.update(dict.fromkeys(numbers, period))
        self.compound_pace = {}
        self.notes = list(baseline.warnings)
        if neutralizations:
            self.notes.append("Neutralisierungen und Boxenverlustfaktoren stammen aus dem vorgegebenen Szenario.")
        if not self.profile.trained_regulation:
            self.notes.append("Reifenverschleißkurven werden auf ein anderes Reglement übertragen.")
        for curve in self.profile.curves:
            fitted = lap_model.predict(reference, replace(dry, tyres=Tyres(curve.compound, int(curve.minimum_age))))
            self.compound_pace[curve.compound] = _seconds(fitted) - self.base_pace
            self.notes.extend(fitted.warnings)
        self.notes = tuple(dict.fromkeys(self.notes))
        self.start_penalty = self._tyre_penalty(tyres)

    def _tyre_penalty(self, tyres):
        if tyres.compound not in self.curves or type(tyres.age_laps) is not int:
            raise ValueError(f"Reifensatz außerhalb des Reifenmodells: {tyres}.")
        curve = self.curves[tyres.compound]
        return self.compound_pace[tyres.compound] + curve.cumulative_penalty(tyres.age_laps) - (
            curve.cumulative_penalty(int(curve.minimum_age))
        )

    def run(self, strategy: Strategy, *, constant_pace: bool = False) -> StrategyResult:
        """At each stop the old set does the in-lap and the new set starts the out-lap."""
        if strategy.starting_tyres is not None and self.first_lap != 1:
            raise ValueError("Ab Rennrunde 2 lässt sich der bereits montierte Satz nur über einen Stopp wechseln.")
        stop_laps = [stop.after_lap for stop in strategy.stops]
        if (
            any(type(n) is not int or not self.first_lap <= n < self.finish_lap for n in stop_laps)
            or stop_laps != sorted(set(stop_laps))
        ):
            raise ValueError("Stoppnummern müssen eindeutig, aufsteigend und vor der Zielrunde liegen.")
        stops = {stop.after_lap: stop.tyres for stop in strategy.stops}
        if stops and any(loss is None for loss in self.pit_losses.values()):
            raise ValueError("Das Rundenzeitmodell hat keine Abdeckung für beide Boxenphasen.")
        tyres = strategy.starting_tyres or self.initial_tyres
        elapsed = pit_total = 0.0
        result = []
        for number in range(self.first_lap, self.finish_lap + 1):
            in_lap = number in stops
            out_lap = number - 1 in stops
            pit_loss = (self.pit_losses["pit_in"] if in_lap else 0.0) + (
                self.pit_losses["pit_out"] if out_lap else 0.0
            )
            period = self.neutralized_laps.get(number)
            neutralization_loss = self.neutralization_losses[period.phase] if period else 0.0
            if period:
                pit_loss *= period.pit_loss_factor
            phases = [phase for phase, active in (("pit_out", out_lap), ("pit_in", in_lap)) if active]
            phase = "+".join(phases) or "none"
            penalty = self._tyre_penalty(tyres)
            tyre = 0.0 if constant_pace else penalty - self.start_penalty
            fuel = 0.0 if constant_pace else (number - self.first_lap) * self.profile.fuel_per_lap_s
            opening = self.opening_loss if number == 1 and not period else 0.0
            seconds = self.base_pace + tyre + fuel + pit_loss + opening + neutralization_loss
            if not math.isfinite(seconds) or seconds <= 0:
                raise ValueError(f"Ungültige modellierte Dauer in Rennrunde {number}.")
            elapsed += seconds
            pit_total += pit_loss
            result.append(SimulatedLap(number, tyres.compound, tyres.age_laps, fuel, tyre, phase, pit_loss,
                                       period.phase if period else "green", neutralization_loss, seconds, elapsed))
            tyres = stops[number] if in_lap else replace(tyres, age_laps=tyres.age_laps + 1)
        return StrategyResult(strategy.name, elapsed, pit_total, tuple(result))


def one_stop_grid(first: int, last: int, compounds: tuple[str, ...]):
    if first < 1 or last < first or not compounds or len(set(compounds)) != len(compounds):
        raise ValueError("Ungültiges Stoppfenster oder Reifenmischungen.")
    return tuple(Strategy(f"L{lap}-{compound}", (Stop(lap, Tyres(compound, 0)),))
                 for lap in range(first, last + 1) for compound in compounds)
