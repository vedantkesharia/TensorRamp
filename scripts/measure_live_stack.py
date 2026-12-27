"""Resource use of the running development monitoring stack, over about a minute plus the history in Prometheus. Read-only.

    .venv/bin/python scripts/measure_live_stack.py [seconds] > result.json
"""
import json
import statistics
import subprocess
import sys
import time
import urllib.parse
import urllib.request

PROJECT, URL = "tensorramp-observability", "http://127.0.0.1:9090"


def inside(service, *command):
    return subprocess.run(["docker", "exec", f"{PROJECT}-{service}-1", *command], check=True, capture_output=True, text=True,
                          timeout=20).stdout


def usage(service):
    cpu = inside(service, "cat", "/sys/fs/cgroup/cpu.stat").split()
    stat = dict(line.split() for line in inside(service, "cat", "/sys/fs/cgroup/memory.stat").splitlines())
    return time.monotonic(), int(cpu[cpu.index("usage_usec") + 1]), int(stat["anon"]), int(inside(service, "cat", "/sys/fs/cgroup/memory.current"))


def query(expression):
    with urllib.request.urlopen(f"{URL}/api/v1/query?" + urllib.parse.urlencode({"query": expression}), timeout=10) as response:
        return json.load(response)["data"]["result"]


def number(expression):
    return float(query(expression)[0]["value"][1])


def spread(selector):
    values = sorted(float(value) * 1000 for _, value in query(f"{selector}[2h]")[0]["values"])
    pick = lambda q: round(values[max(0, -(-int(q * 100) * len(values) // 100) - 1)], 2)
    return {"samples": len(values), "p50_ms": pick(0.5), "p95_ms": pick(0.95), "p99_ms": pick(0.99), "max_ms": round(values[-1], 2)}


def main():
    seconds, services = float(sys.argv[1]) if len(sys.argv) > 1 else 60, ("exporter", "prometheus", "grafana")
    first, disk = {name: usage(name) for name in services}, int(inside("prometheus", "du", "-sk", "/prometheus").split()[0])
    memory = {name: [] for name in services}
    while time.monotonic() < first["exporter"][0] + seconds:
        time.sleep(5)
        for name in services:
            memory[name].append(usage(name)[2:])
    last = {name: usage(name) for name in services}
    page = inside("exporter", "python", "-c", "import urllib.request as u; print(len(u.urlopen('http://127.0.0.1:9464/metrics').read()))")
    print(json.dumps({
        "window_seconds": seconds,
        "services": {name: {"cpu_percent_of_one_core": round((last[name][1] - first[name][1]) / (last[name][0] - first[name][0]) / 1e4, 2),
                            "process_memory_mb_median": round(statistics.median(m[0] for m in memory[name]) / 1e6, 1),
                            "cgroup_memory_mb_max_including_cache": round(max(m[1] for m in memory[name]) / 1e6, 1)} for name in services},
        "scrape": spread('scrape_duration_seconds{job="tensorramp"}'),
        "collection": spread("tensorramp_exporter_collection_duration_seconds"),
        "exporter_series": number('scrape_samples_scraped{job="tensorramp"}'), "payload_bytes": int(page),
        "prometheus_head_series": number("prometheus_tsdb_head_series"),
        "samples_per_second": round(number("rate(prometheus_tsdb_head_samples_appended_total{type=\"float\"}[10m])"), 1),
        "rule_evaluation_seconds_mean": number("sum(rate(prometheus_rule_group_duration_seconds_sum[10m]))/sum(rate(prometheus_rule_group_duration_seconds_count[10m]))"),
        "storage_kib_start": disk, "storage_kib_end": int(inside("prometheus", "du", "-sk", "/prometheus").split()[0]),
        "uptime_seconds": round(number("time() - process_start_time_seconds{job=\"prometheus\"}"))}, indent=1))


if __name__ == "__main__":
    main()
