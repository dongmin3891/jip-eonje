// Test-only upstream server, running in a separate Pod.
import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";

const targets = JSON.parse(readFileSync("/fixture/targets.json", "utf8"));
const byDistrict = new Map(targets.map((target) => [target.lawdCd, target]));
const delayMs = Number(process.env.FIXTURE_DELAY_MS ?? 100);
if (!Number.isFinite(delayMs) || delayMs < 0) throw new Error("Invalid fixture delay");
const esc = (value) => String(value).replace(/[&<>"']/g, (character) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;" })[character]);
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
    const rows = Array.from({ length: 1000 }, (_, i) => {
      const matched = i < 10;
      return `<item><umdNm>${matched ? esc(target.legalDong.replace(/\s+/g, "")) : "fixture-unmatched"}</umdNm><jibun>${matched ? esc(target.lotNumber) : "999999"}</jibun><aptNm>Fixture-${i}</aptNm><aptSeq>${district}-${i}</aptSeq><excluUseAr>39.50</excluUseAr><dealYear>${month.slice(0,4)}</dealYear><dealMonth>${month.slice(4)}</dealMonth><dealDay>10</dealDay><deposit>${10000+i}</deposit><monthlyRent>50</monthlyRent><floor>5</floor><contractType>신규</contractType></item>`;
    }).join("");
    const body = Buffer.from(`<?xml version="1.0" encoding="UTF-8"?><response><header><resultCode>000</resultCode></header><body><items>${rows}</items><numOfRows>1000</numOfRows><pageNo>1</pageNo><totalCount>1000</totalCount></body></response>`, "utf8");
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
