"""Immutable registry of manually executed inference benchmarks: import, tracking event and read paths.

PostgreSQL holds summaries and hashes. Raw requests stay in the archive, addressed by path and SHA-256.
"""
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import shutil
import tempfile
from uuid import NAMESPACE_URL, UUID, uuid5
import zipfile
import zlib

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from tensorramp_ml import inference_archive as archive
from tensorramp_ml import inference_matrix as matrix
from tensorramp_ml.inference_analysis import analyse
from tensorramp_ml.llm_spec import QWEN, QWEN_REVISION
from tensorramp_ml.spec import digest

from . import oplog
from .models import Artifact, ExperimentResult, InferenceBenchmark, InferenceBenchmarkCell
from .tracking import enqueue_inference

SCHEMA_VERSION = 1
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
# The reviewed packages that were uploaded for each experiment version.
SOURCE_PACKAGES = {"v1": "3fadb2de297b073355ea47a285360fe1c4ac560057052cefc85f2c9946bc7775",
                   "v2": "2e457c3ec3b2b21e1821b52696bc3266d27c4c02677cdffb461f6475405be8b2"}
ADAPTER_PACKAGE = "2f11d5ce5b7e6ed001a130b210cc354ba7545f3cb8b376313755e7d9fc147584"
# Without these stages, finished and free of problems, no cell can be trusted.
REQUIRED = ("inputs", "hardware", "install", "runtime", "model", "serve-lora", "adapter-check", "pilot", "freeze")
FACTS = ("seconds_to_ready", "engine_init_seconds", "compilation_seconds", "graph_capture_seconds", "graph_capture_gib",
         "model_loading_seconds", "model_loading_gib", "kv_cache_gib", "kv_cache_tokens", "ready_used_mib")


class RejectedEvidence(ValueError):
    """The archive is not registrable. Nothing was written."""


class ConflictingEvidence(ValueError):
    """Different content is already registered under this identity. Nothing was changed."""


@dataclass(frozen=True)
class Evidence:
    benchmark: dict     # columns of inference_benchmarks, without lineage
    cells: list         # columns of inference_benchmark_cells


def _analysis(cells, serving):
    """The validator's own analysis, computed from registry cells."""
    def plain(cell):
        return {key: cell[key] for key in ("workload_id", "concurrency", "offered", "succeeded", "failures", "metrics",
                                           "unavailable")}
    cells = sorted(cells, key=lambda cell: (cell["name"].startswith("base-only"), cell["concurrency"])
                   if cell["server"] == "base" else (False, int(cell["name"][5:])))
    return analyse([(cell["target"], plain(cell)) for cell in cells if cell["server"] == "lora"], matrix.REPEATS, serving,
                   [plain(cell) for cell in cells if cell["server"] == "base"])


def read_evidence(path, *, allow_partial=False):
    """Validate the whole archive and derive its registry rows. Needs no database."""
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_ARCHIVE_BYTES:
            raise ValueError("Expected one regular archive file of at most 256 MiB")
        with tempfile.TemporaryDirectory(prefix="inference-import-") as folder:
            # Work on a private copy, so that what is validated is exactly what is registered.
            copy = Path(folder) / "archive.zip"
            shutil.copyfile(path, copy)
            manifest, evaluation = archive.validate_archive(copy)
            with zipfile.ZipFile(copy) as source:
                return _derive(path, copy, manifest, evaluation, source.read, allow_partial)
    except RejectedEvidence:
        raise
    except (ValueError, KeyError, TypeError, IndexError, OSError, AttributeError, zipfile.BadZipFile,
            zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
        raise RejectedEvidence(f"Archive validation failed: {type(exc).__name__}: {str(exc)[:300]}") from exc


def _derive(path, copy, manifest, evaluation, read, allow_partial):
    def member(name):
        return json.loads(read(name))

    session = member("session.json")
    version = session.get("version", "v1")
    if session["source_package_sha256"] != SOURCE_PACKAGES[version] or session["adapter_package_sha256"] != ADAPTER_PACKAGE:
        raise RejectedEvidence("Evidence does not come from the reviewed source and adapter packages")
    problems = {}
    for problem in evaluation["problems"]:
        name, reason = problem.split(":", 1)
        problems.setdefault(name, []).append(reason)
    if any(reason in ("invalid", "not_after_frozen_plan") or reason.startswith("unreadable_")
           for reasons in problems.values() for reason in reasons):
        raise RejectedEvidence("Archive contains inconsistent evidence")
    if any(name in problems or name in evaluation["missing_stages"] for name in REQUIRED):
        raise RejectedEvidence("Archive lacks the checks that every cell depends on")
    if manifest.status != "complete" and not allow_partial:
        raise RejectedEvidence("Archive is partial; registering it needs an explicit choice")

    plan = matrix.load_plan(read("stages/freeze/plan.json"))
    analysis = evaluation["analysis"]
    measured = {("lora", cell["workload_id"]): cell for cell in (analysis or {}).get("cells", ())}
    measured.update({("base", cell["workload_id"]): cell for cell in (analysis or {}).get("base_only_cells", ())})
    planned = [(name, "lora", cell.target, cell.concurrency, cell.repeat) for name, cell in zip(archive.CELLS, plan.cells)]
    planned += [(name, "base", "base", concurrency, 1) for name, concurrency in zip(archive.BASE_ONLY, matrix.CONCURRENCY)]
    cells = []
    for name, server, target, concurrency, repeat in planned:
        workload = matrix.cell_workload(target, concurrency, repeat, plan.slo, plan.base_model, plan.adapter_name, version)
        found = measured.pop((server, workload.workload_id), None)
        if found is None:
            continue
        report = f"stages/{name}/report.json"
        cells.append({
            "name": name, "server": server, "target": target, "concurrency": concurrency, "repeat": repeat,
            "state": "cut_off" if name in problems else "complete", "problems": sorted(problems.get(name, [])),
            "workload_id": workload.workload_id, "workload_sha256": workload.sha256(),
            "report_path": report, "report_sha256": manifest.files[report].sha256,
            **{key: found[key] for key in ("offered", "succeeded", "failures", "metrics", "unavailable")}})
    if measured or not any(cell["state"] == "complete" for cell in cells):
        raise RejectedEvidence("Archive has no complete cell or an unplanned one")
    serving = analysis["startups"]
    if json.loads(json.dumps(_analysis(cells, serving))) != analysis:
        raise RejectedEvidence("Cell summaries do not reproduce the validated analysis")

    hardware, probe = member("stages/hardware/hardware.json"), member("stages/runtime/probe.json")
    lengths = member("stages/model/model.json")["prompt_tokens"]
    run = digest({"kind": manifest.kind, "session": session, "gpus": [gpu["uuid"] for gpu in hardware["assigned"]]})
    benchmark = {
        "id": str(uuid5(NAMESPACE_URL, f"tensorramp-inference-benchmark:{run}:{manifest.status}")),
        "schema_version": SCHEMA_VERSION, "experiment_version": version,
        "evidence_class": manifest.evidence_class, "completeness": manifest.status,
        "run_sha256": run, "archive_sha256": archive.sha256(copy), "archive_bytes": copy.stat().st_size,
        "archive_name": path.name[:200], "archive_uri": path.resolve().as_uri(),
        "archive_created_at": datetime.fromisoformat(manifest.created_utc),
        "session_started_at": datetime.fromisoformat(session["started_utc"]),
        "source_package_sha256": session["source_package_sha256"],
        "adapter_package_sha256": session["adapter_package_sha256"],
        "plan_sha256": manifest.files["stages/freeze/plan.json"].sha256,
        "adapter_config_sha256": archive.ADAPTER_SHA256["adapter_config.json"],
        "adapter_model_sha256": archive.ADAPTER_SHA256["adapter_model.safetensors"],
        "model_reference": QWEN, "model_revision": QWEN_REVISION, "adapter_name": plan.adapter_name,
        "hardware": hardware,
        "runtime": {"python": probe["python"], "cuda": probe["torch_cuda"], "versions": probe["versions"]},
        "serving": serving,
        "workload": {"frozen_utc": plan.frozen_utc, "order_seed": plan.order_seed, "repeats": matrix.REPEATS,
                     "concurrency": list(matrix.CONCURRENCY), "warmup_requests": matrix.WARMUP,
                     "measured_requests": {str(key): value for key, value in matrix.MEASURED.items()},
                     "prompt_tokens": [min(lengths), max(lengths)], "output_tokens": matrix.MAX_TOKENS,
                     "cell_limit_seconds": matrix.RUN_SECONDS[version], "load": "closed_loop"},
        "slo": plan.slo.model_dump(), "problems": evaluation["problems"], "warnings": evaluation["warnings"],
        "cell_count": len(cells)}
    return seal(benchmark, cells)


def seal(benchmark, cells):
    """Hash everything measured or declared, but not where the file happens to be stored."""
    content = {key: value.isoformat() if isinstance(value, datetime) else value for key, value in benchmark.items()
               if key not in ("archive_uri", "archive_name", "evidence_sha256")}
    return Evidence({**benchmark, "evidence_sha256": digest({"benchmark": content, "cells": cells})}, cells)


def _training_lineage(session, model_sha256):
    """The registered training result that produced exactly these adapter weights; the earliest if several did."""
    rows = session.execute(
        select(Artifact.id, ExperimentResult)
        .join(ExperimentResult, ExperimentResult.job_id == Artifact.job_id)
        .where(Artifact.sha256 == model_sha256)
        .order_by(ExperimentResult.created_at, ExperimentResult.id, Artifact.id))
    for artifact_id, result in rows:
        if any(str(uuid5(UUID(result.id), item["path"])) == artifact_id for item in result.result_metadata.get("artifacts", ())):
            return result.id, artifact_id
    raise RejectedEvidence("The served adapter does not match any registered training result")


def register(session, evidence):
    """Insert the benchmark, its cells and its tracking event. The caller owns the transaction.

    Returns (benchmark ID, created). A concurrent import of the same archive waits here and then finds the first one.
    """
    values = evidence.benchmark
    result_id, artifact_id = _training_lineage(session, values["adapter_model_sha256"])
    created = session.scalar(
        insert(InferenceBenchmark).values(**values, training_result_id=result_id, training_artifact_id=artifact_id)
        .on_conflict_do_nothing().returning(InferenceBenchmark.id))
    if created is None:
        existing = session.execute(
            select(InferenceBenchmark.id, InferenceBenchmark.archive_sha256, InferenceBenchmark.evidence_sha256)
            .where(or_(InferenceBenchmark.id == values["id"],
                       InferenceBenchmark.archive_sha256 == values["archive_sha256"]))).all()
        if [tuple(row) for row in existing] != [(values["id"], values["archive_sha256"], values["evidence_sha256"])]:
            raise ConflictingEvidence("Different evidence of this run is already registered; it is never replaced")
        return values["id"], False
    session.execute(insert(InferenceBenchmarkCell), [{"benchmark_id": created, **cell} for cell in evidence.cells])
    enqueue_inference(session, benchmark_id=created, runs=tracking_runs(
        {**values, "training_result_id": result_id, "training_artifact_id": artifact_id}, evidence.cells))
    oplog.stage(session, "result_registered", result_id=created, result_kind="inference")
    return created, True


# MLflow runs: one parent per benchmark and one child per server, target and concurrency. Repeats are metric steps.

def _text(value):
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def tracking_runs(benchmark, cells):
    """Runs without local paths: the archive is named and hashed, not located."""
    analysis, partial = _analysis(cells, benchmark["serving"]), benchmark["completeness"] == "partial"
    versions, workload = benchmark["runtime"]["versions"], benchmark["workload"]
    selected = benchmark["hardware"]["selected"]
    groups = {}
    for cell in cells:
        groups.setdefault((cell["server"], cell["target"], cell["concurrency"]), []).append(cell)
    usable = {key: sorted(found, key=lambda cell: cell["repeat"]) for key, found in sorted(groups.items())
              if len(found) == (workload["repeats"] if key[0] == "lora" else 1)
              and all(cell["state"] == "complete" for cell in found)}
    incomplete = sorted({f"{target}-c{c}" for target in ("base", "adapter") for c in workload["concurrency"]
                         if ("lora", target, c) not in usable}
                        | {f"base-only-c{c}" for c in workload["concurrency"] if ("base", "base", c) not in usable})
    shared = {
        "model.reference": benchmark["model_reference"], "model.revision": benchmark["model_revision"],
        "runtime.vllm": versions["vllm"], "runtime.torch": versions["torch"], "runtime.cuda": benchmark["runtime"]["cuda"],
        "runtime.python": benchmark["runtime"]["python"], "hardware.gpu": selected["name"],
        "hardware.driver": selected["driver"], "hardware.gpu_count_assigned": len(benchmark["hardware"]["assigned"]),
        "hardware.gpu_count_used": 1, "workload.load": workload["load"],
        "workload.prompt_tokens_min": workload["prompt_tokens"][0], "workload.prompt_tokens_max": workload["prompt_tokens"][1],
        "workload.output_tokens": workload["output_tokens"], "workload.warmup_requests": workload["warmup_requests"],
        "workload.plan_sha256": benchmark["plan_sha256"], **{f"slo.{name}": value for name, value in benchmark["slo"].items()}}
    tags = {
        "tensorramp.workload_type": "inference", "tensorramp.source": "manual inference registry",
        "tensorramp.execution_mode": "manual", "tensorramp.evidence_class": benchmark["evidence_class"],
        "tensorramp.completeness": benchmark["completeness"], "tensorramp.experiment_version": benchmark["experiment_version"],
        "tensorramp.result_id": benchmark["id"], "tensorramp.evidence_sha256": benchmark["evidence_sha256"],
        "tensorramp.archive_sha256": benchmark["archive_sha256"],
        "tensorramp.training_result_id": benchmark["training_result_id"],
        "tensorramp.training_artifact_id": benchmark["training_artifact_id"]}
    times = {"started_at_ms": int(benchmark["session_started_at"].timestamp() * 1000),
             "ended_at_ms": int(benchmark["archive_created_at"].timestamp() * 1000)}
    prefix = "partial." if partial else ""

    def run(key, name, params, metrics, **extra):
        return {"key": key, "run_name": name, **times, "tags": {**tags, **extra},
                "params": {k: _text(v) for k, v in sorted({**shared, **params}.items())},
                "metrics": [{"key": prefix + k, "value": float(v), "step": step} for k, v, step in metrics if v is not None]}

    summary = [(f"server.{server}.{fact}", facts.get(fact), 0)
               for server, facts in sorted(benchmark["serving"].items()) for fact in FACTS]
    if not partial:
        summary += [(f"adapter_over_base.c{level}.{name}", value and value["ratio"], 0)
                    for level, found in analysis["adapter_relative_to_base"].items() for name, value in found.items()]
    runs = [run("parent", f"inference-{benchmark['experiment_version']}-{benchmark['id'][:8]}", {
        "adapter.name": benchmark["adapter_name"], "adapter.model_sha256": benchmark["adapter_model_sha256"],
        "adapter.config_sha256": benchmark["adapter_config_sha256"], "archive.name": benchmark["archive_name"],
        "archive.sha256": benchmark["archive_sha256"], "archive.bytes": benchmark["archive_bytes"],
        "source_package.sha256": benchmark["source_package_sha256"], "workload.repeats": workload["repeats"],
        "workload.order_seed": workload["order_seed"], "workload.concurrency": workload["concurrency"],
    }, summary, **{"tensorramp.run_kind": "benchmark", "tensorramp.incomplete_levels": ",".join(incomplete) or "none"})]
    for (server, target, concurrency), found in usable.items():
        name = f"{target if server == 'lora' else 'base-only'}-c{concurrency}"
        params = {"serving.target": target, "serving.lora_enabled": server == "lora", "serving.concurrency": concurrency,
                  "workload.repeats": len(found), "workload.measured_requests": found[0]["offered"]}
        if target == "adapter":
            params.update({"adapter.name": benchmark["adapter_name"], "adapter.model_sha256": benchmark["adapter_model_sha256"]})
        metrics = []
        for cell in found:
            params[f"repeat.{cell['repeat']}.workload_sha256"] = cell["workload_sha256"]
            params[f"repeat.{cell['repeat']}.report_path"] = cell["report_path"]
            params[f"repeat.{cell['repeat']}.report_sha256"] = cell["report_sha256"]
            metrics += [(key, value, cell["repeat"]) for key, value in cell["metrics"].items()]
        for key in found[0]["metrics"]:
            values = [cell["metrics"][key] for cell in found]
            if len(found) > 1 and None not in values:
                metrics += [(f"{key}.median", sorted(values)[len(values) // 2], 0), (f"{key}.min", min(values), 0),
                            (f"{key}.max", max(values), 0)]
        runs.append(run(name, name, params, metrics, **{"tensorramp.run_kind": "level"}))
    return runs


# Read paths. None returns a local file location.

SUMMARY = ("id", "schema_version", "experiment_version", "evidence_class", "completeness", "model_reference",
           "model_revision", "adapter_name", "archive_sha256", "session_started_at", "cell_count", "created_at")
HIDDEN = ("archive_uri", "serving")


def _public_serving(serving):
    """Startup facts and arguments without the environment or folders of the machine that ran the server."""
    def shorten(argument):
        name, _, value = argument.rpartition("=")
        return f"{name}={Path(value).name}" if name and value.startswith("/") else (
            Path(argument).name if argument.startswith("/") else argument)
    return {server: {**{key: value for key, value in facts.items() if key != "environment"},
                     "arguments": [shorten(argument) for argument in facts["arguments"]]} for server, facts in serving.items()}


def _visible():
    """Benchmarks of the training results that this connection sees. A console account that is not an administrator reads the
    results through the view of its tenants and of shared manual evidence (console_queries.limit_to, migration 0034); all others see every one."""
    return InferenceBenchmark.training_result_id.in_(select(ExperimentResult.id))


def history(session, *, completeness=None, evidence_class=None, limit=100):
    query = select(*(getattr(InferenceBenchmark, name) for name in SUMMARY)).where(_visible())
    if completeness is not None:
        query = query.where(InferenceBenchmark.completeness == completeness)
    if evidence_class is not None:
        query = query.where(InferenceBenchmark.evidence_class == evidence_class)
    query = query.order_by(InferenceBenchmark.created_at.desc(), InferenceBenchmark.id.desc()).limit(limit)
    return [{**row._mapping, "execution": "manual"} for row in session.execute(query)]


def detail(session, benchmark_id):
    row = session.scalar(select(InferenceBenchmark).where(InferenceBenchmark.id == benchmark_id, _visible()))
    return None if row is None else {"execution": "manual", "serving": _public_serving(row.serving), **{
        column.name: getattr(row, column.name) for column in InferenceBenchmark.__table__.columns if column.name not in HIDDEN}}


def cells(session, benchmark_id, *, server=None, target=None, concurrency=None):
    table = InferenceBenchmarkCell
    query = select(table).where(table.benchmark_id == benchmark_id)
    for column, value in ((table.server, server), (table.target, target), (table.concurrency, concurrency)):
        if value is not None:
            query = query.where(column == value)
    order = (table.server.desc(), table.target, table.concurrency, table.repeat)
    return [{column.name: getattr(row, column.name) for column in table.__table__.columns}
            for row in session.scalars(query.order_by(*order))]


def comparison(session, benchmark_id):
    """Recomputed from the stored cells. Only a complete matrix may be compared."""
    row = session.execute(select(InferenceBenchmark.completeness, InferenceBenchmark.serving, InferenceBenchmark.slo)
                          .where(InferenceBenchmark.id == benchmark_id, _visible())).one_or_none()
    if row is None:
        return None
    if row.completeness != "complete":
        raise ValueError("Partial evidence cannot be compared")
    result = _analysis(cells(session, benchmark_id), row.serving)
    return {"benchmark_id": benchmark_id, "completeness": row.completeness, "slo": row.slo,
            **{key: result[key] for key in ("notes", "slo_attainment_threshold", "levels", "targets",
                                            "adapter_relative_to_base", "base_requests_with_lora_enabled_relative_to_without",
                                            "lora_server_minus_base_only_server")}}


def artifact_references(session, benchmark_id):
    row = session.get(InferenceBenchmark, benchmark_id)
    if row is None:
        return None
    return {"archive": {"name": row.archive_name, "sha256": row.archive_sha256, "bytes": row.archive_bytes},
            "reports": [{"cell": cell["name"], "path_in_archive": cell["report_path"], "sha256": cell["report_sha256"]}
                        for cell in cells(session, benchmark_id)],
            "adapter": {"training_result_id": row.training_result_id, "training_artifact_id": row.training_artifact_id,
                        "config_sha256": row.adapter_config_sha256, "model_sha256": row.adapter_model_sha256}}
