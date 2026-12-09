#!/usr/bin/env python3
"""Run only in the dedicated kind cluster, with synthetic MOLIT XML and no production secrets."""
import calendar
import concurrent.futures
import datetime
import hashlib
import json
import math
import os
from pathlib import Path
from profile_summary import summarize_profile
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

PROFILE = sys.argv[1] if len(sys.argv) == 2 else ""
if PROFILE not in ("normal", "stress", "profile"):
    raise SystemExit("usage: run.py normal|stress|profile")
OUT = Path("stability-results") / PROFILE
OUT.mkdir(parents=True, exist_ok=True)
NS = f"jip-stability-{PROFILE}"
FIXTURE_DELAY_MS = 5 if PROFILE == "stress" else 100
COLD_EXPECTED = {}
REPEAT_EXPECTED = {}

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


def month_range(month_count, end_offset):
    # End at the last completed calendar month in KST.
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date()
    end_index = today.year * 12 + today.month - 2 - end_offset
    start_index = end_index - month_count + 1
    sy, sm = divmod(start_index, 12)
    ey, em = divmod(end_index, 12)
    return (f"{sy:04d}-{sm+1:02d}-01",
            f"{ey:04d}-{em+1:02d}-{calendar.monthrange(ey, em+1)[1]:02d}")


def request(target, year, client, scenario, month_count, end_offset):
    start, end = month_range(month_count, end_offset) if year is None else (f"{year}-01-01", f"{year+2}-12-31")
    query = urllib.parse.urlencode({"complexId": target["id"], "from": start, "to": end})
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
               "complex_id": target["id"], "lawdCd": target["lawdCd"],
               "from": start, "to": end, "requested_months": month_count,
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


def batch(scenario, targets, year=None, ip_prefix="192.0.2.", offset=0, months=36, end_offset=0):
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(targets)) as pool:
        futures = [pool.submit(request, t, year, f"{ip_prefix}{i+1+offset}", scenario,
                               months if isinstance(months, int) else months[i], end_offset)
                   for i, t in enumerate(targets)]
        return [f.result() for f in futures]


def normal_load(targets):
    # All cold batches use nonoverlapping district/month keys within the last 36 complete months.
    for count in (1, 3, 12):
        for index, users in enumerate((1, 5, 10)):
            cohort = targets[:users]
            if count == 1:
                end_offset = index
            elif count == 3:
                end_offset = 3 + index * 3
            elif users == 1:
                cohort = targets[15:16]
                end_offset = 0
            else:
                end_offset = 12 if users == 5 else 24
            name = f"normal-{count}mo-{users}"
            cold_name, repeat_name = f"{name}-cold", f"{name}-repeat"
            COLD_EXPECTED[cold_name] = users * count
            # All normal cohorts fit within the candidate 144-key / 144,000-row cap.
            # The fixture count proves reuse; the gate must not silently accept a miss.
            REPEAT_EXPECTED[repeat_name] = 0
            batch(cold_name, cohort, months=count, end_offset=end_offset)
            batch(repeat_name, cohort, months=count, end_offset=end_offset)
            time.sleep(2)
    # Synthetic mixed journey: 70% one month, 20% three months, 10% twelve months.
    # This is an assumption for testing, not observed user analytics.
    mix = [1, 1, 3, 1, 1, 12, 1, 1, 3, 1]
    for users in (5, 10):
        until = time.monotonic() + 60
        wave = 0
        while time.monotonic() < until:
            periods = [mix[(i + wave * users) % len(mix)] for i in range(users)]
            cohort = [targets[(i // 2 + wave) % 16] for i in range(users)]
            batch(f"normal-mixed-{users}", cohort, ip_prefix="198.51.100.", months=periods)
            wave += 1
            time.sleep(5)


def stress_load(targets):
    COLD_EXPECTED.update({"cold-single": 180, "same-region-4": 36,
                          "distinct-4": 144, "distinct-8": 288})
    REPEAT_EXPECTED["warm-single"] = 0
    for i in range(5):
        batch("cold-single", targets[:1], 1990+i*3, offset=i)
        batch("warm-single", targets[:1], 1990+i*3, offset=i)
    batch("same-region-4", [targets[0]]*4, 2005)
    batch("distinct-4", targets[:4], 2008)
    batch("distinct-8", targets[:8], 2011)
    batch("distinct-16-overload", targets, 2014)
    time.sleep(15)
    until = time.monotonic() + 180
    wave = 0
    while time.monotonic() < until:
        index = (wave % 4)*4
        batch("soak-4", targets[index:index+4], 2020+(wave//4)%2*3,
              ip_prefix="198.51.100.", offset=index)
        wave += 1
        time.sleep(2)


def profile_command(pod, command):
    # Local file protocol in the isolated container. No inspector port or production access.
    args = K + ["-n", NS, "exec", pod, "-c", "web", "--"]
    cmd(args + ["sh", "-c", 'printf "%s" "$1" > /tmp/jip-profile/cmd.tmp && mv /tmp/jip-profile/cmd.tmp /tmp/jip-profile/cmd', "sh", command])
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        r = cmd(args + ["cat", "/tmp/jip-profile/ack"], False, 10)
        if r.returncode == 0 and r.stdout.strip() == command:
            return
        if r.returncode == 0 and r.stdout.startswith("error:"):
            raise RuntimeError(r.stdout)
        time.sleep(.2)
    raise RuntimeError(f"Profiler did not acknowledge {command}")


def profile_phase(pod, label, action):
    profile_command(pod, f"start-{label}")
    try:
        action()
    finally:
        profile_command(pod, f"stop-{label}")
        for ext in ("cpuprofile", "json"):
            name = f"cpu-{label}.{ext}"
            if not capture(name, K + ["-n", NS, "exec", pod, "-c", "web", "--", "cat", f"/tmp/jip-profile/{name}"]):
                raise RuntimeError(f"Failed to collect {name}")
        profile = json.loads((OUT / f"cpu-{label}.cpuprofile").read_text())
        summary = summarize_profile(profile)
        summary["metrics"] = json.loads((OUT / f"cpu-{label}.json").read_text())
        write(f"cpu-{label}-summary.json", summary)
        print("CPU_PROFILE " + label + " " + json.dumps(summary, ensure_ascii=False), flush=True)


def diagnostic_load(targets, pod):
    # Identical 12-month cohort before/after cache warm-up. The warm profile uses
    # five waves for more samples; normalize CPU time by request count.
    COLD_EXPECTED["profile-cold-12mo-5"] = 60
    COLD_EXPECTED["profile-cold-36mo-1"] = 36
    REPEAT_EXPECTED["profile-warm-12mo-5"] = 0
    profile_phase(pod, "cold-12mo-5",
                  lambda: batch("profile-cold-12mo-5", targets[:5], months=12))
    def warm():
        for _ in range(5):
            batch("profile-warm-12mo-5", targets[:5], months=12)
    profile_phase(pod, "warm-12mo-5", warm)
    profile_phase(pod, "cold-36mo-1",
                  lambda: batch("profile-cold-36mo-1", targets[5:6], months=36))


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
                           "valid_200": sum(r["contracts"] == r["requested_months"] * 10 and r["months"] == r["requested_months"] for r in good)}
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
        "profile": PROFILE,
        "fixture": f"Separate fixture Pod, actual HTTP over cluster Service, synthetic XML 1000 rows/month, 10 matches, {FIXTURE_DELAY_MS}ms artificial delay, one page",
        "requests": "no real upstream credentials; localhost port-forward",
        "normal": "1/3/12 complete calendar months, 1/5/10 concurrent requests, cold and immediate repeat; two 60s mixed stages with 5s think time",
        "stress": "36 complete calendar months, 1/4/8/16 concurrent requests; at least 180s repeated load",
        "diagnostic": "CPU sampling enabled only in profile mode; cold 12mo x 5, five warm waves of same cohort, cold 36mo x 1. Profile latency is diagnostic only.",
        "mix_assumption": "70/20/10 percent 1/3/12 month durations, not measured user behavior",
        "latency_assumption": "100ms normal / 5ms stress, not measured external MOLIT latency",
        "cold": "nonoverlapping district/month keys; verify actual fixture request counts",
        "repeat": "immediate repeat; candidate cache holds 144 keys and 144,000 rows; normal 120-key cohort must not refetch",
        "rate_limit": "synthetic client IPs in test address ranges, no operating traffic",
        "percentile": "nearest rank over successful HTTP 200; small samples not SLO evidence",
    })
    capture("versions.txt", K + ["version", "-o", "yaml"])
    cmd(K + ["create", "namespace", NS])
    cmd(K + ["-n", NS, "create", "configmap", "fixture",
             "--from-file=mock.mjs=scripts/stability/mock.mjs",
             "--from-file=server.mjs=scripts/stability/server.mjs",
             "--from-file=fixture-xml.mjs=scripts/stability/fixture-xml.mjs",
             "--from-file=cpu-profile.mjs=scripts/stability/cpu-profile.mjs",
             f"--from-file=targets.json={OUT / 'targets.json'}"])
    labels = {"app": "molit-fixture"}
    fixture = {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": "molit-fixture", "namespace": NS},
        "spec": {"replicas": 1, "selector": {"matchLabels": labels}, "template": {
            "metadata": {"labels": labels}, "spec": {
                "automountServiceAccountToken": False,
                "volumes": [{"name": "fixture", "configMap": {"name": "fixture"}}],
                "containers": [{"name": "fixture", "image": "jip-stability:local",
                                "imagePullPolicy": "Never",
                                "command": ["node", "/fixture/server.mjs"],
                                "env": [{"name": "FIXTURE_DELAY_MS", "value": str(FIXTURE_DELAY_MS)}],
                                "ports": [{"containerPort": 8080}],
                                "readinessProbe": {"httpGet": {"path": "/health", "port": 8080},
                                                   "periodSeconds": 2},
                                "securityContext": {"runAsNonRoot": True, "runAsUser": 1000,
                                                    "allowPrivilegeEscalation": False,
                                                    "capabilities": {"drop": ["ALL"]}},
                                "resources": {"requests": {"cpu": "100m", "memory": "64Mi"},
                                              "limits": {"cpu": "1000m", "memory": "256Mi"}},
                                "volumeMounts": [{"name": "fixture", "mountPath": "/fixture", "readOnly": True}]}]
            }
        }}
    }
    service = {"apiVersion": "v1", "kind": "Service",
               "metadata": {"name": "molit-fixture", "namespace": NS},
               "spec": {"selector": labels, "ports": [{"port": 8080, "targetPort": 8080}]}}
    write("fixture-manifests.json", {"apiVersion": "v1", "kind": "List", "items": [fixture, service]})
    cmd(K + ["apply", "-f", str(OUT / "fixture-manifests.json")])
    cmd(K + ["-n", NS, "rollout", "status", "deployment/molit-fixture", "--timeout=180s"], timeout=200)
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
                        {"name": "NODE_OPTIONS", "value": "--import=/fixture/mock.mjs" +
                         (" --import=/fixture/cpu-profile.mjs" if PROFILE == "profile" else "")},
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
            if PROFILE == "normal":
                normal_load(targets)
            elif PROFILE == "stress":
                stress_load(targets)
            else:
                diagnostic_load(targets, pod)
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
            capture("fixture.log", K + ["-n", NS, "logs", "deployment/molit-fixture", "-c", "fixture"])
            capture("fixture-pods.json", K + ["-n", NS, "get", "pods", "-l", "app=molit-fixture", "-o", "json"])
            summarize()
    failures = [r for r in ROWS if r["curl_exit"] != 0 or
                (r["status"] != 200 and not (r["scenario"] == "distinct-16-overload" and
                 r["status"] == 429 and r["error_code"] == "QUOTA_EXCEEDED")) or
                (r["status"] == 200 and (r["contracts"] != r["requested_months"] * 10 or
                                         r["months"] != r["requested_months"]))]
    final = json.loads((OUT/"pod-after.json").read_text())
    restarts = sum(c.get("restartCount", 0) for c in final["status"].get("containerStatuses", []))
    logs = (OUT/"fixture.log").read_text().splitlines()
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
    fixture_pods = json.loads((OUT/"fixture-pods.json").read_text())["items"]
    fixture_restarts = sum(c.get("restartCount", 0) for p in fixture_pods
                           for c in p["status"].get("containerStatuses", []))
    blocked = sum("blocked-external-fetch" in line for line in (OUT/"app.log").read_text().splitlines())
    count_mismatches = {name: {"expected": expected, "actual": fixture_counts.get(name)}
                        for name, expected in {**COLD_EXPECTED, **REPEAT_EXPECTED}.items()
                        if fixture_counts.get(name) != expected}
    result = {"profile": PROFILE, "request_failures": len(failures), "restarts": restarts,
              "fixture_restarts": fixture_restarts, "fixture_count_mismatches": count_mismatches,
              "ready_after": ready, "fixture_peak": peak,
              "resources": resources,
              "fixture_calls": len(starts), "fixture_calls_during_request_windows": fixture_counts,
              "probe_metric_present": bool(probes), "probe_failures": probe_failures if probes else None,
              "warning_events": len(warnings), "monitor_errors": MONITOR_ERRORS,
              "blocked_external_fetches": blocked}
    write("gate.json", result)
    print(json.dumps(result), flush=True)
    if (failures or restarts or fixture_restarts or not 0 < peak <= 4 or count_mismatches or
        not probes or probe_failures or warnings or MONITOR_ERRORS or not ready or
        not resources["limits_verified"] or resources["samples"] < 2 or resources["oom_kill"] != 0 or
        result["blocked_external_fetches"]):
        raise RuntimeError("Stability gate failed; inspect raw measurements before deployment")


if __name__ == "__main__":
    main()
