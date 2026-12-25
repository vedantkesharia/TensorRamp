"""Import one already executed and validated manual CUDA comparison."""
import argparse
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from .comparison_import import import_cuda_comparison
from .config import Settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("validated_directory", type=Path)
    parser.add_argument("comparison_archive", type=Path)
    args = parser.parse_args()
    engine = create_engine(
        Settings.from_env().database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3},
    )
    try:
        with Session(engine) as session, session.begin():
            imported = import_cuda_comparison(
                session, args.validated_directory, args.comparison_archive
            )
        print(imported)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
