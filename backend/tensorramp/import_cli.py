"""Import validated local experiment metadata into the existing job registry."""
import argparse
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from .config import Settings
from .result_import import import_result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_id")
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    engine = create_engine(Settings.from_env().database_url, connect_args={"connect_timeout": 3})
    try:
        with Session(engine) as session, session.begin():
            result_id = import_result(session, args.job_id, args.bundle)
        print(f"Imported experiment {result_id}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
