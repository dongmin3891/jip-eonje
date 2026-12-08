# 격리 Kubernetes 안정성 검증

PR 전용 GitHub-hosted runner의 임시 kind 클러스터에서 실행한다. 운영 kubeconfig, Secret, DNS, Cloudflare, GHCR 게시, Argo CD는 사용하지 않는다. 운영 Deployment의 replica, 자원 제한(500m/512MiB), Probe 및 컨테이너 보안 설정을 복사하되 이미지·환경 변수·namespace·볼륨만 테스트 전용으로 대체한다. 실제 Next.js standalone 이미지의 test-only preload는 국토부 호출만 별도 fixture Service로 전달하고 외부 fetch는 거부한다. XML 생성과 인위적 지연은 별도 fixture Pod에서 처리한다. 실제 HTTP, XML 파싱 및 계약 필터링은 집언제 컨테이너에서 수행한다.

## 프로필

| 구분 | 기간 | 동시 HTTP 요청 | 가상 upstream 지연 |
| --- | --- | --- | --- |
| 일반 | 1/3/12개월 | 1/5/10 | 100ms |
| 혼합 | 1/3/12개월 | 5/10, 각 60초 이상 | 100ms |
| 극한 | 36개월 | 1/4/8/16, 180초 이상 반복 | 5ms |

- 두 프로필은 별도 namespace/새 집언제 Pod로 시작한다. 일반 프로필의 Cold 쿼리는 최근 36개 완료 월 내에서 서로 겹치지 않는 지역·월 키를 사용하고 즉시 반복 조회한다. 12개월×10지역(120키/120,000행)은 후보 캐시 상한(144키/144,000행)에 들어간다. 즉시 반복 조회의 fixture 호출 0회를 필수로 검증한다. 월별 실행 동시성 4는 유지하고 대기열을 36개로 조정한다. 실제 데이터 분포 및 메모리 상한 적합성은 이 실험만으로 확정하지 않는다.
- 혼합 요청 비율 70/20/10%(1/3/12개월), 요청 사이 5초 휴식은 임의의 테스트 가정이며 실제 방문 통계가 아니다. 100ms/5ms 지연 및 월별 1,000행(단지 일치 10행)은 합성 조건이며 국토부 실제 지연/행 수 분포가 아니다.
- 극한 16명에서 429는 예상 가능한 load shedding으로 별도 집계하며 일반 부하의 429, 5xx/timeout/데이터 오류, Probe 실패, Pod 재시작은 실패로 기록한다. CPU 한도 및 OOM, 정상 계약 반환·Cold/Warm·동시성도 검증한다.
- localhost port-forward에서 curl TTFB 및 total, HTTP 상태, 계약 건수·월 수·응답 SHA를 JSONL로 기록. 외부 Origin/Cloudflare TTFB와 구분한다.
- 각 프로필의 Kubernetes Summary API, cgroup CPU/throttling/memory, Probe counter, Pod 상태와 restart count, Events, 분리된 fixture 로그를 stability-results/normal 또는 stability-results/stress에 보관한다. 결과 아티팩트는 14일 보관. 미관측을 0으로 해석하지 않는다.
- percentile은 200 응답의 nearest rank이며 소수 샘플은 SLA 근거가 아니다. 일반/극한 모두 격리 재현이며 장기 운영 또는 실제 외부 API 성능을 보증하지 않는다.

## CPU 프로파일링 (진단 전용)

별도 matrix Job에서 기존과 같은 kind/500m/512MiB/단일 replica/Probe 및 분리된 fixture Pod를 사용한다. 실제 standalone Node.js 프로세스에 테스트용 preload를 마운트하고 로컬 파일 명령으로 Inspector CPU 샘플링(1ms 간격)과 perf_hooks 이벤트 루프 지연(20ms 해상도)을 시작·종료한다. Inspector 포트를 열지 않으며 운영 코드 및 설정은 수정하지 않는다.

- Cold 12개월 × 5지역, 동일 코호트 Warm 5회 반복, Cold 36개월 × 1지역. 별도 프로파일 파일, process.cpuUsage, ELU, 이벤트 루프 지연 및 HTTP/Kubernetes 원본 기록. Warm은 25건이고 Cold는 5건이므로 요청당 CPU로 환산하며 프로파일러 오버헤드가 섞인 응답 시간은 일반 부하 테스트의 성능 비교에 사용하지 않는다.
- 소스 수준 보완 실험: 동일 fixture 생성기로 XML 36페이지를 미리 생성하고, 기존 parse.ts를 별도 네트워크 차단 Docker 프로세스(500m/512MiB)에서 3회 반복 실행. Node Inspector 원본과 CPU 시간·행 수를 기록. Next.js 라우팅, HTTP, 단지 필터는 포함하지 않는다.
- V8 샘플 수는 CPU 시간 그 자체가 아니다. self/inclusive 샘플과 process.cpuUsage를 구분하며 번들된 함수의 원본 명칭이 불명확하면 소스 실험과 대조한다. 결과는 `stability-profile-...` 아티팩트에 저장한다.

## 파서 경량화 A/B

기존 콜백은 XML 경로 문자열(jPath)을 사용하지 않는다. fast-xml-parser 5.12.0의 `jPath: false` 옵션으로 불필요한 경로 문자열 생성을 줄이는 후보를 검증한다. 파서 버전, 엔티티 디코딩, 인증 오류 처리, 주소 매칭, 캐시·동시성, 리소스 제한은 변경하지 않는다. 같은 Node.js 컨테이너에서 고정 커밋의 parse.ts와 변경본을 동일 XML 36페이지로 6쌍 교차 실행하고, CPU/elapsed 원본 및 정상·오류 응답의 결과 동등성을 기록한다. 프로파일러 없는 독립 파서 실험이며 HTTP 성능이나 운영 성과를 보장하지 않는다. `parser-ab/parse-ab.json`을 확인한 후 개선 채택 여부를 결정한다.
