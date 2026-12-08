// Test-only upstream server, running in a separate Pod.
import { createServer } from "node:http";
import { fixtureXml } from "./fixture-xml.mjs";
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";

const targets = JSON.parse(readFileSync("/fixture/targets.json", "utf8"));
const byDistrict = new Map(targets.map((target) => [target.lawdCd, target]));
const delayMs = Number(process.env.FIXTURE_DELAY_MS ?? 100);
if (!Number.isFinite(delayMs) || delayMs < 0) throw new Error("Invalid fixture delay");
let active = 0;
let calls = 0;
let peak = 0;
const log = (event, extra = {}) => console.log(JSON.stringify({
  fixture: true, event, ts: new Date().toISOString(), calls, active, peak, ...extra,
}));

const server = createServer(async (req, res) => {
  const url = new URL(req.url ?? "/", "http://molit-fixture:8080");
  if (url.pathname === "/health") {
    res.writeHead(200).end("ok");
    return;
  }
  if (url.pathname !== "/rent" || req.method !== "GET" || url.searchParams.get("serviceKey") !== "isolated-fixture-only") {
    res.writeHead(400).end("Invalid fixture request");
    return;
  }
  const district = url.searchParams.get("LAWD_CD");
  const month = url.searchParams.get("DEAL_YMD");
  const target = byDistrict.get(district);
  if (!target || !/^\d{6}$/.test(month) || url.searchParams.get("pageNo") !== "1" ||
      url.searchParams.get("numOfRows") !== "1000") {
    res.writeHead(400).end("Unexpected fixture query");
    return;
  }

  active += 1;
  calls += 1;
  peak = Math.max(peak, active);
  log("start", { district, month });
  try {
    await sleep(delayMs);
    const body = fixtureXml(target, district, month);
    res.writeHead(200, { "Content-Type": "application/xml; charset=utf-8", "Content-Length": body.length });
    res.end(body);
  } catch (error) {
    log("fixture-error", { error: String(error) });
    if (!res.headersSent) res.writeHead(500);
    res.end();
  } finally {
    active -= 1;
    log("end", { district, month });
  }
});
server.listen(8080, "0.0.0.0", () => log("ready", { delayMs }));
