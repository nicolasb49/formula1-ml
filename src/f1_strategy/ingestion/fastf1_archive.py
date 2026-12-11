"""Optional authorised archive enrichment for 2018–2022."""

import pandas as pd


class ArchiveSession:
    def __init__(self, year, race_round, kind, cache, telemetry, refresh):
        self.target = (year, race_round, kind)
        self.cache = cache
        self.telemetry = telemetry
        self.refresh = refresh
        self.session = None
        self.failure = None

    def load(self):
        if self.failure:
            raise RuntimeError(self.failure)
        if self.session is None:
            try:
                import fastf1
                self.cache.mkdir(parents=True, exist_ok=True)
                fastf1.Cache.configure(cache_dir=str(self.cache), force_renew=self.refresh)
                session = fastf1.get_session(*self.target, backend="fastf1")
                session.load(laps=True, weather=True, messages=False, telemetry=self.telemetry)
                self.session = session
            except Exception as exc:
                self.failure = str(exc)
                raise
        return self.session

    def data(self, dataset):
        session = self.load()
        if dataset == "car_data":
            frames = []
            for driver, data in session.car_data.items():
                samples = data.loc[data["Source"].eq("car"),
                                   ["Date", "Speed", "RPM", "nGear", "Brake", "Throttle"]].copy()
                samples["driver_number"] = int(driver)
                frames.append(samples)
            if not frames:
                raise ValueError("Keine archivierte Fahrzeugtelemetrie zugänglich")
            return pd.concat(frames, ignore_index=True)
        if dataset == "lap_detail":
            laps = session.laps.loc[session.laps.FastF1Generated.eq(False)].copy()
            laps["Compound"] = laps.Compound.replace({"": None, "UNKNOWN": None})
            laps.loc[laps.Compound.isna(), ["Stint", "TyreLife"]] = None
            cols = ["DriverNumber", "LapNumber", "Sector1Time", "Sector2Time", "Sector3Time",
                    "Compound", "Stint", "TyreLife", "IsAccurate"]
            if self.target[2] == "Q":
                cols.append("LapTime")
            return laps[cols]
        return getattr(session, dataset).copy()
