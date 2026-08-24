# Phase 5 Structured Streaming PoC 검증 보고서

- 실행일: 2026-08-18
- 분류: `SYNTHETIC_NON_GATE` + `ACTUAL_MODEL_SYNTHETIC_CORPUS_STRUCTURED_OUTPUT_EVIDENCE`
- 실제 모델 추론: `true` (별도 합성 corpus 100문장 구조 평가)
- 정식 Phase 5 Gate: `NOT_EVALUATED`

## 구현 범위

- localhost 전용 `llama-server` 실행·health·종료 lifecycle
- OpenAI-compatible `/v1/chat/completions`의 `stream=true` SSE client
- Stage 1/2 strict JSON Schema와 duplicate key·NaN·extra field 거부 Pydantic codec
- request/capture/session/region/sentence/item correlation과 app-owned Region/item ID
- 모델 message에는 원문·최소 문맥·학습 조건만 일반 텍스트로 전달하고 입력 JSON과 앱 내부
  식별자는 제외
- Stage 1 wire JSON에서는 `region_id`를 제거하고 정확한 결과 수를 확인한 뒤 앱 correlation
  순서로 원래 ID를 재결합
- 도착 chunk 임시 preview, 완성 JSON parse → schema → business validation
- 첫 실패 뒤 정확히 한 번 repair, 두 번째 실패 fail-closed
- 취소·stale Stage 1 전폐기, 늦지만 유효한 Stage 2의 DB-only commit
- 응답 헤더·본문 대기 중 취소와 wrapper 종료 시 요청별 socket/response 즉시 정리
- 취소·stale 판정과 commit의 원자 guard, DB-first 부분 실패의 명시적 상태 처리
- 요청·응답·오류에서 prompt, 원문, Authorization 비밀을 오류 문자열에 노출하지 않는 경계

구현은 llama.cpp의 공식 Windows 실행, `/health`의 503 loading/200 ready, chat completion의
SSE streaming과 schema-constrained `response_format` 계약을 기준으로 했다.

- <https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md>
- <https://github.com/ggml-org/llama.cpp/blob/master/scripts/server-test-structured.py>

## 실제 loopback transport smoke

테스트 중 `127.0.0.1`의 임시 HTTP 서버를 실제로 열어 SSE 두 조각과 `[DONE]`을 전송했다.
클라이언트는 조각을 도착 순서대로 수신했고 요청 본문의 `stream=true`, `n=1`, strict
`json_schema`를 확인했다. 앱 correlation은 HTTP header/body에 보내지 않고 수신 delta에
로컬로만 결합했다. 이 테스트는 실제 네트워크 transport와 조립 경로만 검증하며 LLM
추론·번역 품질 증거는 아니다.

## 104문장 합성 replay

동결된 `tests/fixtures/dialogues.json` 104건의 Stage 1/2 gold 구조를 실제 codec, business
validation, stream coordinator와 in-memory Overlay/DB sink에 통과시켰다.

| 경로 | Stage 1 | Stage 2 |
|---|---:|---:|
| 정상 first-pass commit | 104/104 | 104/104 |
| malformed first response → 1회 repair commit | 104/104 | 104/104 |
| malformed 2회 → 최종 INVALID | 104/104 | 104/104 |

- 최종 INVALID의 Overlay commit: `0`
- 최종 INVALID의 DB commit: `0`
- 실제 모델 호출: `0`
- 번역 Rubric 평가: `NOT_EVALUATED`
- first-token/번역 완료 지연: `NOT_EVALUATED`

원시 aggregate와 fixture/schema/implementation hash는
`docs/evidence/phase5-structured-synthetic-report.json`에 보존했다. 보고서 SHA-256은
`015b2d9add98ff95bf521d5afca24123c145afd1e37cf30424b9252d7705800b`이다.

## 100문장 실제 EEVE 합성 corpus 구조 평가

외부 관리 WSL `llama-server`의 `game-translator-eeve-10.8b` alias를 대상으로 서로 다른
합성 문장 100개를 실제 `stream=true`, `n=1` Stage 1/2 요청으로 실행했다. 각 단계는 최종
Pydantic codec과 business validation을 통과해야만 commit했고 첫 실패 뒤 repair는 최대 한
번만 허용했다.

| 결과 | Stage 1 | Stage 2 | 전체 case |
|---|---:|---:|---:|
| first-pass 성공 | 100/100 | 98/100 | 98/100 |
| repair 성공 | 0/100 | 2/100 | 2/100 |
| 최대 1회 repair 뒤 누적 성공 | 100/100 | 100/100 | 100/100 |
| 최종 INVALID | 0 | 0 | 0 |

- 최종 실패 응답의 Overlay commit: `0`
- 최종 실패 응답의 DB commit: `0`
- 전체 실행 시간: `947.783초`
- 합성 corpus 구조 임계치: `PASS` (first-pass `98%`, repair 후 `100%`)
- 정식 Phase 5 Gate: `NOT_EVALUATED`

| 지연 | Stage 1 p50 / p95 / max | Stage 2 p50 / p95 / max |
|---|---:|---:|
| first delta | 191.171 / 436.998 / 502.024 ms | 197.379 / 236.307 / 325.335 ms |
| 단계 전체 | 4,875.460 / 5,780.522 / 6,075.008 ms | 4,324.429 / 6,176.256 / 12,948.674 ms |

모델 message에는 입력 JSON이나 app-owned ID를 넣지 않고 원문·최소 문맥·조건을 일반
텍스트로만 전달했다. Stage 1의 `region_id`는 wire schema에서 제거하고 검증 후 correlation
순서로 앱이 재결합했다. llama grammar가 `maxLength`를 HTTP 400으로 거부하므로 전송
schema에서만 이를 제거했으며 최종 codec 길이 제한과 business validation은 유지했다.

증거에는 원시 prompt, 응답, 원문, 번역문, 의미, 설명을 저장하지 않았다. 케이스별로는
case ID, 상태, 시도 수, first-delta/전체 지연만 남겼다. 전체 증거는
`docs/evidence/phase5-eeve-actual-synthetic-report.json`에 있으며 SHA-256은
`c65c72bce8913672248093bf6014275cdf8f8e88055ca04154fad155077a1997`이다.
이 파일의 `implementation_files`는 EEVE 평가를 실행한 당시 코드 snapshot의 hash이며,
Rosetta plain 전환 뒤의 현재 작업 트리 hash와 일치한다는 주장이 아니다. 실제 100회 추론과
결합된 역사 증거를 보존하기 위해 해당 JSON과 내부 hash는 재작성하지 않는다.

이 평가는 실제 EEVE 추론과 구조 출력 안정성 증거지만 다음 품질은 평가하지 않았다.

- 문장이 실제 게임 capture가 아닌 합성 corpus이므로 actual-game fixture 대표성
- fixture가 미리 지정한 후보 item ID·kind·surface를 사용하므로 item-selection 품질
- Stage 2 `related_items`를 빈 배열로 제한했으므로 관련 표현 생성·품질
- 번역 의미 품질과 두 평가자 Rubric

GGUF와 `llama-server` 경로·크기·SHA-256·실행 옵션은 운영자 제공 metadata로 증거에
보존했으며 evaluator가 WSL 파일을 다시 읽어 독립 검증한 값은 아니다.

## 남은 정식 Gate

WSL의 외부 관리 llama-server와 EEVE GGUF를 이용한 합성 corpus 구조 실측은 완료했다.
다만 아래 항목을 판정하지 않으므로 실제 게임·번역 품질 Gate와 별도로 구분한다.

- llama.cpp 실행 파일·EEVE GGUF SHA-256의 evaluator 독립 재검증
- 실제 모델 cold load, `/health`, warm-up 3회
- 서로 다른 실제 게임 capture 문장 100개 이상의 대표성 있는 fixture
- 실제 게임 fixture에서 Stage 1/2 구조 성공률·최종 실패율 재검증
- 실제 UI/runtime에서 잘못된 응답 commit 0건과 stale 오반영 0건 재검증
- 두 평가자의 번역 Rubric 합격률 90% 이상, 중대 오역 0건

따라서 Phase 5의 구조화 streaming 기반과 실제 EEVE의 합성 corpus 구조 임계치는
검증됐지만 실제 게임 번역 품질·성능 Gate를 통과한 것으로 표시하지 않는다.
