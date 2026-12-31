"""A registered LoRA and QLoRA comparison with its three archives, in the real tables. Small and synthetic, no Kaggle evidence."""
import hashlib
import io
import uuid
import zipfile

from sqlalchemy.orm import Session

from tensorramp.models import ExperimentComparison, ExperimentComparisonPair, ExperimentResult, Job

NAMES = ("lora.zip", "qlora.zip", "paired.zip")


def archive(name):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as bundle:
        bundle.writestr(zipfile.ZipInfo("report.json"), f'{{"of": "{name}"}}')
    return stream.getvalue()


def spoiled(content):
    """Another content of the same size."""
    return content[:40] + bytes([content[40] ^ 1]) + content[41:]


def add_pair(engine, uris):
    """Registers the archives under the addresses `uris`, by name. Their hashes stand only in the two comparison tables."""
    with Session(engine) as session, session.begin():
        ids = {}
        for method in ("lora", "qlora"):
            job, results = str(uuid.uuid4()), [str(uuid.uuid4()) for _ in range(4)]
            session.add(Job(id=job, idempotency_key=f"pair:{job}", request_hash="b" * 64, state="queued", specification={"training_method": method}))
            session.flush()
            session.add_all(ExperimentResult(id=result, job_id=job, result_sha256="c" * 64, result_metadata={"artifacts": []}) for result in results)
            session.flush()
            ids[method] = str(uuid.uuid4())
            session.add(ExperimentComparison(id=ids[method], job_id=job, **dict(zip(("smoke_result_id", "control_result_id", "interrupted_result_id", "resumed_result_id"), results)),
                                             **_archive(uris, method + ".zip")))
        session.flush()
        session.add(ExperimentComparisonPair(id=str(uuid.uuid4()), lora_comparison_id=ids["lora"], qlora_comparison_id=ids["qlora"], **_archive(uris, "paired.zip")))


def _archive(uris, name):
    return {"report_sha256": "d" * 64, "bundle_sha256": hashlib.sha256(archive(name)).hexdigest(), "bundle_uri": uris[name], "comparison_metadata": {"execution_mode": "manual"}}
