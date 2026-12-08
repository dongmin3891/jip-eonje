// Diagnostic-only Node Inspector agent. No inspector listener is opened.
import { Session } from "node:inspector";
import { mkdir, readFile, writeFile, rename } from "node:fs/promises";
import { monitorEventLoopDelay, performance } from "node:perf_hooks";

const dir = "/tmp/jip-profile";
const post = (session, method, params = {}) => new Promise((resolve, reject) => {
  session.post(method, params, (err, result) => err ? reject(err) : resolve(result));
});
const atomicWrite = async (name, value) => {
  await writeFile(`${dir}/${name}.tmp`, value);
  await rename(`${dir}/${name}.tmp`, `${dir}/${name}`);
};
const nsToMs = (ns) => Number.isFinite(ns) && ns < 1e18 ? ns / 1e6 : null;

// The standalone app runs as PID 1; do not profile any child processes.
if (process.pid === 1) {
  await mkdir(dir, { recursive: true });
  let current;
  let last = "";
  let busy = false;
  const poll = setInterval(async () => {
    if (busy) return;
    busy = true;
    try {
      const command = (await readFile(`${dir}/cmd`, "utf8").catch((error) => {
        if (error.code === "ENOENT") return "";
        throw error;
      })).trim();
      if (!command || command === last) return;
      last = command;
      const match = /^(start|stop)-([a-z0-9-]+)$/.exec(command);
      if (!match) throw new Error("Invalid profiling command");
      const [, action, label] = match;
      if (action === "start") {
        if (current) throw new Error("Profile already active");
        const session = new Session();
        session.connect();
        try {
          await post(session, "Profiler.enable");
          await post(session, "Profiler.setSamplingInterval", { interval: 1000 });
          await post(session, "Profiler.start");
        } catch (error) {
          session.disconnect();
          throw error;
        }
        const delay = monitorEventLoopDelay({ resolution: 20 });
        delay.enable();
        current = { label, session, delay, start: performance.now(),
          cpu: process.cpuUsage(), elu: performance.eventLoopUtilization(),
          started_at: new Date().toISOString() };
      } else {
        if (!current || current.label !== label) throw new Error("Profile is not active");
        const { session, delay, cpu, elu, start, started_at } = current;
        const usage = process.cpuUsage(cpu);
        const utilization = performance.eventLoopUtilization(elu);
        const metrics = {
          pid: process.pid, node: process.version, started_at,
          finished_at: new Date().toISOString(),
          elapsed_ms: performance.now() - start,
          cpu_user_ms: usage.user / 1000, cpu_system_ms: usage.system / 1000,
          event_loop_utilization: utilization,
          event_loop_delay_resolution_ms: 20,
          event_loop_delay_samples: Number(delay.count),
          event_loop_delay_p50_ms: delay.count ? nsToMs(delay.percentile(50)) : null,
          event_loop_delay_p95_ms: delay.count ? nsToMs(delay.percentile(95)) : null,
          event_loop_delay_p99_ms: delay.count ? nsToMs(delay.percentile(99)) : null,
          event_loop_delay_max_ms: delay.count ? nsToMs(delay.max) : null,
        };
        delay.disable();
        current = undefined;
        try {
          const { profile } = await post(session, "Profiler.stop");
          await atomicWrite(`cpu-${label}.cpuprofile`, JSON.stringify(profile));
          await atomicWrite(`cpu-${label}.json`, JSON.stringify(metrics, null, 2));
        } finally {
          session.disconnect();
        }
      }
      await atomicWrite("ack", command);
    } catch (error) {
      console.error("isolated profiler error", error);
      await atomicWrite("ack", `error:${String(error)}`).catch(() => {});
    } finally {
      busy = false;
    }
  }, 100);
  poll.unref();
}
