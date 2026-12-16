# N10 본 실험 분석 입력

담당 김태형. 본 실험(블라인드 프로토콜 복원)에 쓰는 분석 입력이다. 소스·기준 명세·정답표·숨은 평가 입력은 김태형·권세현이 저장소 밖에 보관하며, 초기 평가가 고정될 때까지 공개하지 않는다. 이 문서에는 프로토콜에 관한 정보를 적지 않는다.

| 파일 | 설명 | SHA-256 | 바이트 |
| --- | --- | --- | --- |
| `n10-server` | Linux x86-64 ELF, 심볼 제거 | `3bb7aaeefdc786b543c3a13d8af14096a1cde128debbe3372ec4b7e00a1859a6` | 18568 |
| `sessions.pcap` | 원본 클라이언트로 만든 루프백 세션 캡처 | `c4e826ac40d7ca8f320000104de288710b77ca84eeca0824e7b8b434637b41b1` | 8290 |

## N22 · 공개 바이너리 실행 확인

실험 대상은 Linux x86-64에서 실행하는 TCP 서버다. 분석에는 원본 클라이언트가 서버와 통신한 루프백 캡처를 사용한다. 서버 인자는 `[port]`(기본 `19010`)이고 `127.0.0.1`에 바인드한다. 클라이언트도 같은 네트워크 네임스페이스에서 접속한다.

저장소 루트에서 Docker Desktop 또는 Docker Engine으로 실행한다. N05 이미지가 없으면 `docker compose -f compose.n05.yaml build n05`로 빌드한다. 기존 N14 검증과 같은 이미지가 있다면 `N05_IMAGE=byte-by-byte-n05:rea6.8.0-pr11`로 지정할 수 있다.

```sh
docker run --rm --platform linux/amd64 --network none \
  --mount "type=bind,source=$PWD/experiment/n10,target=/n10,readonly" \
  "${N05_IMAGE:-byte-by-byte-n05:rea6.8.0}" bash -c '
    set -eu
    sha256sum /n10/n10-server /n10/sessions.pcap
    /n10/n10-server 19010 &
    pid=$!
    trap "kill $pid 2>/dev/null || true" EXIT
    for attempt in {1..50}; do
      if (exec 3<>/dev/tcp/127.0.0.1/19010) 2>/dev/null; then
        echo CONNECT_OK
        break
      fi
      kill -0 "$pid"
      if [ "$attempt" -eq 50 ]; then exit 1; fi
      sleep 0.1
    done
    kill "$pid"
    wait "$pid" || true
    trap - EXIT
    if (exec 3<>/dev/tcp/127.0.0.1/19010) 2>/dev/null; then exit 1; fi
    echo PORT_CLOSED
  '
```

두 해시가 위 표와 같고 `CONNECT_OK`, `PORT_CLOSED`가 나오면 실행 확인을 통과한다. 공개 확인은 서버 기동·TCP 연결·종료 범위다. 원본 클라이언트의 정답 비교와 정상·부하 측정은 [N18 기준선 기록](../../docs/evidence/N18-2026-11-30.md)을 따른다.

## N22 · 빌드와 자료 제작

빌드 환경은 Ubuntu 24.04의 N05 linux/amd64 이미지와 GCC 13.3.0이다. 유지관리자용 비공개 작업 폴더에 서버·원본 클라이언트 소스, `build.sh`, `capture.py`, `model.py`를 둔다. 공개 저장소 루트에서 `N10_PRIVATE_DIR`을 그 폴더의 절대 경로로 지정한 뒤 실행한다.

```sh
: "${N10_PRIVATE_DIR:?Set the absolute path to the private N10 directory}"
build_out=$(mktemp -d /tmp/n22-build.XXXXXX)
(cd "$N10_PRIVATE_DIR" && ./build.sh "$build_out")
cmp "$build_out/n10-server" experiment/n10/n10-server

docker run --rm --platform linux/amd64 --network none \
  --mount "type=bind,source=$N10_PRIVATE_DIR/capture.py,target=/capture.py,readonly" \
  --mount "type=bind,source=$N10_PRIVATE_DIR/model.py,target=/model.py,readonly" \
  --mount "type=bind,source=$build_out,target=/out" \
  "${N05_IMAGE:-byte-by-byte-n05:rea6.8.0-pr11}" \
  python3 /capture.py /out/n10-server /out/n10-client /out/capture.json
```

`build.sh`는 두 바이너리를 생성한다. `capture.py`는 원본 클라이언트로 정상 세션을 수행해 `tcpdump`로 루프백을 기록하고 출력 검증 결과를 별도 JSON에 남긴다. 새 캡처에는 새 타임스탬프와 TCP 연결 정보가 들어간다. 기존 실험을 재현할 때는 위 표의 고정 바이너리와 PCAP을 사용한다. 원본 클라이언트, 캡처 검증 JSON, 소스와 정답 자료는 비공개 위치에 보관한다.

2026-11-30 Codex 실행에서 공개 바이너리의 접속·종료를 확인했다. 비공개 소스를 다시 빌드한 서버는 고정 바이너리와 바이트 단위로 일치했고, 새 캡처에서 정상 세션 6개를 확인했다.

## 분석 조건

- 패킷만: `sessions.pcap`
- 패킷+바이너리: `sessions.pcap`과 `n10-server`

이 README와 저장소의 다른 문서를 분석 모델 입력에 넣을지는 N09 실행 기록에 남긴다.

제작 당시의 검증은 [N10 실행 기록](../../docs/evidence/N10-2026-11-09.md)에 있다.
