/** @jest-environment node */

import { QueueFullError, TaskLimiter, TtlLruCache } from "@/lib/rent/runtime-control";

describe("월별 TTL/LRU 캐시", () => {
  beforeEach(() => { jest.useFakeTimers(); });
  afterEach(() => { jest.useRealTimers(); });

  it("다시 읽지 않은 만료 항목도 주기적으로 제거한다", () => {
    const cache = new TtlLruCache<string>(3, 10, 100);
    cache.set("a", "A", 50, 2);
    cache.set("b", "B", 150, 3);
    jest.advanceTimersByTime(100);
    expect(cache.size).toBe(1);
    expect(cache.weight).toBe(3);
    expect(cache.get("a")).toBeUndefined();
    jest.advanceTimersByTime(100);
    expect(cache.size).toBe(0);
    expect(cache.weight).toBe(0);
    expect(jest.getTimerCount()).toBe(0);
  });

  it("최대 항목 수와 행 수를 지키고 최근 사용한 항목을 남긴다", () => {
    const cache = new TtlLruCache<string>(2, 5);
    cache.set("a", "A", 1000, 2);
    cache.set("b", "B", 1000, 2);
    expect(cache.get("a")).toBe("A");
    cache.set("c", "C", 1000, 3);
    expect(cache.get("b")).toBeUndefined();
    expect(cache.size).toBe(2);
    expect(cache.weight).toBe(5);
    cache.set("d", "D", 1000, 4);
    expect(cache.size).toBe(1);
    expect(cache.weight).toBe(4);
    cache.set("oversize", "X", 1000, 6);
    expect(cache.get("oversize")).toBeUndefined();
    expect(cache.get("d")).toBe("D");
    cache.clear();
  });

  it("읽어도 TTL은 연장되지 않고 같은 키 갱신은 가중치를 중복 계산하지 않는다", () => {
    const cache = new TtlLruCache<string>(2, 10);
    cache.set("a", "A", 100, 3);
    jest.advanceTimersByTime(80);
    expect(cache.get("a")).toBe("A");
    jest.advanceTimersByTime(20);
    expect(cache.get("a")).toBeUndefined();
    cache.set("a", "B", 100, 2);
    cache.set("a", "C", 100, 5);
    expect(cache.weight).toBe(5);
    expect(cache.get("a")).toBe("C");
    cache.clear();
  });
});

describe("프로세스 전체 조회 제한", () => {
  it("대기열을 제한하고 슬롯을 FIFO 순서로 넘긴다", async () => {
    const limiter = new TaskLimiter(1, 1);
    let release = () => {};
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const order: string[] = [];
    const first = limiter.run(async () => { order.push("first"); await gate; });
    const second = limiter.run(async () => { order.push("second"); });
    expect(limiter.activeCount).toBe(1);
    expect(limiter.pendingCount).toBe(1);
    await expect(limiter.run(async () => { order.push("rejected"); })).rejects.toBeInstanceOf(QueueFullError);
    release();
    await Promise.all([first, second]);
    expect(order).toEqual(["first", "second"]);
    expect(limiter.activeCount).toBe(0);
    expect(limiter.pendingCount).toBe(0);
  });

  it("실패한 조회도 슬롯을 반환한다", async () => {
    const limiter = new TaskLimiter(1, 1);
    const first = limiter.run(async () => { throw new Error("upstream"); });
    const second = limiter.run(async () => "ok");
    await expect(first).rejects.toThrow("upstream");
    await expect(second).resolves.toBe("ok");
    expect(limiter.activeCount).toBe(0);
    expect(limiter.pendingCount).toBe(0);
  });
});
