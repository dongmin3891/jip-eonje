"""Summarize V8 sampling profiles without confusing sample counts with CPU milliseconds."""
import argparse
import json
from collections import Counter
from pathlib import Path


def summarize_profile(profile):
    nodes = {node["id"]: node for node in profile["nodes"]}
    parent = {child: node["id"] for node in nodes.values() for child in node.get("children", [])}
    samples = profile.get("samples", [])
    if not samples:
        raise ValueError("CPU profile contains no samples")
    self_counts = Counter(samples)
    inclusive = Counter()
    for node_id, count in self_counts.items():
        seen = set()
        while node_id in nodes and node_id not in seen:
            inclusive[node_id] += count
            seen.add(node_id)
            node_id = parent.get(node_id)
    excluded = {"(idle)", "(program)", "(root)"}
    # These are V8 sampling observations, not direct CPU time; throttling can affect samples.
    non_idle = sum(count for node_id, count in self_counts.items()
                   if nodes[node_id]["callFrame"]["functionName"] not in excluded)
    def rows(counts):
        result = []
        for node_id, count in counts.most_common():
            frame = nodes[node_id]["callFrame"]
            if frame["functionName"] in excluded:
                continue
            result.append({"function": frame["functionName"] or "(anonymous)",
                           "url": frame.get("url", ""),
                           "line": frame["lineNumber"] + 1 if frame.get("lineNumber", -1) >= 0 else None,
                           "column": frame["columnNumber"] + 1 if frame.get("columnNumber", -1) >= 0 else None,
                           "samples": count,
                           "percent_non_idle_samples": round(count * 100 / non_idle, 2) if non_idle else None})
            if len(result) == 25:
                break
        return result
    return {"total_samples": len(samples), "non_idle_samples": non_idle,
            "idle_samples": sum(count for node_id, count in self_counts.items()
                                if nodes[node_id]["callFrame"]["functionName"] == "(idle)"),
            "sample_window_ms": (profile["endTime"] - profile["startTime"]) / 1000,
            "top_self": rows(self_counts), "top_inclusive": rows(inclusive)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    summary = summarize_profile(json.loads(args.profile.read_text()))
    args.output.write_text(json.dumps(summary, indent=2) + "\n")
    print("SOURCE_CPU_PROFILE " + json.dumps(summary), flush=True)
