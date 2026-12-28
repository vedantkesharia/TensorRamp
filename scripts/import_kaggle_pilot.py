"""Import a fully chain-validated Kaggle pilot into the existing local development job registry."""
import argparse
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from tensorramp.app import create_app
from tensorramp.config import Settings
from tensorramp.result_import import import_result
from tensorramp_ml.kaggle_pilot import STAGES, validate_chain


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    manifest, results = validate_chain(args.directory)
    url = Settings.from_env().database_url
    parsed = make_url(url)
    if (parsed.database != "tensorramp_dev" or parsed.host not in ("127.0.0.1", "localhost", "::1")
            or parsed.query or parsed.drivername != "postgresql+psycopg"):
        raise ValueError("Use dedicated local TensorRamp development database")
    with TestClient(create_app(url, trusted=True)) as client:
        response = client.post("/jobs", json=manifest.model_dump(mode="json"),
                               headers={"Idempotency-Key": f"kaggle-phase3-{results[-1].experiment_id}"})
        response.raise_for_status()
        job_id = response.json()["id"]
        with Session(client.app.state.engine) as session, session.begin():
            result_ids = [import_result(session, job_id, args.directory/stage) for stage in STAGES]
    print(f"Validated Kaggle job {job_id}; imported results: {', '.join(result_ids)}")


if __name__ == "__main__":
    main()
