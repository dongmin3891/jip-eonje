import "server-only";

import type { Complex } from "@/lib/complexes";
import { matchesComplex } from "@/lib/rent/match";
import { fetchMolitMonth } from "@/lib/rent/molit-client";
import { isRecentMonth } from "@/lib/rent/period";
import { MolitError, type PublicDeal } from "@/lib/rent/parse";
import { QueueFullError, TaskLimiter, TtlLruCache } from "@/lib/rent/runtime-control";
import type { RentContract } from "@/lib/rent/types";

const RECENT_TTL_MS = 6 * 60 * 60 * 1000;
const STABLE_TTL_MS = 7 * 24 * 60 * 60 * 1000;
const MONTH_CONCURRENCY = 4;

// 12개월 × 10지역 × 1,000행의 합성 일반 부하를 담되 상한은 유지한다.
// 행 수는 메모리 바이트의 근사치이며 실제 메모리 한도는 별도 검증한다.
const MAX_CACHE_MONTHS = 144;
const MAX_CACHE_ROWS = 144_000;
// 동시 HTTP 10개 × 월별 worker 4개 - 실행 슬롯 4개. 실행 동시성은 유지한다.
const MAX_PENDING_MONTHS = 36;

const monthCache = new TtlLruCache<PublicDeal[]>(MAX_CACHE_MONTHS, MAX_CACHE_ROWS);
const monthLimiter = new TaskLimiter(MONTH_CONCURRENCY, MAX_PENDING_MONTHS);
const inFlight = new Map<string, Promise<PublicDeal[]>>();

async function fetchMonth(lawdCd: string, yyyymm: string, serviceKey: string): Promise<PublicDeal[]> {
  const cacheKey = `${lawdCd}:${yyyymm}`;
  const cached = monthCache.get(cacheKey);
  if (cached) return cached;

  const pending = inFlight.get(cacheKey);
  if (pending) return pending;

  const request = monthLimiter.run(() => fetchMolitMonth(lawdCd, yyyymm, serviceKey))
    .then((items) => {
      const ttl = isRecentMonth(yyyymm) ? RECENT_TTL_MS : STABLE_TTL_MS;
      monthCache.set(cacheKey, items, ttl, items.length);
      return items;
    })
    .catch((error: unknown) => {
      if (error instanceof QueueFullError) {
        throw new MolitError("QUOTA_EXCEEDED", "동시에 조회하는 요청이 많습니다. 잠시 뒤에 다시 시도해 주세요.");
      }
      throw error;
    })
    .finally(() => {
      inFlight.delete(cacheKey);
    });
  inFlight.set(cacheKey, request);
  return request;
}

async function mapLimit<T, R>(items: T[], limit: number, task: (item: T) => Promise<R>): Promise<R[]> {
  const results = new Array<R>(items.length);
  let cursor = 0;
  let failed = false;
  async function worker() {
    while (!failed && cursor < items.length) {
      const index = cursor;
      cursor += 1;
      try {
        results[index] = await task(items[index]);
      } catch (error) {
        failed = true;
        throw error;
      }
    }
  }
  const workers = Math.min(limit, items.length);
  await Promise.all(Array.from({ length: workers }, () => worker()));
  return results;
}

async function getComplexDeals(complex: Complex, months: string[], serviceKey: string): Promise<PublicDeal[]> {
  const uniqueMonths = [...new Set(months)];
  if (uniqueMonths.length === 0) return [];
  // 각 월을 받는 즉시 해당 단지 계약만 남겨 요청이 지역 전체 행을 오래 참조하지 않게 한다.
  const pages = await mapLimit(uniqueMonths, MONTH_CONCURRENCY, async (month) => {
    const deals = await fetchMonth(complex.lawdCd, month, serviceKey);
    return deals.filter((deal) => matchesComplex(deal, complex));
  });
  return pages.flat();
}

/**
 * 선택한 계약년월만 받은 뒤 단지 주소와 날짜 범위로 걸러 최신 계약일순으로 돌려준다.
 * 계약 고유번호가 없어 내용이 같은 행은 지우지 않는다. 페이지가 겹치면 건수가 늘 수 있다.
 */
export async function getRentContracts(
  complex: Complex,
  from: string,
  to: string,
  months: string[],
  serviceKey: string,
): Promise<{ contracts: RentContract[]; matchedAptNames: string[] }> {
  const complexDeals = await getComplexDeals(complex, months, serviceKey);
  const matched = complexDeals.filter((deal) => deal.contractDate >= from && deal.contractDate <= to);

  matched.sort(
    (left, right) =>
      right.contractDate.localeCompare(left.contractDate) ||
      left.areaM2 - right.areaM2 ||
      (left.floor ?? 0) - (right.floor ?? 0) ||
      left.aptNm.localeCompare(right.aptNm, "ko"),
  );

  const contracts = matched.map((deal, index) => ({
    id: [
      deal.contractDate,
      deal.areaM2,
      deal.depositManwon,
      deal.monthlyRentManwon,
      deal.floor ?? "",
      deal.aptNm,
      deal.aptSeq ?? "",
      index,
    ].join("|"),
    contractDate: deal.contractDate,
    areaM2: deal.areaM2,
    depositManwon: deal.depositManwon,
    monthlyRentManwon: deal.monthlyRentManwon,
    floor: deal.floor,
    contractType: deal.contractType,
    aptNm: deal.aptNm,
    aptSeq: deal.aptSeq,
  }));

  const matchedAptNames = [...new Set(matched.map((deal) => deal.aptNm).filter(Boolean))];
  return { contracts, matchedAptNames };
}
