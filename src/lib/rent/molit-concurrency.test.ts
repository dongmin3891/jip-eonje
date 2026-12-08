/** @jest-environment node */

jest.mock("server-only", () => ({}));
jest.mock("@/lib/rent/molit-client", () => ({ fetchMolitMonth: jest.fn() }));

import { getComplex } from "@/lib/complexes";
import { getRentContracts } from "@/lib/rent/molit";
import { fetchMolitMonth } from "@/lib/rent/molit-client";

const loadMonth = jest.mocked(fetchMolitMonth);
const months = Array.from({ length: 36 }, (_, index) =>
  `${2020 + Math.floor(index / 12)}${String(index % 12 + 1).padStart(2, "0")}`,
);
const base = getComplex("5d48b3157f")!;
const query = (lawdCd: string, selectedMonths = months) =>
  getRentContracts({ ...base, lawdCd }, "2020-01-01", "2022-12-31", selectedMonths, "test-key");

beforeEach(() => { loadMonth.mockReset(); });

it("서로 다른 지역의 36개월 조회 4개도 프로세스 전체에서 최대 4개만 실행한다", async () => {
  let active = 0;
  let peak = 0;
  loadMonth.mockImplementation(async () => {
    active += 1;
    peak = Math.max(peak, active);
    try {
      await new Promise((resolve) => setTimeout(resolve, 1));
      return [];
    } finally {
      active -= 1;
    }
  });
  await Promise.all(["11001", "11002", "11003", "11004"].map((code) => query(code)));
  expect(loadMonth).toHaveBeenCalledTimes(144);
  expect(peak).toBe(4);
});

it("동일 지역 동시 요청은 대기 중인 작업도 공유하고 Warm Cache에서는 다시 호출하지 않는다", async () => {
  loadMonth.mockImplementation(async () => {
    await new Promise((resolve) => setTimeout(resolve, 1));
    return [];
  });
  await Promise.all(Array.from({ length: 4 }, () => query("11005")));
  expect(loadMonth).toHaveBeenCalledTimes(36);
  loadMonth.mockClear();
  await query("11005");
  expect(loadMonth).not.toHaveBeenCalled();
});

it("실패한 동일 키는 inFlight에서 제거되어 재시도할 수 있다", async () => {
  loadMonth.mockRejectedValueOnce(new Error("upstream")).mockResolvedValueOnce([]);
  await expect(query("11006", ["202001"])).rejects.toThrow("upstream");
  await expect(query("11006", ["202001"])).resolves.toMatchObject({ contracts: [] });
  expect(loadMonth).toHaveBeenCalledTimes(2);
});
