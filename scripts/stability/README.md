# 격리 Kubernetes 안정성 검증

PR 전용 GitHub-hosted runner에서 임시 kind 클러스터를 생성한다. 운영 kubeconfig, Secret, DNS, Cloudflare, GHCR 게시, Argo CD는 사용하지 않는다. 운영 Deployment의 replica, 자원 제한, Probe 및 컨테이너 보안 설정을 복사하되 이미지·환경 변수·namespace·볼륨만 테스트 전용으로 대체한다. 실제 Next.js standalone 이미지에 테스트 전용 fetch preload를 마운트하여 국토부 XML 대신 월별 1,000행의 합성 XML(단지 일치 10행, 인위적 5ms 지연)을 제공하며 다른 외부 fetch는 거부한다. 운영 소스에는 mock 분기나 실험 키를 추가하지 않는다.

- 36개월 Cold/Warm 5쌍, 같은 지역 4명, 다른 지역 4/8/16명, 4명 동시 반복 180초 이상. 16명 과부하 시 429는 정상적인 load shedding 후보로 별도 집계하며 5xx/timeout/데이터 오류는 실패로 기록한다.
- localhost port-forward에서 curl TTFB 및 total, HTTP 상태, 계약 건수·월 수·응답 SHA를 JSONL로 기록. 외부 Origin/Cloudflare TTFB와 구분한다.
- Kubernetes Summary API, cgroup CPU/throttling/memory 원본, Probe counter, Pod 상태와 restart count, Events, fixture 로더 로그를 아티팩트로 남긴다. cgroup 경로·수집 누락 및 샘플링 해상도에 따른 한계가 있으므로 미관측을 0으로 해석하지 않는다.
- percentile은 200 응답의 nearest rank이고 소수 샘플은 SLA 근거가 아니다. 3분 이상 반복 검증은 장기 운영 보증이 아니다.
- 결과 아티팩트는 14일 보관. CI가 통과하기 전 배포하지 않는다. 모든 테스트는 GitHub Actions의 별도 클러스터에서만 실행되며 PR 변경만으로 운영 배포되지 않는다.
