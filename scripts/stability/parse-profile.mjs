// Source-level CPU attribution for the unchanged parse.ts under a separate 500m/512MiB Docker limit.
import { Session } from "node:inspector";
import { writeFileSync, readFileSync } from "node:fs";
import { performance } from "node:perf_hooks";
import { parseMolitXml } from "../../src/lib/rent/parse.ts";
import { fixtureXml } from "./fixture-xml.mjs";

const post = (session, method, params = {}) => new Promise((resolve, reject) => {
  session.post(method, params, (err, result) => err ? reject(err) : resolve(result));
});
const target = { legalDong: "역삼동", lotNumber: "902" };
const district = "11680";
// Generate XML before starting the timed / profiled region.
const xml = Array.from({ length: 36 }, (_, i) => {
  const month = String(2023 + Math.floor(i / 12)) + String(i % 12 + 1).padStart(2, "0");
  return fixtureXml(target, district, month).toString("utf8");
});
for (let i = 0; i < 3; i += 1) parseMolitXml(xml[i]);
const session = new Session();
session.connect();
const runs = [];
let result;
try {
  await post(session, "Profiler.enable");
  await post(session, "Profiler.setSamplingInterval", { interval: 1000 });
  await post(session, "Profiler.start");
  for (let pass = 0; pass < 3; pass += 1) {
    const start = performance.now();
    const before = process.cpuUsage();
    let rows = 0;
    for (const text of xml) {
      const page = parseMolitXml(text);
      if (page.items.length !== 1000 || page.totalCount !== 1000) throw new Error("Fixture parse mismatch");
      rows += page.items.length;
    }
    const cpu = process.cpuUsage(before);
    runs.push({ pass: pass + 1, pages: xml.length, rows, elapsed_ms: performance.now() - start,
      cpu_user_ms: cpu.user / 1000, cpu_system_ms: cpu.system / 1000 });
  }
  result = await post(session, "Profiler.stop");
} finally {
  session.disconnect();
}
writeFileSync("/out/source.cpuprofile", JSON.stringify(result.profile));
const metrics = { node: process.version, environment: "isolated source-only Docker process, no HTTP or Next.js routing",
  cpu_max: readFileSync("/sys/fs/cgroup/cpu.max", "utf8").trim(),
  memory_max: readFileSync("/sys/fs/cgroup/memory.max", "utf8").trim(),
  fixture: "same synthetic XML generator as the test fixture Pod, 1000 rows/page, pre-generated",
  passes: runs };
writeFileSync("/out/source-metrics.json", JSON.stringify(metrics, null, 2));
console.log("SOURCE_CPU_METRICS " + JSON.stringify(metrics));
if (metrics.memory_max !== "536870912") throw new Error("Unexpected memory limit");
const [quota, period] = metrics.cpu_max.split(" ").map(Number);
if (quota / period !== 0.5) throw new Error("Unexpected CPU limit");
