# 격리 Kubernetes 안정성 검증

PR 전용 GitHub-hosted runner의 임시 kind 클러스터에서 실행한다. 운영 kubeconfig, Secret, DNS, Cloudflare, GHCR 게시, Argo CD는 사용하지 않는다. 운영 Deployment의 replica, 자원 제한(500m/512MiB), Probe 및 컨테이너 보안 설정을 복사하되 이미지·환경 변수·namespace·볼륨만 테스트 전용으로 대체한다. 실제 Next.js standalone 이미지의 test-only preload는 국토부 호출만 별도 fixture Service로 전달하고 외부 fetch는 거부한다. XML 생성과 인위적 지연은 별도 fixture Pod에서 처리한다. 실제 HTTP, XML 파싱 및 계약 필터링은 집언제 컨테이너에서 수행한다.

## 프로필

| 구분 | 기간 | 동시 HTTP 요청 | 가상 upstream 지연 |
| --- | --- | --- | --- |
| 일반 | 1/3/12개월 | 1/5/10 | 100ms |
| 혼합 | 1/3/12개월 | 5/10, 각 60초 이상 | 100ms |
| 극한 | 36개월 | 1/4/8/16, 180초 이상 반복 | 5ms |

- 두 프로필은 별도 namespace/새 집언제 Pod로 시작한다. 일반 프로필의 Cold 쿼리는 최근 36개 완료 월 내에서 서로 겹치지 않는 지역·월 키를 사용하고 즉시 반복 조회한다. 12개월×10지역은 캐시 상한(72키)을 초과하므로 Warm이라고 단정하지 않는다. fixture 호출 수로 검증한다.
- 혼합 요청 비율 70/20/10%(1/3/12개월), 요청 사이 5초 휴식은 임의의 테스트 가정이며 실제 방문 통계가 아니다. 100ms/5ms 지연 및 월별 1,000행(단지 일치 10행)은 합성 조건이며 국토부 실제 지연/행 수 분포가 아니다.
- 극한 16명에서 429는 예상 가능한 load shedding으로 별도 집계하며 일반 부하의 429, 5xx/timeout/데이터 오류, Probe 실패, Pod 재시작은 실패로 기록한다. CPU 한도 및 OOM, 정상 계약 반환·Cold/Warm·동시성도 검증한다.
- localhost port-forward에서 curl TTFB 및 total, HTTP 상태, 계약 건수·월 수·응답 SHA를 JSONL로 기록. 외부 Origin/Cloudflare TTFB와 구분한다.
- 각 프로필의 Kubernetes Summary API, cgroup CPU/throttling/memory, Probe counter, Pod 상태와 restart count, Events, 분리된 fixture 로그를 stability-results/normal 또는 stability-results/stress에 보관한다. 결과 아티팩트는 14일 보관. 미관측을 0으로 해석하지 않는다.
- percentile은 200 응답의 nearest rank이며 소수 샘플은 SLA 근거가 아니다. 일반/극한 모두 격리 재현이며 장기 운영 또는 실제 외부 API 성능을 보증하지 않는다.
