# 성능 측정 계약

## 기준 환경

- Windows 11 x64
- 기준 GPU: NVIDIA RTX 3060 12GB
- Python 3.11
- 대상 게임: Pokémon Insurgence, Pokémon Xenoverse
- 창 모드, 실제 client area 크기와 DPI를 결과에 기록
- PaddleOCR, 모델, GGUF, llama.cpp, driver, prompt/schema/fixture 버전과 hash를 함께 기록

각 결과 파일은 최소한 다음 환경 값을 포함한다.

- Windows edition/build, CPU, system RAM, GPU 이름, VRAM, NVIDIA driver
- Python, PaddleOCR, OpenCV, CUDA/cuDNN(사용 시), llama.cpp commit/version
- OCR model directory hash, GGUF SHA-256, llama-server 전체 실행 옵션
- 게임 ID/version, client area 너비·높이, DPI, Profile/fixture/schema hash
- melonDS 경로는 emulator version/commit, DS/DSi mode, JIT off/GDB on/BreakOnStartup false,
  CPU/port/timeout, required expected 4-byte Game Code, Region address/pointer offsets/max bytes,
  decoder/terminator와 fallback 여부

## 측정 규칙

- `time.perf_counter_ns()`의 단조 시계를 사용한다.
- Cold model load와 warm request latency를 분리한다.
- Warm은 OCR과 AI provider가 Ready이고 동일 조건의 성공한 warm-up 3회를 완료한 상태다.
- warm-up 3회와 cold start 표본은 Warm Gate의 percentile에서 제외하되 별도 결과에 남긴다.
- Cache hit/miss를 분리하며 실패와 timeout을 표본에서 임의 제외하지 않는다.
- P95는 조건별 100개 이상의 고정 cache-miss 문장 표본으로 nearest-rank 방식 계산한다.
- 실패·timeout은 해당 조건의 Gate 실패로 계산하고 원문과 오류 분류를 raw 결과에 남긴다.
- LLM 결과에는 `temperature`, 출력 token 상한 필드와 값, `finish_reason`, 생성 token 수를 남긴다.
  길이 상한으로 끝난 응답은 plain validation 성공 표본으로 집계하지 않는다.
- Multi-region 조건은 Default 1개와 Additional 2개, 총 3개 Enabled Region으로 고정한다.
- raw JSON/CSV 결과를 보존하고 aggregate만으로 원본을 대체하지 않는다.

## 구간

`hotkey_ms`, `capture_ms`, `preprocess_ms`, `ocr_ms`, `context_build_ms`, `queue_wait_ms`, `prompt_eval_ms`, `stage1_first_token_ms`, `stage1_first_preview_ms`, `stage1_ai_ms`, `stage2_ai_ms`, `validation_ms`, `overlay_ms`, `total_stage1_ms`, `generated_tokens`, `tokens_per_second`, `vram_used_mb`, `cache_hit`

Phase 12A 구현 단위는 connection/identity/pointer/text read/decode를 합한 `melon_ds_ms`와
requested/resolved source kind, fallback 여부·reason을 기록한다. `OR-E-0006`을 freeze하기 전
instrumentation hardening에서 `text_source_connect_ms`, `text_source_identity_ms`,
`text_source_read_ms`, `text_source_decode_ms`로 분리한다. OCR lane과 Text Source lane의
percentile을 합산하거나 더 빠른 쪽만 선택해 보고하지 않는다.

`stage1_first_token_ms`는 provider의 첫 유효 stream chunk 도착까지, `stage1_first_preview_ms`는 request correlation을 통과한 첫 임시 번역 미리보기까지 측정한다. 전체 Stage 1 Gate는 plain 번역문 최종 검증과 정식 Overlay 반영이 끝난 `total_stage1_ms`를 기준으로 유지한다. 구조화 학습 추출 시간은 번역 표시를 막지 않도록 별도로 측정한다.

Phase 6 Generic 통합은 `capture_ms`, `crop_ms`, `preprocess_ms`, `ocr_ms`, `model_load_ms`,
`glossary_ms`, `stage1_first_token_ms`, `stage1_first_preview_ms`, `stage1_ai_ms`,
`validation_ms`, `total_stage1_ms`를 한 monotonic request timeline에 기록한다. Main Window 안의
임시 결과 label은 Phase 9 Overlay가 아니므로 합성 benchmark에서는 `benchmark_preview`와
`benchmark_commit`으로 구분하며 정식 Overlay latency를 주장하지 않는다.

## Gate

| 항목 | 목표 |
|---|---:|
| Hotkey 처리 | ≤ 20ms |
| Capture | ≤ 70ms |
| Preprocess + OCR | P95 ≤ 350ms |
| Cache hit 표시 | P95 ≤ 500ms |
| Default Region Stage 1 이상적 목표 | P95 ≤ 700ms |
| Default Region Stage 1 hard maximum | 개별 요청 max ≤ 1,000ms |
| Multi-region Stage 1 | P95 ≤ 4,000ms |
| Overlay update | ≤ 50ms |
| Stage 2 | 새 Stage 1 비차단 |

Phase 12A Text Source PoC는 hotkey/request마다 bounded read 한 번을 수행한다. `OR-E-0006`의
planned non-Gate 실행에서 dialogue exact decode, request latency, fallback과 emulator 영향부터
측정한다. 실제 ROM의 전체 Stage 1은 기존 P95 700ms 이상적 목표와
개별 1,000ms hard maximum을 그대로 적용하되 정식 raw evidence 전에는 `NOT_EVALUATED`다.

## Benchmark matrix

- Plain 빠른 번역: 문장-only, Region별 1요청
- Glossary: 선택 0 / 1 / 4 / 8항목, 미일치 전체 Glossary는 미전송
- Rosetta options: baseline 0.7/64, 출력 상한과 Provider 전용 sampler는 한 번에 한 변수만 변경
- 구조화 학습 보강 Context: 0 / 1 / 3문장
- 구조화 Stage 1 item budget: 2 / 4
- OCR: Small / Tiny, CPU / GPU
- Text Source: OCR baseline / melonDS ARM9 request read / Region이 요구하는 ARM7 request read / forced OCR fallback
- Region: single / default+additional fan-out
- Provider: local/local, fast/detail 분리
- Cache: miss / fast hit / fast+detail hit
- Scheduler: idle / Stage 2 실행 중 새 plain 번역

Gate 실패 시 원인을 구간별로 분리하고 Fast provider 또는 Stage provider 분리 결정을 문서화한다.

## 품질 Gate

### OCR

- 실제 게임 fixture의 `normalized_text`와 OCR 정규화 결과를 완전 일치로 비교한다.
- 전체 normalized exact match는 95% 이상이어야 하며 게임·Region Type별 수치도 함께 공개한다.
- 텍스트 없음과 검은 capture는 번역 요청을 만들지 않아야 하고 false positive는 0건이어야 한다.

### 번역·학습 항목

고정된 서로 다른 100문장 이상을 두 명이 독립 평가한다. 각 축은 0~2점이다.

1. 핵심 의미·부정·시제·지칭 대상 보존
2. 한국어 자연스러움
3. Context와 Glossary 준수
4. Stage 1 핵심 단어·표현 및 짧은 뜻의 적합성

문장별 합격은 8점 중 6점 이상이면서 1번 축이 1점 이상인 경우다. 전체 합격률은 90% 이상이어야 하고, fixture의 `forbidden_mistranslations`에 해당하는 중대 오역은 0건이어야 한다. 평가자 불일치는 제3 검토자가 확정하며 원점수와 판정을 보존한다.

### 구조화 출력

- Stage 1/2 각각 first-pass schema·business validation 성공률 95% 이상
- 최대 1회 repair 후 누적 성공률 99% 이상
- 유효하지 않은 결과의 Overlay·DB 반영 0건
- timeout을 포함한 최종 실패율 1% 이하
- 다른 sentence/request의 Stage 2가 현재 Overlay에 반영되는 stale 오염 0건

### Plain 빠른 번역

- Region별 요청의 user message는 원문 한 문장과 정확히 일치하고 `response_format`은 없어야 한다.
- Rosetta 기준 요청은 `stream=true`, `n=1`, `temperature=0.7`, `max_completion_tokens=64`를
  명시한다. 다른 샘플링 설정은 별도 조건으로 기록하고 품질 Rubric 없이 지연만으로 승격하지 않는다.
- Glossary 실험은 선택기 시간, prompt token, 첫 chunk, 최종 번역, 용어 준수율과 선택
  fingerprint를 함께 남긴다. 합성 Glossary 결과는 `NON_GATE / NOT_EVALUATED`다.
- 최종 번역문은 비어 있지 않음, 크기 상한, 한국어 포함, 원문 exact echo 아님,
  template token 미노출 검증과 정상 EOS 종료를 모두 통과해야 한다.
- invalid plain 번역의 Overlay·DB 반영은 0건이어야 한다.
