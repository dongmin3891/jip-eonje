// Test-only preload, mounted in the disposable pod; never bundled into the production app.
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";

const targets = JSON.parse(readFileSync("/fixture/targets.json", "utf8"));
const byDistrict = new Map(targets.map((target) => [target.lawdCd, target]));
const endpoint = "https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent";
const esc = (value) => String(value).replace(/[&<>"']/g, (character) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;" })[character]);
let active = 0;
let calls = 0;
let peak = 0;
const log = (event, extra = {}) => console.log(JSON.stringify({
  fixture: true, event, ts: new Date().toISOString(), calls, active, peak, ...extra,
}));

globalThis.fetch = async (input, init) => {
  const url = new URL(typeof input === "string" || input instanceof URL ? input : input.url);
  if (url.origin + url.pathname !== endpoint || url.searchParams.get("serviceKey") !== "isolated-fixture-only") {
    log("blocked-external-fetch", { origin: url.origin });
    throw new Error("External fetch forbidden in isolated test");
  }
  const district = url.searchParams.get("LAWD_CD");
  const month = url.searchParams.get("DEAL_YMD");
  const target = byDistrict.get(district);
  if (!target || !/^\d{6}$/.test(month) || url.searchParams.get("pageNo") !== "1" ||
      url.searchParams.get("numOfRows") !== "1000") {
    throw new Error("Unexpected fixture query");
  }

  active += 1;
  calls += 1;
  peak = Math.max(peak, active);
  log("start", { district, month });
  try {
    await sleep(5, undefined, { signal: init?.signal });
    const rows = Array.from({ length: 1000 }, (_, i) => {
      const matched = i < 10;
      return `<item><umdNm>${matched ? esc(target.legalDong.replace(/\s+/g, "")) : "fixture-unmatched"}</umdNm><jibun>${matched ? esc(target.lotNumber) : "999999"}</jibun><aptNm>Fixture-${i}</aptNm><aptSeq>${district}-${i}</aptSeq><excluUseAr>39.50</excluUseAr><dealYear>${month.slice(0,4)}</dealYear><dealMonth>${month.slice(4)}</dealMonth><dealDay>10</dealDay><deposit>${10000+i}</deposit><monthlyRent>50</monthlyRent><floor>5</floor><contractType>신규</contractType></item>`;
    }).join("");
    return new Response(`<?xml version="1.0" encoding="UTF-8"?><response><header><resultCode>000</resultCode></header><body><items>${rows}</items><numOfRows>1000</numOfRows><pageNo>1</pageNo><totalCount>1000</totalCount></body></response>`, {
      status: 200, headers: { "Content-Type": "application/xml; charset=utf-8" },
    });
  } finally {
    active -= 1;
    log("end", { district, month });
  }
};
log("ready");
