# 고정 테스트 자료

이 디렉터리는 Phase 0에서 동결하는 OCR·번역·문맥 평가 계약이다.

- `dialogues.json`: 실제 게임 문장을 사칭하지 않는 합성 사전 Gate 코퍼스
- `context_cases.json`: 문맥 포함/제외를 쌍으로 비교하는 합성 회귀 자료
- `screenshots/manifest.json`: 실제 게임 화면, ROI, OCR 정답, 출처, hash 목록
- `schemas/`: 위 JSON 파일의 Draft 2020-12 strict schema
- `fixture-set.sha256`: JSON 의미 내용 기준 canonical fixture/schema 고정 해시

합성 코퍼스는 파이프라인 계약과 회귀 테스트를 먼저 고정하기 위한 자료다. 실제 게임 OCR 정확도나 최종 번역 품질 Gate를 대신하지 않는다.

실제 게임 스크린샷은 라이선스와 사용 범위를 확인한 뒤 `screenshots/`에 추가한다. 각 파일은 `screenshots/manifest.json`의 SHA-256, client size, DPI, 정규화 ROI, OCR 정답과 일치해야 한다. 이미지 경로는 이 fixture 디렉터리 안의 상대 경로만 허용한다.

`expected_ocr.normalized_text`는 다음 고정 규칙으로 `lines`에서 계산한 값과 정확히 같아야 한다.

1. 각 line 앞뒤 공백을 제거하고 빈 line을 제외한다.
2. Unicode NFKC 정규화를 적용한다.
3. line을 공백 하나로 연결하고 연속 공백을 하나로 줄인다.
4. `, . ; : ! ?` 앞의 공백을 제거한다.

Stage 1/2 항목의 표면형 필드명은 모두 `surface_text`로 고정한다. Stage 2는 모든 Stage 1 `item_id`에 정확히 하나의 `details`를 제공하며, `details[].explanation`은 1~2문장, `related_items[].difference`는 한 문장이어야 한다. 과거 alias 필드는 허용하지 않는다.

Phase 0 Gate에는 두 대상 게임 각각의 DIALOGUE, CHOICE, BATTLE, DESCRIPTION과 저대비·외곽선·작은 글씨·텍스트 없음·검은 화면 사례가 필요하다. 번역 평가는 실제 TEXT Region에 연결된 서로 다른 문장 100개 이상으로 동결한다. Phase 0에서는 정답 자료와 평가 Rubric을 준비하며, OCR 95% 실행 판정은 Phase 4에서 수행한다.

구조 검증:

```powershell
.\.venv\Scripts\python.exe -m game_translator.fixtures.validation tests/fixtures --requirements docs/requirements-v2.0.md
```

실제 Phase 0 coverage까지 강제할 때는 위 명령 끝에 `--require-gate`를 붙인다. 외부 실제 게임 fixture가 아직 없으면 구조 검증은 통과하고 coverage Gate는 실패해야 정상이다.

Fixture 또는 schema를 의도적으로 바꿀 때는 전체 검증과 독립 감사를 통과한 뒤 `fixture-set.sha256`과 검증 보고서의 해시를 함께 갱신한다. 줄바꿈·들여쓰기·key 순서는 canonical 해시에 영향을 주지 않으며, 중복 JSON key는 금지한다.
