import "server-only";
import { z } from "zod";

const count = z.number().int().nonnegative();
const statsSchema = z.object({
  status: z.literal("available"),
  todayVisits: count,
  lastThirtyDaysVisits: count.nullable(),
  totalVisits: count.nullable(),
});

export async function SiteTraffic() {
  const url = process.env.JIP_TRAFFIC_API_URL;
  if (!url) return null;

  let stats;
  try {
    const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(1800) });
    if (response.ok && response.headers.get("X-Analytics-Stale") !== "true") {
      stats = statsSchema.parse(await response.json());
    }
  } catch {
    // 방문 통계가 지연돼도 지도와 단지 검색을 계속 제공한다.
  }

  return (
    <footer aria-label="집언제 방문 통계" className="shrink-0 border-t border-neutral-200 bg-[#fbfaf6] px-3 py-1.5 text-center text-xs text-neutral-600 tabular-nums">
      {stats ? (
        <div className="flex flex-wrap justify-center gap-x-4 gap-y-1">
          <span>오늘 방문 <strong>{stats.todayVisits.toLocaleString("ko-KR")}회</strong></span>
          {stats.lastThirtyDaysVisits !== null && <span>최근 30일 <strong>{stats.lastThirtyDaysVisits.toLocaleString("ko-KR")}회</strong></span>}
          {stats.totalVisits !== null && <span>누적 방문 <strong>{stats.totalVisits.toLocaleString("ko-KR")}회</strong></span>}
        </div>
      ) : "방문 통계를 잠시 불러올 수 없어요."}
    </footer>
  );
}
