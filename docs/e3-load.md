# E3 부하 측정 도구

담당 **권세현**(N19·N23). 스크립트 `scripts/e3-load.py`, 테스트 `scripts/test_e3_load.py`. 결과는 N03 [`load-summary.csv`](templates/load-summary.csv) 형식(§2.3)으로 쓴다.

**본 측정 결과(2026-12-05~06): [E3 부하 측정 결과](evidence/E3-2026-12-05.md)** — 60초 연속 3회 안정이 확인된 최고 요청률은 200/s.

## 측정 방식 (2026-12-02 김태형·권세현 합의)

- **요청 1건 = TCP 세션 하나.** 목표 요청률의 간격마다 클라이언트 프로세스를 하나 띄운다(open-loop). 응답을 기다리지 않고 다음 요청을 시작하므로, 서버가 느려져도 시도 요청률이 낮아지지 않는다.
- 클라이언트는 `CLIENT 포트 인자...`로 실행되어 부하 기기의 `127.0.0.1:포트` 중계에 접속한다. 포트는 요청마다 따로 배정하고, 클라이언트가 끝난 뒤 1초 쉬었다가 다른 요청에 다시 준다. 그래서 중계 세션과 요청이 같은 요청 ID로 이어진다. 중계는 서버(`--target`)로 연결을 넘기고, **세션마다 접속부터 종료까지 시간**을 잰다. 이 가운데 **성공한 요청**의 값이 `p50_ms`·`p95_ms`다. 프로세스 시작 시간은 따로 기록한다.
- 세션 인자는 `--sessions` 파일(`[{"id", "args": [...]}]`)에서 차례로 쓴다. 측정 전 세션마다 한 번 실행한 출력이 기준이다. **종료 코드 0이고 출력이 기준과 같으면 성공**, 그 밖(다른 출력·0이 아닌 종료·시간 초과)은 오류다. 기준 실행에서 중계가 서버에 연결하지 못하면 측정하지 않는다(종료 코드 2).
- **안정 기준:** 오류율 1% 미만, 성공 처리율이 목표 요청률의 95% 이상.
- **단계:** 10 → 50 → 100 → 200 → 400세션/초로 짧게 올려 최대 안정 요청률을 찾고, 그 약 10%·50%·100%를 `low`·`medium`·`high`로 한다. 본 측정은 워밍업 10초 + 측정 60초, 단계마다 3회 반복.

## 부하 쪽 한계 표시

부하 기기가 따라가지 못하면 서버 측정이 아니다. 예약 시각보다 `--max-lag-ms`(기본 500) 넘게 늦거나, 실행 중인 클라이언트가 `--max-inflight`(기본 1000) 이상이면 그 단계를 멈추고 `notes`에 `GENERATOR_LIMITED`를 적는다(종료 코드 3). 이 행은 서버 성능으로 해석하지 않는다. `notes`에는 부하 기기 CPU, 최대 동시 연결 수, 프로세스 시작 p95, 최대 예약 지연도 남는다. 단계별 상세는 `OUT.jsonl`에 단계가 끝날 때마다 쓴다.

### 부하 기기 포트 고갈

Windows의 Docker Desktop에서 실행하면 컨테이너가 여는 연결마다 **Windows 포트**를 하나씩 쓰고, 그 포트는 연결이 끝난 뒤에도 TIME_WAIT로 120초 묶인다. 기본 동적 포트는 16,384개라서, 지속할 수 있는 최대는 약 16384 ÷ 120 ≈ 136세션/초다. 이를 넘으면 포트가 바닥난 몇 초 동안 서버와 상관없이 모든 연결이 `ECONNREFUSED`로 실패하고, 가장 오래된 포트가 풀릴 때(첫 연결 뒤 약 120초) 회복된다(2026-12-05 김태형 서버 진단: N10·에코 모두 250/s에서 같은 실패, 컨테이너 연결 1,000개 → Windows TIME_WAIT 1,006개).

`--port-budget 16384 --port-hold 120`을 주면 도구가 최근 `--port-hold`초 동안 연 연결 수를 세어 예산의 90%에 닿는 단계를 멈추고 `GENERATOR_LIMITED: port budget …`으로 적는다. 측정 전에 예산을 넘을 요청률은 경고한다. 예산 값은 `netsh int ipv4 show dynamicport tcp`의 Number of Ports다. 포트를 늘리려면 관리자 PowerShell에서 `netsh int ipv4 set dynamicport tcp start=10000 num=55535`(되돌리기: `start=49152 num=16384`) 후 `--port-budget 55535`로 측정한다. 부하 기기 자체에서 `EADDRNOTAVAIL`·`EADDRINUSE`가 나도 그 단계는 `GENERATOR_LIMITED`다. 반납한 중계 포트가 쉬는 동안 새 중계 포트를 열지 못해도(`EMFILE` 등) 그 단계를 멈추고 `GENERATOR_LIMITED: could not open a relay port (오류)`로 적는다. 그때까지의 회차 기록은 그대로 남는다.

## 지연 지표와 원본 기록

- `p50_ms`·`p95_ms`(CSV·`OUT.jsonl`): 측정 구간 안에서 **성공한 요청만**의 중계 지연(접속~종료). 요청 ID로 요청과 중계 세션을 잇는다. 요청 하나가 여러 번 접속하면(재시도 등) 첫 접속부터 마지막 종료까지를 그 요청의 중계 지연으로 본다(접속 수는 `OUT.requests.csv`의 `relay_count`). 성공이 0건이면 두 칸 모두 비운다(N03 §2.3 정상 응답 지연). 성공했는데 중계 세션이 없는 요청은 분위수에서 빠지며, 그 수를 `OUT.jsonl`의 `success_relay_missing`과 CSV `notes`에 남긴다.
- `relay_all_p50_ms`·`relay_all_p95_ms`(`OUT.jsonl`): 성공 여부와 관계없이 **서버 접속에 성공한 중계 세션 전체**. 2026-12-05 측정 결과(`docs/evidence/E3-2026-12-05*.csv`)의 `p50_ms`·`p95_ms`는 이 이전 정의로 기록됐다.
- `process_p50_ms`·`process_p95_ms`(`OUT.jsonl`): **성공한 요청만**의 클라이언트 프로세스 시작~종료 시간(시작 시간 `spawn_*` 포함). 중계 기준보다 수 ms 낮다.
- `success_relay_p50_ms`·`success_relay_p95_ms`(`OUT.jsonl`): **성공한 요청만**의 중계 지연. CSV `p50_ms`·`p95_ms`와 같은 값이다.
- 요청별·세션별 원본도 함께 쓴다. `OUT.requests.csv`: 단계·요청 ID·세션 ID·측정 구간 여부(`in_window`)·시작 시각(UTC)·`spawn_ms`·`total_ms`·종료 코드·시간 초과·성공 여부·`relay_ms`·서버 접속 성공 여부·접속 오류 종류. `OUT.relay.csv`: 단계·요청 ID·접속 시각(UTC)·측정 구간 여부·`duration_ms`·서버 접속 성공 여부·접속 오류 종류. 이 파일로 어떤 기준의 분위수든 다시 계산할 수 있다.
- 단계별로 두 지표를 나란히 모은 표는 `python3 scripts/e3-success-latency.py OUT [OUT ...] --out 파일.csv`로 만든다. `OUT.requests.csv`가 있으면 성공 요청 분위수를 원본에서 다시 계산해 `OUT.jsonl`과 일치하는지 확인한다.

## 서버 접속 실패 기록

중계가 서버에 접속하지 못하면 오류 종류와 시각을 남긴다. `OUT.jsonl`의 각 단계에 `step_started_at`·`step_ended_at`(UTC), `upstream_errors`(종류별 건수), `upstream_failure_first`·`upstream_failure_last`, `upstream_failures_per_second`(초 단위 건수)가 들어가고, CSV `notes`에는 `upstream_errors=ECONNREFUSED:136,ECONNRESET:1 first=… last=…`처럼 요약이 붙는다. 종류는 Windows·Linux 공통 이름으로 쓴다: `ECONNREFUSED`(포트에서 거절), `ECONNRESET`·`ECONNABORTED`(연결 중 끊김), `TIMEOUT`(5초 안에 연결 안 됨), 그 밖은 errno 이름.

## 실행 예

```sh
python3 scripts/e3-load.py --client /path/client --sessions /저장소밖/sessions.json \
  --target 서버IP:포트 --rates 10,50,100 --levels low,medium,high \
  --warmup 10 --duration 60 --repeats 3 --run-id E3-original-YYYYMMDD \
  --server-spec "서버 기기 사양" --link "separate hosts, same Wi-Fi" --out runs/e3/E3-original-YYYYMMDD
```

- `code_commit`은 이 체크아웃의 git HEAD(변경이 있으면 `-dirty`)로 자동 기록된다.
- 비공개 세션 인자는 저장소 밖에 두고, 결과 파일은 `runs/`(Git 제외) 아래에 쓴다. `--out`의 상위 폴더가 없으면 만든다.
- Windows Docker에서는 클라이언트 실행 파일을 컨테이너 안(예: `/tmp`)에 복사해서 `--client`로 지정한다. 호스트 폴더 마운트에서 바로 띄우면 프로세스 시작이 느려져 부하 쪽 한계가 낮아진다.
- Python 3.11 이상, 표준 라이브러리만 쓴다. CPU 기록은 Linux(`/proc/stat`)에서만 된다.

## 2026-12-02 확인 기록 (AI 실행)

| 확인 | 결과 |
| --- | --- |
| `python3 -m unittest discover -s scripts -p "test_*.py"` (Python 3.12, macOS) | 35/35 (이 도구 9개 포함) |
| N05 이미지(linux/amd64, Apple Silicon Rosetta)에서 서버·클라이언트 같은 컨테이너, 100/s 10초 | 오류 0, p95 3.7ms, 부하 쪽 CPU 11.6% |
| 같은 조건 200/s·400/s | 워밍업 중 예약 지연 500ms 초과 → `GENERATOR_LIMITED`. 에뮬레이션에서 클라이언트 프로세스를 초당 200개 띄우지 못함 |

파일럿(22:22, 이전 버전 도구, 김태형 MacBook 서버·같은 공유기 대역): 10·50·100/s 모두 오류 0·처리율 100%. 200/s는 부하 쪽 프로세스 시작 지연으로 무효. 100/s를 넘는 구간은 x86 부하 기기에서 다시 잰다.

## 대조 측정: 에코 서버

실패가 N10 서버 때문인지, 서버 앞의 포트 게시·중계 경로 때문인지 가르기 위한 측정이다. 서버 기기에서는 N10 서버 자리(같은 컨테이너, 같은 주소·포트)에 에코 서버만 바꿔 띄우고 포트 게시와 중계는 그대로 둔다.

```sh
node scripts/e3-echo-server.mjs 127.0.0.1 19010   # 연결마다 요청 전체를 돌려줌, 바쁜 초마다 accepted=N errors=M 한 줄
```

부하 기기에서는 같은 도구에 에코 클라이언트(C, N10 클라이언트처럼 가볍게 뜸)와 공개 세션 파일을 쓴다.

```sh
gcc -O2 -Wall -Wextra -o /tmp/e3-echo-client scripts/e3-echo-client.c
python3 scripts/e3-load.py --client /tmp/e3-echo-client --sessions scripts/e3-echo-sessions.json \
  --target 서버IP:포트 --rates 125,250 --levels medium,high --warmup 10 --duration 60 --repeats 3 \
  --condition echo-control --client-version e3-echo-client --client-origin control \
  --run-id E3-echo-control-YYYYMMDD --server-spec "… -> e3-echo-server.mjs" --link "separate hosts, same Wi-Fi" \
  --out runs/e3/E3-echo-control-YYYYMMDD
```

에코에서도 같은 요청률에서 접속 실패가 나면 경로 쪽, 나지 않으면 N10 서버·중계 쪽으로 좁힌다. 서버 기기의 `accepted=` 줄과 부하 기기의 `upstream_failures_per_second`를 초 단위로 맞춰 본다(두 기기 시간 동기화 필요).

2026-12-05 갤럭시북 리허설(AI 실행): 컨테이너 안에서 직접 연결하면 400/s까지 오류 0. 갤럭시북 Docker Desktop 게시 포트를 거치면 250/s 10초를 4회 중 3회는 오류 0, 1회는 `ECONNREFUSED` 103건(4%)과 연결 131건이 약 8분 뒤에야 서버에 도착해 그 단계가 8분 걸림. 원인은 확인하지 못했다.
