/** 서버 프로세스 안에서 TTL과 LRU, 최대 항목 수·가중치를 함께 제한한다. */
type CacheEntry<T> = { value: T; expiresAt: number; weight: number };

export class TtlLruCache<T> {
  private readonly entries = new Map<string, CacheEntry<T>>();
  private totalWeight = 0;
  private timer: ReturnType<typeof setInterval> | undefined;
  private readonly maxEntries: number;
  private readonly maxWeight: number;
  private readonly sweepIntervalMs: number;

  constructor(maxEntries: number, maxWeight: number, sweepIntervalMs = 60_000) {
    this.maxEntries = maxEntries;
    this.maxWeight = maxWeight;
    this.sweepIntervalMs = sweepIntervalMs;
  }

  get size(): number { return this.entries.size; }
  get weight(): number { return this.totalWeight; }

  get(key: string): T | undefined {
    const entry = this.entries.get(key);
    if (!entry) return undefined;
    if (entry.expiresAt <= Date.now()) {
      this.remove(key);
      this.stopIfEmpty();
      return undefined;
    }
    // Map의 삽입 순서로 최근 사용 항목을 관리한다. TTL은 연장하지 않는다.
    this.entries.delete(key);
    this.entries.set(key, entry);
    return entry.value;
  }

  set(key: string, value: T, ttlMs: number, weight: number): void {
    this.remove(key);
    this.sweep();
    if (ttlMs <= 0 || weight > this.maxWeight || this.maxEntries <= 0) return;

    while (this.entries.size >= this.maxEntries || this.totalWeight + weight > this.maxWeight) {
      const oldest = this.entries.keys().next();
      if (oldest.done) break;
      this.remove(oldest.value);
    }
    this.entries.set(key, { value, expiresAt: Date.now() + ttlMs, weight });
    this.totalWeight += weight;
    if (!this.timer) {
      this.timer = setInterval(() => this.sweep(), this.sweepIntervalMs);
      this.timer.unref();
    }
  }

  clear(): void {
    this.entries.clear();
    this.totalWeight = 0;
    this.stopIfEmpty();
  }

  private remove(key: string): void {
    const entry = this.entries.get(key);
    if (!entry) return;
    this.entries.delete(key);
    this.totalWeight -= entry.weight;
  }

  private sweep(): void {
    const now = Date.now();
    for (const [key, entry] of this.entries) {
      if (entry.expiresAt <= now) this.remove(key);
    }
    this.stopIfEmpty();
  }

  private stopIfEmpty(): void {
    if (this.entries.size === 0 && this.timer) {
      clearInterval(this.timer);
      this.timer = undefined;
    }
  }
}

export class QueueFullError extends Error {}

/** 서로 다른 요청도 같은 슬롯을 공유한다. 대기열은 FIFO로 처리한다. */
export class TaskLimiter {
  private active = 0;
  private readonly queue: Array<() => void> = [];
  private readonly maxActive: number;
  private readonly maxPending: number;

  constructor(maxActive: number, maxPending: number) {
    this.maxActive = maxActive;
    this.maxPending = maxPending;
  }

  get activeCount(): number { return this.active; }
  get pendingCount(): number { return this.queue.length; }

  async run<T>(task: () => Promise<T>): Promise<T> {
    if (this.active < this.maxActive) {
      this.active += 1;
    } else {
      if (this.queue.length >= this.maxPending) throw new QueueFullError("조회 대기열이 가득 찼습니다.");
      await new Promise<void>((resolve) => this.queue.push(resolve));
    }
    try {
      return await task();
    } finally {
      // 대기 작업에 슬롯을 넘길 때 active는 유지해 새 요청이 앞지르지 않게 한다.
      const next = this.queue.shift();
      if (next) next();
      else this.active -= 1;
    }
  }
}
