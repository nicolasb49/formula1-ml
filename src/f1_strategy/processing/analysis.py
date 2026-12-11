"""Descriptive race analysis, including information known only after the race."""

import numpy as np
import pandas as pd

from .outcomes import descriptive_laps
from .race_data import EVENT, circuit_layout, qualifying_best

SLICKS = ["SOFT", "MEDIUM", "HARD"]


def _performance(data, out):
    r = data.results.merge(data.calendar[EVENT + ["regulation", "circuit_id"]], on=EVENT)
    r["grid_gain"] = (r.grid - r.position).where(r.grid.gt(0))
    r["finish_fraction"] = (r.position - 1) / (r.groupby(EVENT).driver_id.transform("size") - 1)
    r["win"] = r.position.eq(1)
    for identity, file in (("driver_id", "drivers.csv"), ("team_id", "teams.csv")):
        summary = r.groupby(["season", "regulation", identity]).agg(
            entries=("driver_id", "size"), wins=("win", "sum"), points=("points", "sum"),
            mean_finish_fraction=("finish_fraction", "mean"), mean_grid_gain=("grid_gain", "mean"),
            grid_comparisons=("grid_gain", "count"),
        ).reset_index()
        summary.sort_values(["season", "mean_finish_fraction"]).to_csv(out / file, index=False)
    q = data.qualifying.merge(data.calendar[EVENT + ["regulation", "circuit_id"]], on=EVENT)
    q["best_s"] = qualifying_best(q)
    q = q[q.best_s.gt(0)].copy()
    q["quali_gap_pct"] = 100 * (q.best_s / q.groupby(EVENT).best_s.transform("min") - 1)
    q.groupby(["season", "regulation", "driver_id", "team_id"]).quali_gap_pct.agg(
        ["count", "median"]
    ).to_csv(out / "qualifying_pace.csv")
    tracks = q.groupby(["season", "round", "regulation", "circuit_id"]).best_s.agg(
        entries_with_time="size", fastest_quali_s="min",
    ).reset_index()
    tracks["circuit_layout"] = [circuit_layout(circuit, year) for circuit, year in zip(tracks.circuit_id, tracks.season)]
    tracks.to_csv(out / "circuit_qualifying.csv", index=False)
    return tracks


def _track_sectors(laps, event):
    sectors = [f"duration_sector_{i}" for i in range(1, 4)]
    if not set(sectors) <= set(laps):
        return None
    samples = laps.loc[laps.clean_candidate, sectors].dropna()
    samples = samples[samples.gt(0).all(axis=1)]
    if samples.empty:
        return None
    share = samples.div(samples.sum(axis=1), axis=0).median()
    return dict(season=event.season, round=event.round, circuit_id=event.circuit_id,
                samples=len(samples), **{f"sector_{i}_share": share[column] for i, column in enumerate(sectors, 1)})


def run_eda(data, out):
    from .features import crossing_gap, event_history, race_features

    tracks = _performance(data, out)
    samples, moves, pits, slopes, sectors, coverage = [], [], [], [], [], []
    for _, event, drivers, teams, circuits in event_history(data):
        race = data.race(event.season, event.round)
        if race.laps.empty:
            continue
        laps = descriptive_laps(race)
        x = race_features(race, event, drivers, teams, circuits, tyre_state=None)
        laps[["track_temperature", "rainfall"]] = x[["track_temperature", "rainfall"]]
        laps["crossing_gap_s"] = crossing_gap(laps, delay=pd.Timedelta(0))
        laps["regulation"] = event.regulation
        laps["circuit_id"] = event.circuit_id
        valid = laps.loc[laps.clean_candidate].copy()
        valid["pace_delta_s"] = valid.lap_duration - valid.groupby("driver_id").lap_duration.transform("median")
        samples.append(valid[EVENT + ["regulation", "circuit_id", "track_temperature", "rainfall",
                                       "crossing_gap_s", "compound", "tyre_age", "pace_delta_s"]])
        coverage.append(dict(season=event.season, round=event.round, source=race.source,
                             laps=len(laps), timed=laps.lap_duration.count(), clean_candidates=len(valid),
                             with_compound=laps.compound.count(), with_track_temperature=laps.track_temperature.count()))
        for (driver, stint), subset in valid.dropna(subset=["stint_number", "tyre_age"]).groupby(
            ["driver_id", "stint_number"]
        ):
            if len(subset) >= 5 and subset.tyre_age.nunique() >= 5:
                slope = np.polyfit(subset.tyre_age.astype(float), subset.lap_duration, 1)[0]
                slopes.append(dict(season=event.season, round=event.round, driver_id=driver,
                                   stint=stint, compound=subset.compound.iloc[0], laps=len(subset),
                                   age_slope_s_per_lap=slope))
        if "position" in laps:
            previous = laps.groupby("driver_id").position.shift()
            adjacent = laps.groupby("driver_id").lap_number.diff().eq(1)
            moves.extend((previous - laps.position).loc[adjacent].dropna().map(
                lambda gain: dict(season=event.season, round=event.round, position_gain=gain)
            ))
        stops = race.pits()
        if not stops.empty:
            stops = stops[stops.lane_s.gt(0)].assign(season=event.season, round=event.round,
                                                       circuit_id=event.circuit_id)
            # Pit loss proxy against a local non-pit baseline, calculated only for EDA.
            driver = "driver_number" if "driver_number" in stops else "driver_id"
            indexed = laps.set_index([driver, "lap_number"])
            for index, stop in stops.iterrows():
                if stop[driver] not in indexed.index.get_level_values(0):
                    continue
                own = indexed.loc[stop[driver]]
                lap = stop.lap_number
                pair = own.lap_duration.reindex([lap, lap + 1])
                baseline = own.loc[own.index.isin(range(lap - 3, lap + 5)) & own.clean_candidate, "lap_duration"]
                if pair.gt(0).all() and len(baseline) >= 3:
                    stops.at[index, "two_lap_excess_s"] = pair.sum() - 2 * baseline.median()
            pits.append(stops)
        if (row := _track_sectors(laps, event)) is not None:
            sectors.append(row)
    if not samples:
        raise ValueError("Keine Rennrunden für EDA vorhanden.")
    pace = pd.concat(samples, ignore_index=True)
    tables = {"lap_coverage": pd.DataFrame(coverage), "sector_profile": pd.DataFrame(sectors),
              "position_changes": pd.DataFrame(moves), "stint_slopes": pd.DataFrame(slopes),
              "pit_measurements": pd.concat(pits, ignore_index=True) if pits else pd.DataFrame()}
    pace["tyre_age_band"] = pd.cut(pd.to_numeric(pace.tyre_age), bins=list(range(0, 71, 5)), right=False)
    tyre = pace[pace.compound.isin(SLICKS)].groupby(
        ["regulation", "compound", "tyre_age_band"], observed=True
    ).pace_delta_s.agg(["size", "median"]).reset_index()
    temperature = pace.assign(temperature_band=pd.cut(pace.track_temperature, [0, 20, 25, 30, 35, 40, 100]))
    weather = temperature.groupby(
        ["season", "round", "temperature_band", "rainfall"], observed=True
    ).pace_delta_s.agg(["size", "median"]).reset_index()
    traffic = pace.assign(gap_band=pd.cut(pace.crossing_gap_s, [0, 1, 2, 5, 10]))
    traffic = traffic.groupby(["season", "round", "gap_band"], observed=True).pace_delta_s.agg(
        ["size", "median"]
    ).reset_index()
    tables.update(tyre_age=tyre, weather_pace=weather, crossing_gap=traffic)
    for name, table in tables.items():
        table.to_csv(out / f"{name}.csv", index=False)
    plot_eda(out, tyre, tables["pit_measurements"])
    plot_circuit_trends(out, tracks)


def plot_eda(out, tyre, pits):
    from matplotlib.figure import Figure

    fig = Figure(figsize=(10.5, 6), layout="constrained")
    ax, pit_ax = fig.subplots(2, 1)
    regimes = tyre.regulation.unique()
    for (era, compound), group in tyre[tyre["size"].ge(20)].groupby(["regulation", "compound"]):
        ax.plot(group.tyre_age_band.map(lambda x: x.mid).astype(float), group["median"],
                marker="o", markersize=3, label=f"{era} · {compound}")
    ax.axhline(0, color="0.5", linewidth=1)
    ax.set(title="Rundenzeit nach Reifenalter", xlabel="Reifenalter in Runden (5er-Gruppen)",
           ylabel="Abweichung vom Fahrer-Median [s]")
    if len(regimes) and ax.lines[:-1]:
        ax.legend(ncol=3, fontsize=8)
    if not pits.empty:
        summary = pits.groupby(["season", "round"]).lane_s.agg(["median", "size"]).reset_index()
        pit_ax.bar(range(len(summary)), summary["median"], color="#326e86")
        pit_ax.set_xticks(range(len(summary)), [f"{y}/{r}" for y, r in zip(summary.season, summary["round"])])
    pit_ax.set(title="Median der gemeldeten Boxengassendauern",
               xlabel="Saison/Runde", ylabel="Dauer [s]")
    fig.savefig(out / "pace-and-pits.png", dpi=150)


def plot_circuit_trends(out, tracks):
    from matplotlib.figure import Figure

    fig = Figure(figsize=(10.5, 4), layout="constrained")
    ax = fig.subplots()
    # These three circuits have repeated events and detailed sector coverage in the observed dataset.
    for circuit, label, colour in (("albert_park", "Albert Park", "#1f77b4"),
                                   ("bahrain", "Bahrain", "#d66913"),
                                   ("yas_marina", "Yas Marina", "#228439")):
        rows = tracks.loc[tracks.circuit_id.eq(circuit)].sort_values(["season", "round"])
        for i, (_, segment) in enumerate(rows.groupby("circuit_layout", sort=False)):
            ax.plot(segment.season, segment.fastest_quali_s, "o-", color=colour,
                    label=label if i == 0 else None)
    for year in (2022, 2026):
        ax.axvline(year - .5, color="0.5", linestyle="--", linewidth=1)
    ax.set(title="Schnellste verfügbare Qualifying-Zeit pro Veranstaltung",
           xlabel="Saison · gestrichelte Linien markieren neue Reglements", ylabel="Zeit [s]")
    if ax.get_legend_handles_labels()[0]:
        ax.legend()
    fig.savefig(out / "circuit-trends.png", dpi=150)
