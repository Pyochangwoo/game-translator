# Phase 6 합성 통합 Benchmark 실행 계약

- OPENRESEARCH 실험: `OR-E-0005`
- 등록 상태: `COMPLETED / PREREGISTERED_EXPERIMENT / SEALED`
- 분류: `SYNTHETIC / NON_GATE / NOT_EVALUATED`
- 실제 게임 Phase 6 Gate: `NOT_EVALUATED`
- Phase 9 Overlay Gate: `NOT_EVALUATED`

이 도구는 저장소 소유 합성 문장 103개를 사용한다. 앞의 서로 다른 3문장은 warm-up이고,
이후 서로 다른 100문장은 측정 표본이다. Qt 합성 창에 문장을 하나씩 그린 다음 UI thread가
아닌 worker에서 실제 Windows GDI Capture, 고정 ROI crop, PP-OCRv6 Tiny, Rosetta plain
stream, 최종 검증과 메모리 `benchmark_commit`을 순서대로 실행한다.

`benchmark_preview`와 `benchmark_commit`은 성능 계측용 메모리 sink다. 게임 위에 표시되는
Phase 9 Overlay가 아니므로 이 결과로 Overlay 지연이나 실제 게임 성능을 주장하지 않는다.

## 실행 전 동결

실행 전 다음 순서를 지킨다.

1. Phase 6 runner, 평가기와 benchmark 도구를 먼저 커밋한다.
2. `OR-E-0005`의 정확한 fixture/model/server/implementation SHA-256, 기준 commit,
   실행 명령과 environment 출력 경로를 채운다.
3. 상태를 `FROZEN`, evidence class를 `PREREGISTERED_EXPERIMENT`,
   `manifest_frozen=true`로 변경하고 `docs/openresearch/index.json` hash를 갱신한다.
4. OPENRESEARCH 검증을 통과한 동결 manifest를 별도 커밋한다.
5. 그 뒤에만 benchmark를 실행한다. 동결 뒤 조건 변경은 기존 파일을 고치지 않고 새 실험이
   이전 실험을 `supersedes`하도록 한다.

manifest는 구현 commit `3425e3edb0f21b1b4c749def55cec58d0ff4d713`와
`run-20260822-001`의 명령·hash·environment 경로에 사전 동결한 뒤 실행했다. 도구는 동결
상태나 hash가 다르면 model 요청과 evidence 쓰기 전에 fail-closed한다. 봉인된 이 run은
수정하거나 같은 경로에 다시 실행하지 않는다.

## 서버 전제 조건

WSL의 Rosetta 서버는 프로젝트 [README](../README.md)의 고정 명령으로 별도 실행한다.
기준 장치에서는 `CUDA_VISIBLE_DEVICES=1`이 물리 RTX 3060을 선택해야 한다. 다음 조건을 모두
확인한다.

- `/health`가 `{"status":"ok"}`를 반환한다.
- `/v1/models`에 `game-translator-rosetta-4b`가 있다.
- `/props`를 읽을 수 있다.
- manifest와 명령행의 Rosetta GGUF 및 llama-server SHA-256가 같다.
- Rosetta GGUF SHA-256는 `6251a405bfdd44abe3f4be07a78d6e38860fa29089b71c485a5ce9cf4509bb14`다.
- llama-server SHA-256는 `8dde7d26da74334a28d0b449d841af0d3789dd392c38ca003a074a0ef7f5fc48`,
  version은 `e3546c7`이다.
- 서버 옵션, llama.cpp version, Windows build, GPU/driver, Python/package version을
  `environment.json`에 남긴다.

도구는 서버를 시작하거나 종료하지 않는다.

## 고정 실행 형태

아래 한 줄이 manifest에 동결해 사용한 정확한 명령이다.

```powershell
.\.venv\Scripts\python.exe .\tools\benchmark_phase6_pipeline.py --manifest .\docs\openresearch\experiments\OR-E-0005\manifest.json --fixture .\tests\fixtures\dialogues.json --background .\tests\assets\synthetic_dialogue_background.png --output-dir .\docs\openresearch\evidence\OR-E-0005\run-20260822-001 --endpoint http://127.0.0.1:18080/v1/chat/completions --model game-translator-rosetta-4b --device cpu --timeout-seconds 60 --model-sha256 6251a405bfdd44abe3f4be07a78d6e38860fa29089b71c485a5ce9cf4509bb14 --server-sha256 8dde7d26da74334a28d0b449d841af0d3789dd392c38ca003a074a0ef7f5fc48 --server-version e3546c7
```

봉인된 환경 출력은
`docs/openresearch/evidence/OR-E-0005/run-20260822-001/environment.json`이다.

## 봉인 결과

측정 100건 모두 end-to-end 분포에 남았다. 98건은 OCR exact와 유효 benchmark commit에
성공했고 2건은 `OCR_MISMATCH`로 commit하지 않았다. invalid commit은 0건이다.

| 지표 | 결과 |
|---|---:|
| Capture→benchmark commit nearest-rank P50 | 687.089 ms |
| Capture→benchmark commit nearest-rank P95 | 777.9584 ms |
| Capture→benchmark commit maximum | 893.2029 ms |
| Capture P95 | 10.829 ms |
| Preprocess+OCR P95 | 368.29440000000005 ms |
| First token P95 | 159.113 ms |
| Stage 1 AI P95 | 398.0205 ms |
| OCR exact / valid commit | 98 / 100 |

따라서 등록한 합성 700 ms P95 가설은 `REFUTES`다. 이 판정은
`SYNTHETIC / NON_GATE`이며 실제 게임 Phase 6과 Phase 9 Overlay Gate는 모두
`NOT_EVALUATED`다. 893.2029 ms maximum은 관측값일 뿐, 실행 뒤 도입한 1000 ms hard tier의
사전 등록 PASS로 소급하지 않는다. 번역 의미 품질도 평가하지 않았다.

| 봉인 artifact | bytes | SHA-256 |
|---|---:|---|
| `raw-samples.json` | 75335 | `63913dc644f1e7369972c092f81d6a57fa5e67658573ae8cee0df97e45c86262` |
| `summary.json` | 3594 | `7f4bd48af7fbc8a3af898d398ba842d9cb7fb32b7c354c4f0f1e52087a4a2212` |
| `environment.json` | 2719 | `f4dfc333e4e2d99819dc7684ce20035707f42f0fd2ebec6da5a2f9a2f740ae00` |

환경 artifact에는 CPU, system RAM, OCR model-directory hash와 llama-server 전체 argument
vector가 없어 전체 성능 환경 계약을 충족했다는 주장은 하지 않는다.

## 생성물과 판정

도구는 존재하지 않는 run 디렉터리를 임시 sibling 디렉터리에서 완성한 뒤 한 번만 배치한다.

- `raw-samples.json`: case ID, source/output SHA-256, 상태, 구간별 시간, finish outcome
- `summary.json`: nearest-rank P50/P95/max, 누락 수, OCR exact와 valid commit 비율
- `environment.json`: 실행 환경, artifact 및 구현 hash, endpoint 사전 점검 metadata

OCR exact 비교는 실행 중 메모리에서만 수행하고 불일치는 `status/finish_outcome`으로 남긴다.
유효한 commit이 없으면 output SHA-256도 `null`이다. prompt, OCR 원문·hash, 번역문,
API key와 Authorization header는 저장하지 않는다. 실패와 timeout도
`total_stage1_ms` 분포와 완료율 분모에 남긴다. 실행 뒤 세 파일의 크기와 SHA-256를 manifest에
연결해 `SEALED`로 봉인했다. 합성 자료이므로 Phase Gate는 계속 `NOT_EVALUATED`다.
