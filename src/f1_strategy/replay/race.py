"""Replay display data and an isolated chronological adapter for models."""

from functools import lru_cache

import pandas as pd

from f1_strategy.models.lap_data import track_transitions
from f1_strategy.processing.features import LAG
from .timeline import MS, Timeline, location, millis, track_from_lap, utc_from_ms, value_or_none

CHUNK_MS = 12 * MS
DELAY_MS = int(LAG.total_seconds() * MS)
WEATHER_FIELDS = ("air_temperature", "track_temperature", "humidity", "rainfall", "wind_speed")
CAR_FIELDS = ("speed", "rpm", "n_gear", "throttle", "brake", "drs")


def fields(result, names):
    if result is None:
        return None
    _, row = result
    return {name: value_or_none(row.get(name)) for name in names}


class ReplayRace:
    def __init__(self, data, season, round_number):
        calendar = data.calendar.query("season == @season and round == @round_number")
        if len(calendar) != 1:
            raise ValueError("Rennen fehlt im Kalender.")
        self.event = calendar.iloc[0]
        self.race = race = data.race(season, round_number)
        if race.laps.empty or race.source != "openf1":
            raise ValueError("Replay benötigt OpenF1-Runden. Zuerst fetch-replay ausführen.")
        race_laps = race.laps.dropna(subset=["driver_number"])
        if race_laps.date_start.dropna().empty:
            raise ValueError("Keine Zeitstempel zur Wiedergabe vorhanden.")
        self.weather = Timeline(race.read("weather"))
        messages = race.read("race_control")
        self.events = Timeline(messages)
        transition = track_transitions(messages)
        self.control = Timeline(transition.rename("status").rename_axis("date").reset_index())
        self.first_ms = millis(race_laps.date_start.min())
        lap_end = race_laps.date_start + pd.to_timedelta(race_laps.lap_duration, unit="s")
        self.last_ms = int(max(millis(lap_end.max()), self.first_ms + MS)) if lap_end.notna().any() else (
            millis(race_laps.date_start.max()) + MS
        )
        self.finish_observed_ms = None
        if not messages.empty:
            started = messages.loc[messages.message.eq("SESSION STARTED"), "date"].min()
            finished = messages.loc[messages.message.eq("SESSION FINISHED"), "date"].max()
            if pd.notna(started):
                self.first_ms = millis(started)
            if pd.notna(finished):
                self.finish_observed_ms = millis(finished)
                self.last_ms = max(self.last_ms, self.finish_observed_ms)
        # Keep source-relative lap observations independent from display
        # interpolation and retrospective stint annotations.
        self.drivers = {}
        self.laps = {}
        self.locations = {}
        self.car = {}
        self.stints = {}
        self.completed = {}
        roster = race.read("drivers")
        if not roster.empty:
            roster = roster.set_index("driver_number")
        positions = race.read("position")
        intervals = race.read("intervals")
        stints = race.read("stints")
        pits = race.read("pit")
        self.positions, self.intervals, self.pits = {}, {}, {}
        for number, laps in race_laps.groupby("driver_number", sort=True):
            driver = int(number)
            head = laps.iloc[0]
            info = roster.loc[number] if number in roster.index else {}
            self.drivers[driver] = dict(number=driver, driver_id=head.driver_id,
                                        team_id=value_or_none(head.team_id),
                                        name=value_or_none(info.get("full_name")) or head.driver_id,
                                        code=value_or_none(info.get("name_acronym")) or str(driver),
                                        team=value_or_none(info.get("team_name")),
                                        colour=value_or_none(info.get("team_colour")))
            self.laps[driver] = Timeline(laps, "date_start")
            self.completed[driver] = self._completion(laps)
            self.locations[driver] = location(race.read(f"location/{driver}"))
            self.car[driver] = Timeline(race.read(f"car_data/{driver}"))
            self.positions[driver] = Timeline(self._driver_rows(positions, driver))
            self.intervals[driver] = Timeline(self._driver_rows(intervals, driver))
            self.pits[driver] = Timeline(self._driver_rows(pits, driver))
            self.stints[driver] = self._driver_rows(stints, driver).sort_values("lap_start", kind="stable") if (
                not stints.empty
            ) else stints
        self.track = track_from_lap(race_laps, self.locations)
        self._position_block = lru_cache(maxsize=24)(self._load_position_block)

    @staticmethod
    def _driver_rows(frame, driver):
        return frame[frame.driver_number.eq(driver)] if not frame.empty else frame

    @staticmethod
    def _completion(laps):
        # A lap becomes eligible only once the next actual crossing confirms it
        # and a conservative time-based completion is also in the past.
        valid = laps.loc[laps.lap_duration.gt(0) & laps.date_start.notna()].copy()
        next_crossing = laps.set_index("lap_number").date_start
        valid["crossing"] = (valid.lap_number + 1).map(next_crossing)
        ended = valid.date_start + pd.to_timedelta(valid.lap_duration, unit="s")
        valid["available"] = pd.concat([ended, valid.crossing], axis=1).max(axis=1) + LAG
        confirmed = valid.loc[valid.crossing.notna() & valid.crossing.gt(valid.date_start)]
        return Timeline(confirmed, "available")

    @property
    def duration_ms(self):
        return self.last_ms - self.first_ms

    def metadata(self):
        lap_times = []
        all_laps = self.race.laps.dropna(subset=["date_start"])
        for _, when in all_laps.groupby("lap_number").date_start.min().items():
            lap_times.append(max(0, millis(when) - self.first_ms))
        return dict(name=self.event.race_name, season=int(self.event.season), round=int(self.event["round"]),
                    circuit=self.event.circuit, origin=utc_from_ms(self.first_ms).isoformat(),
                    duration_ms=self.duration_ms, block_ms=CHUNK_MS, lap_markers_ms=sorted(set(lap_times)),
                    drivers=list(self.drivers.values()), track=self.track,
                    coverage=dict(location=sum(bool(len(s.times)) for s in self.locations.values()),
                                  telemetry=sum(bool(len(s.times)) for s in self.car.values()),
                                  classification=sum(bool(len(s.times)) for s in self.positions.values()),
                                  intervals=sum(bool(len(s.times)) for s in self.intervals.values())))

    def validate_time(self, cursor):
        if type(cursor) is not int or not 0 <= cursor <= self.duration_ms:
            raise ValueError("Wiedergabezeit außerhalb des Rennverlaufs.")
        return self.first_ms + cursor

    def positions_at_block(self, block):
        if type(block) is not int or not 0 <= block <= self.duration_ms // CHUNK_MS:
            raise ValueError("Positionsabschnitt außerhalb des Rennverlaufs.")
        return self._position_block(block)

    def _load_position_block(self, block):
        first = self.first_ms + block * CHUNK_MS
        result = {}
        for number, stream in self.locations.items():
            times, rows = stream.range(first, first + CHUNK_MS, bracket=True)
            result[number] = [[int(time - self.first_ms), x, y]
                              for time, (x, y) in zip(times, rows[["x", "y"]].to_numpy().tolist())] if len(times) else []
        return result

    def _display_tyres(self, driver, lap):
        history = self.stints[driver]
        if lap is None or history.empty:
            return None
        active = history.loc[history.lap_start.le(lap) & history.lap_end.ge(lap)]
        if len(active) != 1:
            return None
        row = active.iloc[0]
        age = value_or_none(row.tyre_age_at_start)
        return dict(compound=value_or_none(row.compound), age=None if age is None else int(age + lap - row.lap_start))

    def display_at(self, cursor):
        now = self.validate_time(cursor)
        rows = []
        for driver, info in self.drivers.items():
            lap = fields(self.laps[driver].last(now), ["lap_number"])
            number = lap["lap_number"] if lap else None
            position = fields(self.positions[driver].last(now), ["position"])
            gap = fields(self.intervals[driver].last(now, max_age=25 * MS), ["gap_to_leader", "interval"])
            pit = self.pits[driver].last(now)
            last_pit = fields(pit, ["lap_number", "lane_duration", "pit_duration", "stop_duration"])
            if last_pit:
                last_pit["at_ms"] = pit[0] - self.first_ms
            telemetry = fields(self.car[driver].last(now, max_age=2 * MS), CAR_FIELDS)
            rows.append(dict(driver=driver, code=info["code"], lap=number,
                             position=position["position"] if position else None, gap=gap,
                             tyres=self._display_tyres(driver, number), last_pit=last_pit, telemetry=telemetry))
        rows.sort(key=lambda row: (row["position"] is None, row["position"] or 0, row["driver"]))
        events = []
        stop = int(self.events.times.searchsorted(now, side="right"))
        earliest = int(self.events.times.searchsorted(self.first_ms, side="left"))
        for index in range(stop - 1, max(earliest - 1, stop - 7), -1):
            row = self.events.data.iloc[index]
            events.append(dict(at_ms=int(self.events.times[index] - self.first_ms), message=row.message,
                               category=value_or_none(row.category)))
        return dict(cursor_ms=cursor, drivers=rows, weather=fields(self.weather.last(now, max_age=300 * MS), WEATHER_FIELDS),
                    status=fields(self.control.last(now), ("status",)), events=events)

    def model_state_at(self, cursor, driver):
        """Construct a forecast state for the next full lap from strictly prior measurements."""
        from f1_strategy.models.lap_prediction import CompletedLap, RaceState, Weather

        now = self.validate_time(cursor)
        if driver not in self.drivers:
            raise ValueError("Startnummer fehlt im Rennen.")
        if self.finish_observed_ms is not None and self.finish_observed_ms < now:
            raise ValueError("Die Session ist am gewählten Zeitpunkt bereits beendet.")
        info = self.drivers[driver]
        current = self.laps[driver].last(now, strictly=True)
        if current is None:
            raise ValueError("Für diesen Fahrer ist noch kein Rundenstart verfügbar.")
        target = int(current[1].lap_number) + 1
        available = self.completed[driver]
        count = int(available.times.searchsorted(now, side="left"))
        previous = [
            CompletedLap(int(row.lap_number), float(row.lap_duration), utc_from_ms(int(available.times[i])))
            for i, row in available.data.iloc[max(0, count - 4):count].iterrows()
            if row.lap_number < target
        ] if count else []
        weather = self.weather.last(now - DELAY_MS, max_age=300 * MS - DELAY_MS, strictly=True)
        control = self.control.last(now - DELAY_MS, strictly=True)
        return RaceState(
            int(self.event.season), int(self.event["round"]), self.event.date.date(), self.event.circuit_id,
            info["driver_id"], info["team_id"], target, utc_from_ms(now), tuple(previous[-3:]),
            weather=Weather(**fields(weather, WEATHER_FIELDS)) if weather else None,
            weather_available_at=utc_from_ms(weather[0] + DELAY_MS) if weather else None,
            track_state=control[1].status if control else "unknown",
            track_available_at=utc_from_ms(control[0] + DELAY_MS) if control else None,
        )
