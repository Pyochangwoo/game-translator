# Phase 0 Fixture 검증 보고서

- 검증일: 2026-08-18
- 판정: **구조 계약 통과 / 실제 게임 Coverage Gate 미통과**
- Canonical Fixture set SHA-256: `2b2586a0b373fc814b66324cc42fb77b8723615fae6806daad568bbc4df54042`

## 통과한 항목

- Draft 2020-12 strict JSON Schema 3종
- Schema, JSON parse, ID 고유성, 요구사항 ID 참조
- Stage 1 항목 308개와 최대 4개 경계, 상세·유사 표현 금지
- Stage 2의 Stage 1 `item_id` 전수 대응, 설명 1~2문장, 관련 표현 최대 2개와 관계 allowlist
- Screenshot 상대 경로, 이미지 decode·크기, SHA-256, 중복 ROI, 정규화·pixel ROI Client Area 범위 검사
- OCR line 정규화와 `normalized_text` 정합성, TEXT/negative tag 기대값 정합성
- Context 15쌍의 양방향 참조, expected/excluded 완전 분할, 역할·negative/control·reset event 계약
- 합성 번역 평가 104문장: 두 Profile × 네 Region Type 조합별 13문장
- 합성 Context 회귀 30사례: 15개 context/control 쌍

## 자료 성격

`dialogues.json`과 `context_cases.json`은 실제 게임 대사를 추출한 자료가 아니다. 파이프라인 및 평가 계약을 미리 고정하기 위해 독립 작성한 `SYNTHETIC_PRE_GATE_ONLY` 자료이며, 실제 게임 OCR·번역 품질 Gate의 통과 증거로 사용할 수 없다.

| 파일 | SHA-256 |
|---|---|
| `tests/fixtures/dialogues.json` | `7a11264ad5acc9f6b0e220c7e23b4ffac3f99de1aeb542d700a709d8c62bdf89` |
| `tests/fixtures/context_cases.json` | `fe8794dc36ba5f8338f294b54f96417036294ed4a6a3b4769c67003706af4fb4` |
| `tests/fixtures/screenshots/manifest.json` | `9f001fd8703ed9e851e7135dd38bab3ca98e526370e702d1c69d1f0d5f1bdc94` |

## 남은 Phase 0 실제 Game Fixture Gate

현재 screenshot manifest에는 실제 이미지가 0개다. 따라서 다음 항목은 아직 통과하지 않았다.

- Pokémon Insurgence의 DIALOGUE, CHOICE, BATTLE, DESCRIPTION
- Pokémon Xenoverse의 DIALOGUE, CHOICE, BATTLE, DESCRIPTION
- LOW_CONTRAST, OUTLINED_TEXT, SMALL_TEXT, NO_TEXT, BLACK_FRAME
- 각 이미지의 game build, client size, DPI, ROI, OCR 정답, 출처, 사용 범위, SHA-256
- 실제 TEXT Region에 연결된 서로 다른 번역 정답 문장 100개 이상과 Rubric 검토

위 자료가 확보될 때까지 Phase 0은 `진행 중`이며 Phase 1로 정식 승격하지 않는다.

Phase 0은 실제 게임 Ground Truth와 평가 계약을 동결하는 단계다. 이 자료에 OCR을 실행해 normalized exact match 95%를 판정하는 작업은 Phase 4, 구조화 출력과 번역 품질을 측정하는 작업은 Phase 5 이후에 수행한다.
