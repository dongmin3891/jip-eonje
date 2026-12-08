#!/usr/bin/env python3
"""Run only in the dedicated kind cluster, with synthetic MOLIT XML and no production secrets."""
import concurrent.futures
import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import urllib.parse

OUT = Path("stability-results")
OUT.mkdir(exist_ok=True)
NS = "jip-stability"
K = ["kubectl", "--context=kind-jip-stability"]
BASE = "http://127.0.0.1:14317"
LOCK = threading.Lock()
STOP = threading.Event()
ROWS = []
MONITOR_ERRORS = []


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def cmd(args, check=True, timeout=60):
    result = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"{args[0]} failed ({result.returncode}): {result.stderr[-1500:]}")
    return result.stdout if check else result


def write(name, obj):
    (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def append(name, obj):
    with LOCK:
        with (OUT / name).open("a") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def capture(name, args):
    try:
        r = cmd(args, False, 25)
        (OUT / name).write_text(r.stdout)
        if r.returncode:
            append("collection-errors.jsonl", {"ts": stamp(), "file": name, "stderr": r.stderr})
        return r.returncode == 0
    except Exception as e:
        append("collection-errors.jsonl", {"ts": stamp(), "file": name, "error": str(e)})
        return False


def request(target, year, client, scenario):
    query = urllib.parse.urlencode({"complexId": target["id"], "from": f"{year}-01-01", "to": f"{year+2}-12-31"})
    started = stamp()
    with tempfile.NamedTemporaryFile() as body:
        r = cmd(["curl", "--noproxy", "*", "--http1.1", "--silent", "--show-error",
                 "--connect-timeout", "3", "--max-time", "120",
                 "-H", f"X-Forwarded-For: {client}", "-o", body.name,
                 "-w", "%{http_code} %{time_starttransfer} %{time_total}",
                 f"{BASE}/api/rent?{query}"], False, 125)
        parts = r.stdout.strip().split()
        raw = Path(body.name).read_bytes()
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        row = {"scenario": scenario, "started_at": started, "finished_at": stamp(),
               "complex_id": target["id"], "lawdCd": target["lawdCd"], "year": year,
               "client": client, "curl_exit": r.returncode,
               "status": int(parts[0]) if len(parts) == 3 else 0,
               "ttfb_ms": float(parts[1]) * 1000 if len(parts) == 3 else None,
               "total_ms": float(parts[2]) * 1000 if len(parts) == 3 else None,
               "contracts": len(data["contracts"]) if isinstance(data.get("contracts"), list) else None,
               "months": len(data["months"]) if isinstance(data.get("months"), list) else None,
               "body_sha256": hashlib.sha256(raw).hexdigest(), "body_bytes": len(raw),
               "error_code": data.get("code"), "message": data.get("message"), "stderr": r.stderr}
    append("http.jsonl", row)
    ROWS.append(row)
    return row


def batch(scenario, targets, year, ip_prefix="192.0.2.", offset=0):
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(targets)) as pool:
        futures = [pool.submit(request, t, year, f"{ip_prefix}{i+1+offset}", scenario)
                   for i, t in enumerate(targets)]
        return [f.result() for f in futures]


def monitor(pod, node):
    iteration = 0
    while not STOP.is_set():
        ts = stamp()
        try:
            p = json.loads(cmd(K + ["-n", NS, "get", "pod", pod, "-o", "json"], timeout=10))
            s = json.loads(cmd(K + ["get", "--raw", f"/api/v1/nodes/{node}/proxy/stats/summary"], timeout=10))
            stat = next((x for x in s.get("pods", []) if x["podRef"]["uid"] == p["metadata"]["uid"]), {})
            append("kubelet-stats.jsonl", {"ts": ts, "pod": stat, "status": p["status"]})
            # cgroup v2 raw counters, including throttling and memory limit evidence.
            r = cmd(K + ["-n", NS, "exec", pod, "-c", "web", "--", "sh", "-c",
                         "for f in cpu.max cpu.stat memory.max memory.current memory.peak memory.events; do echo ===$f; cat /sys/fs/cgroup/$f 2>&1; done"], False, 12)
            append("cgroup.jsonl", {"ts": ts, "exit": r.returncode, "stdout": r.stdout, "stderr": r.stderr})
            if iteration % 2 == 0:
                capture(f"probes-{iteration:04d}.prom", K + ["get", "--raw", f"/api/v1/nodes/{node}/proxy/metrics/probes"])
        except Exception as e:
            MONITOR_ERRORS.append(str(e))
            append("collection-errors.jsonl", {"ts": ts, "error": str(e)})
        iteration += 1
        STOP.wait(5)


def percentile(values, p):
    values = sorted(values)
    return values[max(0, math.ceil(len(values)*p)-1)] if values else None


def summarize():
    summaries = {}
    for name in sorted({r["scenario"] for r in ROWS}):
        rows = [r for r in ROWS if r["scenario"] == name]
        good = [r for r in rows if r["status"] == 200 and r["curl_exit"] == 0]
        ttfb = [r["ttfb_ms"] for r in good if r["ttfb_ms"] is not None]
        total = [r["total_ms"] for r in good if r["total_ms"] is not None]
        summaries[name] = {"requests": len(rows), "http_status": {str(k): sum(r["status"] == k for r in rows)
                           for k in sorted({r["status"] for r in rows})},
                           "p50_ttfb_ms": percentile(ttfb, .50), "p95_ttfb_ms": percentile(ttfb, .95),
                           "p99_ttfb_ms": percentile(ttfb, .99),
                           "p50_total_ms": percentile(total, .50), "p95_total_ms": percentile(total, .95),
                           "p99_total_ms": percentile(total, .99),
                           "valid_200": sum(r["contracts"] == 360 and r["months"] == 36 for r in good)}
    write("http-summary.json", summaries)
    print(json.dumps(summaries, ensure_ascii=False), flush=True)
    return summaries


def resource_summary():
    rows = []
    path = OUT / "cgroup.jsonl"
    for line in path.read_text().splitlines() if path.exists() else []:
        raw = json.loads(line)
        parts = {}
        current = None
        for entry in raw["stdout"].splitlines():
            if entry.startswith("==="):
                current = entry[3:]
                parts[current] = []
            elif current:
                parts[current].append(entry)
        try:
            quota, period = map(int, parts["cpu.max"][0].split())
            memory_limit = int(parts["memory.max"][0])
            memory = int(parts["memory.current"][0])
            cpu = {k: int(v) for k, v in (x.split() for x in parts["cpu.stat"])}
            memory_events = {k: int(v) for k, v in (x.split() for x in parts["memory.events"])}
            rows.append({"ts": raw["ts"], "cpu_millicore_limit": quota / period * 1000,
                         "memory_limit_bytes": memory_limit, "memory_current_bytes": memory,
                         "memory_peak_bytes": int(parts["memory.peak"][0]) if parts.get("memory.peak") and
                         parts["memory.peak"][0].isdigit() else None,
                         "cpu": cpu, "memory_events": memory_events})
        except (KeyError, ValueError, IndexError, ZeroDivisionError):
            append("collection-errors.jsonl", {"ts": raw["ts"], "error": "Unable to parse cgroup v2 counters"})
    rates = []
    for first, last in zip(rows, rows[1:]):
        seconds = (datetime.datetime.fromisoformat(last["ts"]) -
                   datetime.datetime.fromisoformat(first["ts"])).total_seconds()
        used = last["cpu"]["usage_usec"] - first["cpu"]["usage_usec"]
        if seconds > 0 and used >= 0:
            rates.append(used / (seconds * 1000))
    peaks = [r["memory_peak_bytes"] for r in rows if r["memory_peak_bytes"] is not None]
    summary = {"samples": len(rows), "limits_verified": bool(rows) and all(
        r["cpu_millicore_limit"] == 500 and r["memory_limit_bytes"] == 512 * 1024 * 1024 for r in rows),
        "peak_sampled_cpu_millicores": max(rates, default=None),
        "peak_sampled_memory_current_mib": max((r["memory_current_bytes"] / 1048576 for r in rows), default=None),
        "cgroup_memory_peak_mib": max(peaks) / 1048576 if peaks else None,
        "cpu_throttled_periods_delta": None, "cpu_throttled_usec_delta": None,
        "cpu_periods_delta": None, "oom_kill": None}
    if len(rows) >= 2:
        for output, counter in (("cpu_throttled_periods_delta", "nr_throttled"),
                                ("cpu_throttled_usec_delta", "throttled_usec"),
                                ("cpu_periods_delta", "nr_periods")):
            summary[output] = rows[-1]["cpu"].get(counter, 0) - rows[0]["cpu"].get(counter, 0)
        summary["oom_kill"] = max(r["memory_events"].get("oom_kill", 0) for r in rows)
    write("resource-summary.json", summary)
    print(json.dumps(summary), flush=True)
    return summary


def main():
    if not os.environ.get("CI") or not os.environ.get("KUBECONFIG"):
        raise RuntimeError("Run only on disposable CI with explicit KUBECONFIG")
    if cmd(["kubectl", "config", "current-context"]).strip() != "kind-jip-stability":
        raise RuntimeError("Refusing any non-test context")
    if cmd(K + ["get", "nodes", "-o", "name"]).strip() != "node/jip-stability-control-plane":
        raise RuntimeError("Refusing any non-test cluster")
    targets = []
    seen = set()
    for c in json.loads(Path("src/data/complexes.json").read_text()):
        if c["lawdCd"] not in seen and c.get("legalDong") and c.get("lotNumber"):
            seen.add(c["lawdCd"])
            targets.append({k: c[k] for k in ("id", "lawdCd", "legalDong", "lotNumber")})
        if len(targets) == 16:
            break
    if len(targets) != 16:
        raise RuntimeError("Need 16 distinct regions with matchable addresses")
    write("targets.json", targets)
    write("conditions.json", {
        "ts": stamp(), "git_commit": cmd(["git", "rev-parse", "HEAD"]).strip(),
        "pr_head": os.getenv("GITHUB_HEAD_REF"), "runner": os.getenv("RUNNER_OS"),
        "node": "kindest/node:v1.34.0", "image": "jip-stability:local",
        "fixture": "1000 synthetic XML rows/month, 10 matches, artificial 5ms delay, one page",
        "requests": "36 complete calendar months; no real upstream credentials; localhost port-forward",
        "cold": "5 distinct 36-month windows, each immediately followed by one warm repeat",
        "soak": "at least 180 seconds, 4 concurrent requests per wave, 2s inter-wave delay",
        "rate_limit": "synthetic client IPs in test address ranges, no operating traffic",
        "percentile": "nearest rank over successful HTTP 200; small samples not SLO evidence",
    })
    capture("versions.txt", K + ["version", "-o", "yaml"])
    cmd(K + ["create", "namespace", NS])
    cmd(K + ["-n", NS, "create", "configmap", "fixture",
             "--from-file=mock.mjs=scripts/stability/mock.mjs", "--from-file=targets.json=stability-results/targets.json"])
    # Copy current deployment settings, remove ALL production refs and override test image.
    manifest = json.loads(cmd(K + ["create", "--dry-run=client", "--validate=false", "-f", "k8s/deployment.yaml", "-o", "json"]))
    manifest["metadata"]["namespace"] = NS
    spec = manifest["spec"]["template"]["spec"]
    spec.pop("imagePullSecrets", None)
    spec["volumes"] = [{"name": "fixture", "configMap": {"name": "fixture"}}]
    container = spec["containers"][0]
    container["image"] = "jip-stability:local"
    container["imagePullPolicy"] = "Never"
    container.pop("envFrom", None)
    container["env"] = [{"name": "DATA_GO_KR_SERVICE_KEY", "value": "isolated-fixture-only"},
                        {"name": "NODE_OPTIONS", "value": "--import=/fixture/mock.mjs"},
                        {"name": "NEXT_TELEMETRY_DISABLED", "value": "1"}]
    container["volumeMounts"] = [{"name": "fixture", "mountPath": "/fixture", "readOnly": True}]
    write("isolated-deployment.json", manifest)
    cmd(K + ["apply", "-f", str(OUT / "isolated-deployment.json")])
    cmd(K + ["-n", NS, "rollout", "status", "deployment/jip-eonje", "--timeout=180s"], timeout=200)
    p = json.loads(cmd(K + ["-n", NS, "get", "pods", "-l", "app=jip-eonje", "-o", "json"]))["items"][0]
    pod, node = p["metadata"]["name"], p["spec"]["nodeName"]
    write("pod-before.json", p)
    capture("probes-before.prom", K + ["get", "--raw", f"/api/v1/nodes/{node}/proxy/metrics/probes"])
    monitor_thread = threading.Thread(target=monitor, args=(pod,node), daemon=True)
    monitor_thread.start()
    with (OUT / "port-forward.log").open("w") as pf:
        forward = subprocess.Popen(K + ["-n", NS, "port-forward", "--address", "127.0.0.1", f"pod/{pod}", "14317:3000"],
                                   stdout=pf, stderr=subprocess.STDOUT)
        try:
            for _ in range(30):
                r = cmd(["curl", "--noproxy", "*", "-fsS", "--max-time", "2", BASE + "/api/health"], False, 3)
                if r.returncode == 0 and json.loads(r.stdout).get("status") == "ok":
                    break
                time.sleep(1)
            else:
                raise RuntimeError("Health endpoint not reachable")
            for i in range(5):
                batch("cold-single", targets[:1], 1990+i*3, offset=i)
                batch("warm-single", targets[:1], 1990+i*3, offset=i)
            batch("same-region-4", [targets[0]]*4, 2005)
            batch("distinct-4", targets[:4], 2008)
            batch("distinct-8", targets[:8], 2011)
            batch("distinct-16-overload", targets, 2014)
            # Allow already queued shared tasks to finish before starting the soak.
            time.sleep(15)
            until = time.monotonic() + 180
            wave = 0
            while time.monotonic() < until:
                index = (wave % 4)*4
                batch("soak-4", targets[index:index+4], 2020+(wave//4)%2*3,
                      ip_prefix="198.51.100.", offset=index)
                wave += 1
                time.sleep(2)
        finally:
            forward.terminate()
            try:
                forward.wait(timeout=10)
            except subprocess.TimeoutExpired:
                forward.kill()
            STOP.set()
            monitor_thread.join(timeout=30)
            capture("pod-after.json", K + ["-n", NS, "get", "pod", pod, "-o", "json"])
            capture("all-pods-after.json", K + ["-n", NS, "get", "pods", "-o", "json"])
            capture("events.json", K + ["-n", NS, "get", "events", "-o", "json"])
            capture("probes-after.prom", K + ["get", "--raw", f"/api/v1/nodes/{node}/proxy/metrics/probes"])
            capture("app.log", K + ["-n", NS, "logs", pod, "-c", "web"])
            summarize()
    failures = [r for r in ROWS if r["curl_exit"] != 0 or
                (r["status"] != 200 and not (r["scenario"] == "distinct-16-overload" and
                 r["status"] == 429 and r["error_code"] == "QUOTA_EXCEEDED")) or
                (r["status"] == 200 and (r["contracts"] != 360 or r["months"] != 36))]
    final = json.loads((OUT/"pod-after.json").read_text())
    restarts = sum(c.get("restartCount", 0) for c in final["status"].get("containerStatuses", []))
    logs = (OUT/"app.log").read_text().splitlines()
    events = []
    for line in logs:
        if not line.startswith("{"):
            continue
        try:
            item = json.loads(line)
            if item.get("fixture"):
                events.append(item)
        except ValueError:
            pass
    starts = [e for e in events if e["event"] == "start"]
    peak = max((e["active"] for e in starts), default=0)
    fixture_counts = {}
    for r in ROWS:
        fixture_counts.setdefault(r["scenario"], 0)
    # Compare timestamps (both converted to timezone-aware datetimes) rather than lexical precision.
    for event in starts:
        t = datetime.datetime.fromisoformat(event["ts"].replace("Z", "+00:00"))
        for scenario in fixture_counts:
            if any(r["scenario"] == scenario and datetime.datetime.fromisoformat(r["started_at"]) <= t <=
                   datetime.datetime.fromisoformat(r["finished_at"]) for r in ROWS):
                fixture_counts[scenario] += 1
    probes = []
    for line in (OUT/"probes-after.prom").read_text().splitlines():
        if line.startswith("prober_probe_total{") and f'pod="{pod}"' in line and f'namespace="{NS}"' in line:
            probes.append(line)
    event_data = json.loads((OUT/"events.json").read_text())
    warnings = [e for e in event_data.get("items", []) if e.get("reason") in ("Unhealthy", "Killing", "OOMKilling")]
    # Only call zero probe failures when the metric is actually present; retain events and raw scrape.
    probe_failures = sum(float(l.rsplit(" ",1)[-1]) for l in probes if 'result="failed"' in l.lower() or 'result="failure"' in l.lower() or 'result="unknown"' in l.lower())
    resources = resource_summary()
    ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in final["status"].get("conditions", []))
    result = {"request_failures": len(failures), "restarts": restarts, "ready_after": ready, "fixture_peak": peak,
              "resources": resources,
              "fixture_calls": len(starts), "fixture_calls_during_request_windows": fixture_counts,
              "probe_metric_present": bool(probes), "probe_failures": probe_failures if probes else None,
              "warning_events": len(warnings), "monitor_errors": MONITOR_ERRORS,
              "blocked_external_fetches": sum(e["event"] == "blocked-external-fetch" for e in events)}
    write("gate.json", result)
    print(json.dumps(result), flush=True)
    if (failures or restarts or peak != 4 or fixture_counts["cold-single"] != 180 or
        fixture_counts["warm-single"] != 0 or fixture_counts["same-region-4"] != 36 or
        not probes or probe_failures or warnings or MONITOR_ERRORS or not ready or
        not resources["limits_verified"] or resources["samples"] < 2 or resources["oom_kill"] != 0 or
        result["blocked_external_fetches"]):
        raise RuntimeError("Stability gate failed; inspect raw measurements before deployment")


if __name__ == "__main__":
    main()
