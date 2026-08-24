# EDU Translate OPENRESEARCH 규약 v0.1

`OPENRESEARCH`는 이 저장소의 조사·실험·판정 근거를 재현 가능하게 연결하는
프로젝트 전용 규약이다. 보편적인 단일 연구 방법론이나 외부 표준이 아니며,
alphaXiv의 `OpenResearch` CLI 및 동명 기관·출판 플랫폼과의 호환성을 주장하지 않는다.
이 규약은 `PLAN.md`와 Phase별 기준 문서를 보조하며 대체하지 않는다.

## 기본 흐름

1. `questions/`에 질문과 반증 가능한 가설을 등록한다.
2. 외부 주장은 `sources/ledger.json`에 원본 URL, 발행 주체, 접근일, 지지 claim을
   기록한다. 재배포 권리가 불명확한 원문은 snapshot으로 복제하지 않는다.
3. Gate 후보 실험은 실행 전에 baseline, 변수, 표본, 지표, 판정 기준을
   `experiments/<id>/manifest.json`에 동결한다.
4. 실행 원시 결과는 도출 지표와 분리하고, 각 파일의 SHA-256와 환경을
   기록한 후 seal한다.
5. 분석과 한계를 보고서에 작성하고 `decisions/`의 판정이 질문·출처·실험 ID를
   참조하게 한다.
6. 정식 Phase Gate는 이 메타데이터와 따로 기존 완료 조건을 감사한다.

```text
REGISTER -> FREEZE -> RUN -> SEAL -> ANALYZE -> DECIDE -> GATE AUDIT
```

## 디렉터리

```text
docs/openresearch/
  index.json
  sources/ledger.json
  questions/OR-Q-xxxx.json
  experiments/OR-E-xxxx/manifest.json
  decisions/OR-D-xxxx.json
  schemas/*.schema.json
  evidence/<experiment-id>/<run-id>/  # 권리가 확인된 작은 원시 증거

data/openresearch-private/             # git ignored, LOCAL_ONLY 자료
```

`index.json`은 등록된 JSON 문서와 schema의 byte SHA-256를 갖는다. 등록 문서를 의도적으로
변경하면 검토 후 index hash도 함께 갱신한다. seal된 원시 증거는 덮어쓰지 않고
새 run이 이전 run을 `supersedes`한다. Git과 SHA-256는 변조 탐지를 제공하지만
외부 WORM 저장소처럼 기록 삭제 자체를 불가능하게 만들지는 않는다.

## Gate와 증거 분류

- `evidence_class=OBSERVATION_ONLY`는 실행 전 동결된 실험이 아닌 역사적 관찰이다.
- 합성 입력, transport smoke, 원시 증거 미보존, 운영자 제공 hash만 있는
  자료는 `NON_GATE / NOT_EVALUATED`다.
- `experiment_outcome`과 `gate.outcome`은 다르다. 가설을 지지하는 예비 결과도
  Gate 요건을 채우지 못하면 `NOT_EVALUATED`다.
- `PASS`, `FAIL`, `BLOCKED`는 실행 전 동결, 적합한 실제 입력, 보존된 원시 표본,
  독립 hash 확인, 완료 상태, 정합한 결론과 최종 결정이 모두 있는 `ELIGIBLE` 자료에만
  허용한다.
- v0.1의 `ELIGIBLE` 원시는 `docs/openresearch/evidence/<experiment>/<run>/` 아래의
  비어 있지 않은 Git 추적 `REPOSITORY` 파일로 한정한다. 검증 가능한 외부 immutable
  locator 계약이 생기기 전까지 `LOCAL_ONLY`와 `EXTERNAL_IMMUTABLE`은 Gate에 쓰지 않는다.

## 보안·개인정보·라이선스

- 아티팩트는 `OPEN`, `RESTRICTED`, `LOCAL_ONLY`, `SECRET_NEVER_RECORD`로 분류한다.
- API key와 Authorization header는 `SECRET_NEVER_RECORD`이며 hash나 redacted 본도 남기지 않는다.
- 게임 스크린샷·대사·파생 용어집은 재배포 권리를 확인하기 전에 `LOCAL_ONLY`다.
- 라이선스가 확인되지 않은 자료는 `NOASSERTION`으로 남기며 공개 가능하다고
  추정하지 않는다.
- OCR 원문·prompt·응답 본문은 기본 미기록이며, 품질 평가가 필요하면 권리가
  확인된 fixture ID를 참조한다.

## Baseline 기록

`OR-E-0001`은 `PLAN.md`에 남은 Rosetta 옵션 96회 smoke를 소급 등록한 것이다.
원시 request/response, 개별 latency, 실행 환경 snapshot을 보존하지 않았으므로
`OBSERVATION_ONLY / NON_GATE / NOT_EVALUATED`이다. 이 기록은 `temperature=0.7`,
`max_completion_tokens=64`, `stream=true`, `n=1`의 호환성 smoke만 말하며
성능·품질·0.7초 end-to-end 달성을 주장하지 않는다.

`OR-Q-0002`~`OR-Q-0004`는 각각 Rosetta 공식 template/server 옵션, 게임별
선택 용어집의 품질·지연, Capture→Tiny OCR→Rosetta→Overlay 700 ms 가설을
추적하는 ACTIVE 질문이다. 대응하는 `OR-E-0002`~`OR-E-0004`는 아직 실행하지
않은 `PLANNED_EXPERIMENT / NON_GATE / NOT_EVALUATED` 계획이며 결과를 주장하지
않는다.

`OR-E-0005`는 `OR-Q-0004`에 연결된 별도의 합성 사전 실험 계획이다. 저장소가 소유한
서로 다른 합성 문장 100개를 고정 Qt 창에 순서대로 렌더링하고, Windows GDI Capture,
Tiny OCR, Rosetta plain stream, 최종 검증과 메모리 `benchmark_commit`까지 구간별로
측정한다. 이 sink는 Phase 9 Overlay가 아니며, 실행 결과가 생겨도 항상
`SYNTHETIC / NON_GATE / NOT_EVALUATED`로 남는다. `run-20260822-001`은 사전 동결한 구현
commit, 실행 명령, fixture/model/server/implementation hash로 실행·봉인됐다. 측정 100건 중
OCR exact와 유효 benchmark commit은 98건, OCR mismatch는 2건이었다. 전체 nearest-rank
P50은 687.089 ms, P95는 777.9584 ms이므로 합성 700 ms 가설은 `REFUTES`다. 이는 실제 게임
Phase 6이나 Phase 9 Overlay Gate 판정이 아니며 두 Gate는 계속 `NOT_EVALUATED`다.

`OR-Q-0005`는 Phase 13 전에 삽입한 Phase 12A Text Source/melonDS GDB PoC를 추적한다.
공식 melonDS 1.1/current source와 GNU GDB RSP 문서에서 GDB/JIT 비호환, ARM9/ARM7 기본 port,
stock listener의 `INADDR_ANY`/무인증, CPU별 단일 client, read/write packet 경계, main-memory
주소와 NDS Game Code 위치, 미병합 Lua/watchpoint 작업을 확인했다. 앱은 이 제약을 근거로
`127.0.0.1` 고정, read-only application API, 정확한 4-byte Game Code와 per-Region bounded read,
OCR fallback을 설계한다.

대응하는 `OR-E-0006`은 한 실제 ROM/build에서 hotkey/request 시점 read와 실패 경로를 검증할
미실행 계획이다. binary, ROM, binding, 환경과 raw evidence가 동결되지 않았으므로
`PLANNED_EXPERIMENT / ACTUAL_GAME / NON_GATE / NOT_EVALUATED`다. 이번 구현 단위는 지속
polling/dedupe, ROM version/header CRC, mapping hash, sentinel 또는 범용 자동 discovery를 포함하지
않으며, 공식 source review 자체를 실제 대사 추출·지연·emulator 영향의 결과로 사용하지 않는다.

`OR-Q-0006`과 `OR-D-0002`는 Phase 18 Windows packaging 조사를 추적한다. 공식 Qt/Nuitka/
Inno Setup/Microsoft/PaddleOCR/llama.cpp 문서를 근거로 Nuitka standalone + per-user installer,
명시적 OCR model directory와 strict component manifest를 선택했다. `BASE offline install`과
`FULL_LOCAL offline translation`은 별도 Gate이며, 현재 공식 자료 검토와 개발 PC 감사는 실제
standalone/clean-VM 증거가 아니므로 두 Gate 모두 `NOT_EVALUATED`다.

## 검증

```powershell
.\.venv\Scripts\python.exe -m game_translator.openresearch.validation `
  docs/openresearch --requirements docs/requirements-v2.0.md
```

검증기는 Draft 2020-12 schema, local-only `$ref`/`$dynamicRef`, 중복 JSON key·NaN,
schema를 포함한 index hash, ID·참조, 경로 이탈·Windows ADS, Git 추적 raw,
상태·결론·최종 결정과 Gate 조합을 fail-closed로 검사한다. 구조 검증
통과는 Phase Gate 통과 판정이 아니다.
