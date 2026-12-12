"""CLI adapters for the strategy simulator and historical backtest."""

import json
from dataclasses import asdict

from filelock import FileLock

from f1_strategy.models.lap_prediction import LapPredictor, Scenario, Tyres
from f1_strategy.models.tyre_wear import TyreWearPredictor
from f1_strategy.processing.race_data import RaceData
from .historical import HistoricalRace, validate
from .strategy import Neutralization, RaceSimulator, Stop, Strategy, one_stop_grid


def _plan(value):
    name, separator, stops = value.partition("=")
    if not name or not separator:
        raise ValueError("Strategieformat: NAME=STOPPRUNDE:MISCHUNG[:ALTER],…")
    moves = []
    for stop in stops.split(",") if stops else []:
        fields = stop.split(":")
        if len(fields) not in (2, 3):
            raise ValueError("Stoppformat: RUNDE:MISCHUNG[:ALTER].")
        moves.append(Stop(int(fields[0]), Tyres(fields[1].upper(), int(fields[2]) if len(fields) == 3 else 0)))
    return Strategy(name, tuple(moves))


def _event(value):
    number, separator, finish = value.partition(":")
    if not separator:
        raise ValueError("Rennformat: GRAND-PRIX-RUNDE:GEPLANTE-DISTANZ.")
    return int(number), int(finish)



def _neutralization(value):
    first, last, phase, factor = value.split(":")
    return Neutralization(int(first), int(last), phase.lower(), float(factor))

def run_command(root, args):
    if args.command == "validate-strategies":
        return str(validate(root, args.lap_model, args.tyre_model, args.season,
                            [_event(item) for item in args.event], args.start_lap))
    plans = [_plan(value) for value in args.strategy]
    if args.one_stop:
        first, last, compounds = args.one_stop.split(":", maxsplit=2)
        plans.extend(one_stop_grid(int(first), int(last), tuple(compounds.upper().split(","))))
    if not plans or len({plan.name for plan in plans}) != len(plans):
        raise ValueError("Mindestens eine eindeutig benannte Strategie ist erforderlich.")
    with FileLock(root / ".sync.lock", timeout=0):
        race = HistoricalRace(RaceData(root), args.season, args.race_round)
        state, tyres = race.snapshot(args.driver, args.start_lap)
    neutralizations = tuple(_neutralization(value) for value in args.neutralization)
    simulator = RaceSimulator(LapPredictor(args.lap_model), TyreWearPredictor(args.tyre_model), state,
                              args.finish_lap, Scenario(tyres=tyres, track_state="green"), neutralizations)
    accepted, rejected = [], []
    for plan in plans:
        try:
            result = simulator.run(plan)
        except ValueError as exc:
            rejected.append(dict(name=plan.name, reason=str(exc)))
            continue
        row = dict(name=result.name, elapsed_s=result.elapsed_s, pit_loss_s=result.pit_loss_s)
        if args.include_laps:
            row["laps"] = [asdict(lap) for lap in result.laps]
        accepted.append(row)
    if not accepted:
        raise ValueError(f"Keine gültige Strategie. Ausschlüsse: {rejected}")
    accepted.sort(key=lambda result: result["elapsed_s"])
    for row in accepted:
        row["gap_to_best_s"] = row["elapsed_s"] - accepted[0]["elapsed_s"]
    return json.dumps(dict(season=args.season, round=args.race_round, driver=args.driver, as_of=state.as_of.isoformat(),
                           first_lap=args.start_lap, finish_lap=args.finish_lap, starting_tyres=asdict(tyres),
                           lap_model=simulator.lap_model_version, tyre_model=simulator.profile.version,
                           neutralizations=[asdict(period) for period in neutralizations],
                           notes=simulator.notes, strategies=accepted, rejected=rejected), indent=2,
                      ensure_ascii=False, allow_nan=False)
