"""Every alert rule, evaluated by the rule engine of the Prometheus version in use: silent before its time, firing, and silent after.

The series are invented, so this proves the rules, not that a fault produces these metrics. That is what test_observability.py and the
live drill in scripts/alert_drill.py show. The values with source="nvidia-smi" are test input too: no GPU was involved.
"""
import json
import re
import subprocess

import pytest
import yaml

from observability_support import ROOT

RULES = yaml.safe_load((ROOT / "observability/prometheus/rules.yml").read_text())
ALERTS = {rule["alert"]: rule for group in RULES["groups"] for rule in group["rules"] if "alert" in rule}
IMAGE = next(line.split("image:")[1].strip() for line in (ROOT / "compose.observability.yaml").read_text().splitlines() if "image: prom/prometheus" in line)
STEP = 15
E = 'environment="dev"'


def level(series, bad, good, **labels):
    """A value that is wrong from the start and right again later."""
    return {"series": {series: (bad, good)}, "labels": labels}


def rise(series, count, window, **labels):
    """A counter that jumps once. The alert ends when the jump has left its window."""
    return {"jump": {series: count}, "window": window, "labels": labels}


# What must be true, then no longer true, for each alert.
CASES = {
    "TensorRampExporterDown": level(f'up{{job="tensorramp",{E}}}', 0, 1, job="tensorramp"),
    "TensorRampCollectionFailing": level(f"tensorramp_exporter_collection_success{{{E}}}", 0, 1),
    "TensorRampSnapshotStale": {"stale": f"tensorramp_exporter_last_success_timestamp_seconds{{{E}}}", "labels": {}},
    "TensorRampAlertDelivery": rise('prometheus_notifications_errors_total{alertmanager="a"}', 5, 300, alertmanager="a", environment=None),
    "TensorRampLeaseNotRecovered": level(f'tensorramp_running_jobs{{{E},lease="overdue"}}', 1, 0, lease="overdue"),
    "TensorRampExpiredLeaseHoldsReservation": level(f'tensorramp_reservations{{{E},class="physical",occupancy="overdue"}}', 1, 0, **{"class": "physical"}),
    "TensorRampPhysicalCapacityStuck": level(f'tensorramp_reservations{{{E},class="physical",occupancy="quarantined"}}', 1, 0, occupancy="quarantined"),
    "TensorRampHeartbeatMissing": level(f'tensorramp_active_heartbeat_age_seconds{{{E},class="physical"}}', 90, 1, **{"class": "physical"}),
    "TensorRampRepeatedExpiry": rise(f'tensorramp_attempts_finished_total{{{E},outcome="expired"}}', 8, 1800),
    "TensorRampCheckpointOld": level(f'tensorramp_active_checkpoint_age_seconds{{{E},class="physical"}}', 1000, 3, **{"class": "physical"}),
    "TensorRampPreemptionOverdue": level(f"tensorramp_preemptions_overdue{{{E}}}", 1, 0),
    "TensorRampJobsFailed": rise(f'tensorramp_attempts_finished_total{{{E},outcome="failed"}}', 1, 900),
    "TensorRampJobWaitingLong": level(f"tensorramp_queue_oldest_ready_seconds{{{E}}}", 2000, 5),
    "TensorRampNoScheduler": level(f"tensorramp_scheduler_polling_groups{{{E}}}", 0, 1) | {"beside": {f'tensorramp_queue_jobs{{{E},status="ready"}}': 2}},
    "TensorRampQuotaBlocksJobs": level(f'tensorramp_queue_blocked_jobs{{{E},reason="quota_gpus"}}', 1, 0, reason="quota_gpus"),
    "TensorRampConsoleDown": level(f'up{{job="console",{E}}}', 0, 1, job="console"),
    "TensorRampConsoleDatabase": level(f'tensorramp_console_database_up{{{E},connection="auth"}}', 0, 1, connection="auth"),
    "TensorRampLoginFailures": rise(f'tensorramp_console_refusals_total{{{E},kind="authentication"}}', 30, 600),
    "TensorRampAccessRefused": rise(f'tensorramp_console_refusals_total{{{E},kind="authorization"}}', 30, 600),
    "TensorRampOutboxGrowing": {"grow": f'tensorramp_outbox_events{{{E},kind="manual",state="pending"}}', "labels": {}},
    "TensorRampOutboxOld": level(f'tensorramp_outbox_oldest_undelivered_seconds{{{E},kind="manual"}}', 4000, 2, kind="manual"),
    "TensorRampOutboxDead": level(f'tensorramp_outbox_events{{{E},kind="managed",state="dead"}}', 1, 0, kind="managed"),
    "TensorRampBackupFailed": level(f"tensorramp_backup_last_failure_timestamp_seconds{{{E}}}", 900, 100) | {"beside": {f"tensorramp_backup_last_success_timestamp_seconds{{{E}}}": 500, f"tensorramp_backup_scheduled{{{E}}}": 1}},
    "TensorRampBackupStale": level(f"tensorramp_backup_last_success_timestamp_seconds{{{E}}}", -100000, 0) | {"beside": {f"tensorramp_backup_scheduled{{{E}}}": 1}},
    "TensorRampBackupMissing": level(f"tensorramp_backup_scheduled{{{E}}}", 1, 0),
    "TensorRampWorkerServerDown": level(f'up{{job="worker-server",{E}}}', 0, 1, job="worker-server"),
    "TensorRampRemoteAgentSilent": level(f'tensorramp_worker_server_agents{{{E},status="silent"}}', 1, 0, status="silent") | {"beside": {f"tensorramp_worker_server_reservations{{{E}}}": 1}},
    "TensorRampGpuQuarantined": level(f'tensorramp_worker_server_gpu_quarantine_seconds{{{E},device="d",source="nvidia-smi"}}', 9, 0, device="d"),
    "TensorRampGpuUnusable": level(f'tensorramp_worker_server_gpu_status{{{E},device="d",source="nvidia-smi",status="missing"}}', 1, 0, device="d", status="missing"),
}
# The same conditions where the alert must stay silent.
SILENT = {
    "TensorRampBackupStale": {f"tensorramp_backup_last_success_timestamp_seconds{{{E}}}": -100000, f"tensorramp_backup_scheduled{{{E}}}": 0},
    "TensorRampBackupFailed": {f"tensorramp_backup_last_failure_timestamp_seconds{{{E}}}": 500, f"tensorramp_backup_last_success_timestamp_seconds{{{E}}}": 900},
    "TensorRampPhysicalCapacityStuck": {f'tensorramp_reservations{{{E},class="simulated",occupancy="quarantined"}}': 1},
    "TensorRampGpuQuarantined": {f'tensorramp_worker_server_gpu_quarantine_seconds{{{E},device="d",source="simulated"}}': 99},
    "TensorRampGpuUnusable": {f'tensorramp_worker_server_gpu_status{{{E},device="d",source="simulated",status="missing"}}': 1},
    "TensorRampRemoteAgentSilent": {f'tensorramp_worker_server_agents{{{E},status="silent"}}': 1, f"tensorramp_worker_server_reservations{{{E}}}": 0},
    "TensorRampNoScheduler": {f'tensorramp_queue_jobs{{{E},status="unenrolled"}}': 4, f"tensorramp_scheduler_polling_groups{{{E}}}": 0},
    "TensorRampLoginFailures": {f'tensorramp_console_refusals_total{{{E},kind="authentication"}}': 5000},
}


def seconds(value):
    return int(value[:-1]) * {"s": 1, "m": 60}[value[-1]]


def scenario(name):
    case, rule = CASES[name], ALERTS[name]
    wait = seconds(rule.get("for", "0s"))
    inputs, checks = [], []
    labels = {"environment": "dev", **case["labels"], **rule["labels"]}
    expected = [{"exp_labels": {key: value for key, value in labels.items() if value is not None}, "exp_annotations": rule["annotations"]}]
    if "series" in case:
        steps = wait // STEP + 4
        inputs = [{"series": series, "values": f"{bad}x{steps} {good}x40"} for series, (bad, good) in case["series"].items()]
        inputs += [{"series": series, "values": f"{value}x{steps + 40}"} for series, value in case.get("beside", {}).items()]
        checks = [(wait - STEP, [])] * bool(wait) + [(wait + STEP, expected), ((steps + 3) * STEP, [])]
    elif "jump" in case:
        inputs = [{"series": series, "values": f"0x4 {count}x{case['window'] // STEP + 60}"} for series, count in case["jump"].items()]
        checks = [(4 * STEP, []), (6 * STEP + wait, expected), (6 * STEP + wait + case["window"] + STEP, [])]
    elif "stale" in case:  # the last success stays at second 60 until minute 5, then it is current again
        inputs = [{"series": case["stale"], "values": "0 15 30 45 60x17 " + " ".join(str(n * STEP) for n in range(22, 40))}]
        checks = [(150, []), (240, expected), (420, [])]
    else:
        inputs = [{"series": case["grow"], "values": "0+1x140 0x100"}]
        checks = [(600, []), (30 * 60, expected), (52 * 60, [])]
    return {"name": name, "interval": f"{STEP}s", "input_series": inputs, "alert_rule_test": [{"eval_time": f"{at}s", "alertname": name, "exp_alerts": found} for at, found in checks]}


def test_every_alert_has_a_scenario_and_a_source():
    from tensorramp.alert_receiver import SOURCES
    assert set(CASES) == set(ALERTS) and set(SILENT) <= set(ALERTS)
    assert all(rule["labels"]["telemetry"] in SOURCES for rule in ALERTS.values())


def test_prometheus_fires_and_clears_every_alert(tmp_path):
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode:
        pytest.skip("the Prometheus image is not on this machine")
    tests = [scenario(name) for name in CASES]
    tests += [{"name": f"{name} stays silent", "interval": f"{STEP}s", "input_series": [{"series": series, "values": f"{value}x400"} for series, value in inputs.items()],
               "alert_rule_test": [{"eval_time": at, "alertname": name, "exp_alerts": []} for at in ("5m", "95m")]} for name, inputs in SILENT.items()]
    (tmp_path / "tests.yml").write_text(json.dumps({"rule_files": ["rules.yml"], "evaluation_interval": f"{STEP}s", "tests": tests}))
    (tmp_path / "rules.yml").write_text((ROOT / "observability/prometheus/rules.yml").read_text())
    for path in (tmp_path, *tmp_path.iterdir()):
        path.chmod(0o755)
    tool = ["docker", "run", "--rm", "--pull=never", "--network=none", "--entrypoint", "promtool", "-v", f"{tmp_path}:/t:ro", "-v",
            f"{ROOT}/observability/prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro", "-v", f"{ROOT}/observability/prometheus/rules.yml:/etc/prometheus/rules.yml:ro", IMAGE]
    done = subprocess.run([*tool, "test", "rules", "/t/tests.yml"], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and "SUCCESS" in done.stdout + done.stderr, re.sub(r"\n\s*\n", "\n", done.stdout + done.stderr)[:6000]
    checked = subprocess.run([*tool, "check", "config", "/etc/prometheus/prometheus.yml"], capture_output=True, text=True, timeout=60)
    assert checked.returncode == 0, checked.stdout + checked.stderr
