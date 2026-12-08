// Offline A/B of the one-line jPath change. No network, profiler, or fixture creation in timed sections.
import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import { performance } from "node:perf_hooks";
import { parseMolitXml as before } from "../../src/lib/rent/parse-before.ts";
import { parseMolitXml as after } from "../../src/lib/rent/parse.ts";
import { fixtureXml } from "./fixture-xml.mjs";

const target = { legalDong: "역삼동", lotNumber: "902" };
const district = "11680";
const pages = Array.from({ length: 36 }, (_, i) => {
  const month = String(2023 + Math.floor(i / 12)) + String(i % 12 + 1).padStart(2, "0");
  return fixtureXml(target, district, month).toString("utf8");
});
const item = "<item><umdNm>역삼동</umdNm><jibun>902번지</jibun><aptNm>A &amp; B &#xAC00;</aptNm><aptSeq>001</aptSeq><excluUseAr>39.5</excluUseAr><dealYear>2024</dealYear><dealMonth>7</dealMonth><dealDay>1</dealDay><deposit>50,000</deposit><monthlyRent>0</monthlyRent><floor>0</floor><cdealType>O</cdealType><roadnm>테헤란로</roadnm><roadnmbonbun>00007</roadnmbonbun><roadnmbubun>00002</roadnmbubun></item>";
const response = (code, items, count) => "<response><header><resultCode>" + code + "</resultCode></header><body><items>" + items + "</items><pageNo>2</pageNo><numOfRows>1000</numOfRows><totalCount>" + count + "</totalCount></body></response>";
const edgeCases = [
  response("000", item, 1), response("0", item + item, 2),
  response("000", "", 0), response("03", "", 0), response("3", "", 0),
  response("99", "", 0), response("000", "<item><dealYear>?</dealYear></item>", 1),
  response("000", item.replace("50,000", "bad"), 1),
  response("000", item.replace("<monthlyRent>0</monthlyRent>", "<monthlyRent/>"), 1),
  "<not-response/>", "", "<response><header>",
  ...["22", "30", "31", "32", "99"].map((code) =>
    "<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>" + code + "</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"),
];
const outcome = (parse, xml) => {
  try { return { ok: true, page: parse(xml) }; }
  catch (error) { return { ok: false, name: error.name, code: error.code, message: error.message }; }
};
for (const [index, xml] of [...pages, ...edgeCases].entries()) {
  assert.deepEqual(outcome(after, xml), outcome(before, xml), "Parser regression in case " + index);
}
for (const xml of pages) {
  const page = after(xml);
  assert.equal(page.items.length, 1000);
  assert.equal(page.totalCount, 1000);
}
const variants = { before, after };
for (const parse of Object.values(variants)) {
  for (let i = 0; i < 3; i += 1) parse(pages[i]);
}
assert.equal(typeof global.gc, "function", "Requires --expose-gc");
const cpuMax = readFileSync("/sys/fs/cgroup/cpu.max", "utf8").trim();
const memoryMax = readFileSync("/sys/fs/cgroup/memory.max", "utf8").trim();
const [quota, period] = cpuMax.split(" ").map(Number);
assert.equal(quota / period, 0.5);
assert.equal(memoryMax, "536870912");
const rows = [];
for (let pair = 0; pair < 6; pair += 1) {
  // Alternate order to reduce warm-up and runner drift bias.
  for (const variant of pair % 2 === 0 ? ["before", "after"] : ["after", "before"]) {
    global.gc();
    const parse = variants[variant];
    const start = performance.now();
    const cpuStart = process.cpuUsage();
    let count = 0;
    for (const xml of pages) count += parse(xml).items.length;
    const elapsed = performance.now() - start;
    const cpu = process.cpuUsage(cpuStart);
    assert.equal(count, 36000);
    rows.push({ pair: pair + 1, variant, pages: 36, rows: count,
      elapsed_ms: elapsed, cpu_user_ms: cpu.user / 1000, cpu_system_ms: cpu.system / 1000,
      cpu_total_ms: (cpu.user + cpu.system) / 1000, rss_bytes_after: process.memoryUsage().rss });
  }
}
const median = (values) => {
  const sorted = [...values].sort((a, b) => a - b);
  return (sorted[Math.floor((sorted.length - 1) / 2)] + sorted[Math.floor(sorted.length / 2)]) / 2;
};
const totals = Object.fromEntries(Object.keys(variants).map((variant) => {
  const runs = rows.filter((row) => row.variant === variant);
  return [variant, { cpu_median_ms: median(runs.map((row) => row.cpu_total_ms)),
    elapsed_median_ms: median(runs.map((row) => row.elapsed_ms)) }];
}));
const result = { node: process.version,
  parser_version: JSON.parse(readFileSync("/app/node_modules/fast-xml-parser/package.json", "utf8")).version,
  baseline_commit: "ad122edc3d1672a2811c3c5b16d10f6a9eaa8bba",
  change: "XMLParser jPath: false, existing tag-name-only callback",
  cpu_max: cpuMax, memory_max: memoryMax, network: "none",
  equality_cases: pages.length + edgeCases.length,
  repetitions: 6, pages_per_run: 36, synthetic_rows_per_page: 1000,
  gc: "explicit before each untimed variant; natural GC during timed parse",
  results: totals, rows };
writeFileSync("/out/parse-ab.json", JSON.stringify(result, null, 2));
console.log("PARSER_AB " + JSON.stringify(result));
