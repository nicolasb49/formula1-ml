"""Publish reproducible EDA artifacts and separate training features/targets."""

import hashlib
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from filelock import FileLock

from .race_data import KEY, RaceData

VERSION = "1"


def export(root: Path, command: str, tyre_path: Path | None = None):
    with FileLock(root / ".sync.lock", timeout=0):
        data = RaceData(root)
        state = tyre_path.read_bytes() if tyre_path else None
        state_identity = hashlib.sha256(state).hexdigest() if state is not None else None
        modules = [Path(__file__).with_name(name + ".py") for name in
                   ("export", "race_data", "features", "outcomes", "analysis")]
        implementation = hashlib.sha256(b"".join(module.read_bytes() for module in modules)).hexdigest()
        manifest = {"schema_version": VERSION, "implementation_sha256": implementation,
                    "inputs": data.paths, "tyre_state_sha256": state_identity}
        token = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:16]
        base = root / command
        base.mkdir(exist_ok=True)
        published = base / token
        if published.is_dir():
            return published
        with TemporaryDirectory(dir=base) as staging:
            out = Path(staging) / "output"
            out.mkdir()
            if command == "eda":
                from .analysis import run_eda
                run_eda(data, out)
            else:
                manifest.update(write_features(data, out, state))
            (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
            out.rename(published)
        return published


def write_features(data, out, state):
    import pyarrow as pa
    import pyarrow.parquet as pq

    from .features import FEATURES, build_features

    tyre_state = pd.read_parquet(BytesIO(state)) if state is not None else None
    texts = {"circuit_id", "circuit_layout", "regulation", "driver_id", "team_id", "last_control_signal", "compound"}
    counts = {"season", "round", "lap_number", "prior_lap_count", "driver_recent_starts", "team_recent_starts",
              "circuit_prior_visits", "prior_position", "prior_position_gain", "stint_lap"}
    dates = {"date_start": pa.timestamp("us", tz="UTC")}
    total = 0
    partitions = []
    non_null = {"features": {}, "targets": {}}
    for features, labels in build_features(data, tyre_state):
        if features.duplicated(KEY).any() or not features[KEY].equals(labels[KEY]):
            raise ValueError("Feature- und Zielschlüssel müssen eindeutig und identisch sein.")
        for kind, frame in (("features", features), ("targets", labels)):
            for field, count in frame.count().items():
                non_null[kind][field] = non_null[kind].get(field, 0) + int(count)
            schema = pa.schema([
                (field, dates[field] if field in dates else pa.bool_() if field == "pit_on_lap"
                 else pa.string() if field in texts else pa.int64() if field in counts else pa.float64())
                for field in frame
            ])
            season, number = int(frame.season.iloc[0]), int(frame["round"].iloc[0])
            dest = out / kind / str(season)
            dest.mkdir(parents=True, exist_ok=True)
            pq.write_table(pa.Table.from_pandas(frame, schema=schema, preserve_index=False),
                           dest / f"{number}.parquet", compression="zstd")
        partitions.append(dict(season=season, round=number, rows=len(features)))
        total += len(features)
    if not total:
        raise ValueError("Keine Rennrunden für Features vorhanden.")
    return {"rows": total, "partitions": partitions, "key": KEY,
            "metadata_only": ["date_start"], "feature_columns": FEATURES, "non_null": non_null,
            "prediction_time": "start_of_driver_lap"}
