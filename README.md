# Byte by Byte

**REA-Assisted Reconstruction and Validation of a Custom TCP Application Protocol**  
Computer Networks · Team 5 · 2026-12-16

Can a model turn a TCP capture into a working client? Our blind trial stalled before transmission. We examined framing and session state separately. In a separate test using public request–reply traces as templates, we changed an earlier value while keeping the final request identical. The original Linux server returned a different final reply each time. We predicted the full reply stream in **40/40 variants across five conversations**.

[재현 실험과 실행 결과](docs/evidence/N09-2026-12-16.md) · [주차별 근거와 한계](docs/weekly/weeks-09-14.md) · [Linux 실행 기록](https://github.com/jeonguijong67-hub/byte-by-byte-protocol-agent/actions/runs/49778007378/job/153353582903) · [실험 계획](docs/proposal.md)

## 빠른 실행 · 바이트를 그대로 복사해도 통과할까?

저장소를 [ZIP으로 내려받아](https://github.com/jeonguijong67-hub/byte-by-byte-protocol-agent/archive/refs/heads/main.zip) 압축을 풀거나 아래처럼 복제한다. Python 3.10 이상과 Node.js 22 이상이 필요하다. 패키지 설치, Docker, API 키가 필요 없다.

```sh
git clone https://github.com/jeonguijong67-hub/byte-by-byte-protocol-agent.git
cd byte-by-byte-protocol-agent
python3 -I -B scripts/test_n09_e2_controls.py -v
```

ZIP을 풀었다면 저장소 루트에서 마지막 줄만 실행한다. Windows에서는 `python` 또는 `py -3`을 사용할 수 있다. Linux x86-64에서는 공개 N10 실행 파일의 해시를 확인한 뒤 로컬 서버를 띄워 검증한다. 다른 환경에서는 서버 검사 하나를 건너뛴다. 소켓을 열지 않고 표만 보려면 `node scripts/n09_e2_controls.mjs`를 실행한다.

| 공개 캡처로 만든 대조군 | 이어 붙인 요청 바이트 일치 | 메시지 경계와 내용 일치 | 원본 서버 응답 일치 |
|---|---:|---:|---:|
| 바이트를 하나씩 복사 | 6/6 | **0/22** | 6/6 |
| 끝의 검사 바이트만 처리 | 0/6 | 6/22 | 전송 전 중단 |
| 헤더에서 변하는 위치만 허용 | 0/6 | 0/22 | 전송 전 중단 |
| 두 조치 모두 적용 | 6/6 | **22/22** | 6/6 |

**서버가 같은 답을 돌려줘도 메시지 경계를 정확히 복원했는지는 따로 확인해야 한다.** E2는 주어진 요청을 해석한 뒤 다시 조립한다. 그래서 1바이트씩 복사한 결과도 재생을 통과한다. 위 표는 공개 대조군 실험이다. 원래 모델 점수는 그대로 유지했다.

[실행 코드](scripts/n09_e2_controls.mjs) · [집계 CSV](docs/evidence/N09-2026-12-16.csv) · [현재 테스트 로그](https://github.com/jeonguijong67-hub/byte-by-byte-protocol-agent/actions/runs/49778007378/job/153353582903) · [기존 E2 절차](docs/n12-e2-batch.md)

## 무엇을 복원했나

팀이 만든 TCP 서비스 N10에서 패킷만 제공한 조건 A와 같은 패킷에 바이너리 분석 근거를 추가한 조건 B를 비교했다. 두 조건 모두 Gemini 3.5 Flash-Lite를 사용했다. B가 받은 근거는 바이너리 개요와 함수 검색 결과였고 디컴파일된 함수 본문은 없었다. 따라서 이번 비교로 디컴파일된 구현을 제공하는 효과까지 판단할 수 없다.

| 검증 질문 | 관찰한 결과 | 해석 |
|---|---|---|
| 같은 마지막 요청에 왜 다른 답이 오나 | **앞선 값만 바꿨을 때 전체 응답 예측 40/40, 원래 응답을 그대로 쓰면 0/40** | 공개 6세션 중 앞선 값을 특정할 수 있는 5개에서 각 8건을 만들었다. 마지막 요청이 같아도 앞선 기록에 따라 답이 달라졌다. |
| 요청과 응답에서 함께 바뀌는 필드를 찾았나 | 원본 Linux 서버에서 변경 반영 48/48, 기존 응답 재사용 0/48 | 공개 세션 6개에서 각각 8개 변형을 만들었다. 임의의 새 명령이나 비공개 21건까지 검증한 결과로 확대하지 않는다. |

### 같은 마지막 요청에 다른 답이 온 이유

공개 대화에서 마지막 응답의 값이 앞선 요청 한 곳에 나타나는 경우를 찾았다. 그 값과 검사 바이트만 바꾸고, 마지막 요청은 매번 똑같이 보냈다. **대화별로 원본 1건과 변형 8건에서 마지막 응답이 9개씩 달랐다.** 마지막 요청만 보고 항상 같은 답을 내는 규칙은 이 차이를 설명할 수 없다. 이 실험은 기존 요청과 응답을 바탕으로 한 예측이며 임의의 새 명령을 자동으로 만드는 능력은 평가하지 않았다.

## 필드 변화와 세션 상태 재현하기

저장소 루트에서 Python 3.10 이상으로 실행한다. 표준 라이브러리와 저장소에 포함된 공개 입력만 사용한다. 이 절의 두 실험은 모델 키, 외부 서비스, 비공개 입력이 필요 없다. Windows에서는 환경에 따라 `python3` 대신 `python` 또는 `py -3`를 쓴다.

```sh
python3 -I -B scripts/n09_framing.py --loopback
```

- 공개 6세션에서 한 번에 한 세션을 빼고 나머지 5개만으로 후보를 찾는다. 길이만으로는 매번 **후보 3개**가 남는다.
- 44개 메시지에 대해 한 곳 분할 614개, 두 곳 분할 16,888개, 잘린 메시지 582개를 검사한다. 로컬 소켓에서 읽기 상한을 바꿔도 각 조건의 12개 방향별 스트림을 복원해야 한다.
- 아래 명령은 **Linux x86-64** 환경에서 해시를 검증한 [공개 N10 서버](experiment/n10/README.md)를 로컬에서 실행하고 자동으로 종료한다.

```sh
python3 -I -B scripts/n09_framing.py --native
python3 -I -B scripts/test_n09_state.py -v
```

첫 명령은 세 전송 방식 모두 `replay 6/6, predicted 48/48, unchanged baseline 0/48, socket errors 0`을 확인한다. 같은 48건을 반복했다. 두 번째 명령의 `State totals`에서 `(5, 40, 0, 0)`은 원본 5건 일치, 변형 40건 일치, 원본 응답을 재사용한 예측 0건 일치, 소켓 오류 0건을 뜻한다.

[상태 검증](scripts/test_n09_state.py) · [프레임 처리 코드](scripts/n09_framing.py) · [회귀 테스트](scripts/test_n09_framing.py) · [측정 범위와 방법](docs/evidence/N09-2026-12-16.md)

## 주차별 진행

| 주차 | 막힌 지점과 조치 | 결과와 근거 |
|---|---|---|
| 9주차 및 초기 구축 | N05·N06·N07. 도구가 실행되는지와 실제 통신이 맞는지를 따로 검사했다. | [연습 서버 TCP 21/21, REA 단독 실행](docs/evidence/N05-N07-integration-2026-11-09.md) · [A/B 입력 준비](docs/evidence/N09-2026-11-13.md) |
| 10주차 | N08·N09. 새 환경에서 웹 모듈 6개가 누락돼 Git 제외 규칙을 수정하고 다시 설치했다. | [웹 테스트 51/51, 3회](docs/evidence/N08-2026-11-20.md) · [저장된 연습 명세 A·B 각 15/15](docs/evidence/N05-N09-Gemini-integration-2026-11-17.md) |
| 11주차 | N09·N12. 본 실험 1차에서 API 오류와 명세 오류를 분리하고 다음 회차의 시행 규칙을 고정했다. | [503 오류 5회, 형식 오류 1회, 유효 후보 각 2개](docs/n09-live-model.md) · [웹 연습 검증](docs/evidence/N12-2026-11-24.md) |
| 12주차 | N09·N12·N23. 2차 자동 복원 실패를 원본 바이트 재생과 대조했다. 원본 클라이언트의 부하 기준선도 측정했다. | [송신 종료 처리 후 공개 재생 6/6](docs/n12-e2-batch.md) · [200세션/초, 60초씩 3회, 36,000건 무오류](docs/evidence/E3-2026-12-05.md) |
| 13주차 | N09·N12. 첫 메시지와 전체 대화의 복원을 구분하고 TCP 읽기 단위를 바꿨다. | [명령과 순번을 함께 처리한 이유](docs/weekly/weeks-09-14.md#week-13) |
| 14주차 | N09·N12·N23. 단순 바이트 복사와 프레임 복원을 비교하고 원본 서버에서 응답 예측을 검증했다. | [재생 점수의 한계](docs/weekly/weeks-09-14.md#week-14) · [12월 16일 실험](docs/evidence/N09-2026-12-16.md) |

## 검증 범위와 자료

- **원래 A/B 실험**은 [공통 평가 형식](docs/n03-evaluation-format.md)과 [모델 실행 규칙](docs/n09-live-model.md)을 따른다. 후속 코드를 적용해 원래 점수를 바꾸지 않았다.
- **후속 검증**은 공개 캡처와 원본 서버를 이용했다. 비공개 평가의 입력과 개별 명세는 공개 명령에 포함하지 않았다.
- **연습 및 부하 측정**은 [N06 SUM 연습](practice/n06/README.md)과 [N12 웹](docs/n12-web-client.md), [원본 클라이언트 E3 CSV](docs/evidence/E3-2026-12-05-load-summary.csv)로 나눴다. 연습 점수와 원본 처리량은 복원 클라이언트의 성능을 나타내지 않는다.
- **공개 범위**는 공개 입력, 재현 코드, 검증 가능한 집계와 해시다. 기준 소스와 정답표, 미관찰 입력과 개별 판정, 원본 모델 로그, 인증 정보는 제외했다.

<details>
<summary>초기 실행 기록과 개발 문서</summary>

- [REA 실행법](docs/rea-smoke.md) · [N05 초기 결과](docs/evidence/N05-2026-11-05.md) · [N06 초기 결과](docs/evidence/N06-2026-11-08.md)
- [N07 응답 평가기](docs/n07-evaluator.md) · [N05–N07 통합](docs/integration-handoff.md) · [Gemini와 웹 명세 연동](docs/n09-wire-handoff.md)
- [N09 A/B 준비](docs/n09-ab-preparation.md) · [초기 주간 기록](docs/weekly/2026-11-09-to-11-15.md) · [10주차 당시 초안](docs/weekly/week10-progress-report.md)
- [실험 및 기여 기록 원칙](CONTRIBUTING.md) · [AI 사용 기록](docs/ai-usage.md)

</details>
