# 게임별 용어집 계약

이 문서는 게임별 고유명사와 용어를 Rosetta 빠른 번역에 적용하는 최소 계약을 정의한다.
Phase 15 Generic 구현은 Profile별 영속화·CRUD·review-first CSV import/export와 활성 runtime
snapshot 교체까지 연결한다. 실제 게임 품질과 지연 Gate는 별도다.

## 목표와 비목표

- 한 Game Profile은 한 시점에 하나의 versioned Glossary snapshot을 사용한다.
- 빠른 번역은 전체 용어집이 아니라 현재 원문에서 실제로 일치한 항목만 모델에 전달한다.
- `user` message는 OCR 원문 한 문장과 정확히 같게 유지한다.
- 선택된 `source -> target` 쌍은 기존 고정 번역 규칙 뒤의 `system` message 데이터로만 붙인다.
- entry ID, Profile ID, Glossary ID/version, notes와 앱 correlation은 모델에 보내지 않는다.
- fuzzy search, stemming, 모델 기반 용어 선택은 MVP 범위가 아니다. DB/UI와 CSV import/export는
  Phase 15에서 review-first workflow로 연결한다.

## 불변 모델

`GlossaryEntry`는 번역에 사용되는 승인·활성 항목의 `entry_id`, `source`, `target`, `entry_type`,
`case_sensitive`, `priority`를 갖는다. `GlossarySnapshot`은 `glossary_id`, `profile_id`, 단조 증가 `version`, 정규화 규칙
버전과 entry tuple을 갖는다. Snapshot은 요청 중 변경하지 않고 Profile 전환이나 용어집
수정이 완료된 경계에서 원자적으로 교체한다.

초기 entry type은 fixture와 같은 `PROPER_NOUN`, `CHARACTER`, `LOCATION`, `ITEM`, `MOVE`,
`TERM`, `OTHER`다. 같은 snapshot에서 NFKC·공백 정규화·casefold한 `source`가 중복되면
모호한 target 선택을 막기 위해 거부한다.

## 정규화와 선택

1. 원문과 entry source를 Unicode NFKC로 정규화한다.
2. 연속 whitespace는 공백 하나로 축약한다.
3. `case_sensitive=false` entry는 casefold 비교하고, true entry는 원래 대소문자를 보존한다.
4. 영숫자·underscore 내부의 substring은 일치로 보지 않는다. 예를 들어 `cat`은
   `Caterpie`와 일치하지 않지만 `Mara`는 `Mara's`에서 일치한다.
5. 겹치는 후보는 더 긴 phrase, 높은 priority, 안정적인 entry ID 순으로 선택한다.
6. 선택된 서로 다른 항목은 원문에서 처음 등장한 위치 순으로 렌더링한다.
7. 빠른 번역의 기본 상한은 8항목과 렌더링된 glossary block 1,024자다. 상한 때문에
   제외된 후보가 있으면 selection을 `truncated=true`로 표시한다.

복수형, OCR 변형, 약어와 악센트 누락은 fuzzy 규칙으로 추측하지 않고 명시적인 alias
entry로 관리한다.

## Prompt와 안전 경계

일치가 없으면 현재 Rosetta SYSTEM/USER 요청과 byte-for-byte 같은 message 내용을 만든다.
일치가 있으면 고정 SYSTEM prefix 뒤에 다음 형식의 짧은 block만 붙인다.

```text
Use these game-specific terms when they occur:
- Super Potion -> 고급 상처약
- Mara -> 마라
```

source/target에는 개행, 제어 문자, Rosetta/chat template token(`<bos>`, `<pad>`, `<unk>`,
`<start_of_turn>`, `<end_of_turn>` 포함), `->` delimiter와 Markdown bullet/header/quote/fence
line prefix를 허용하지 않는다. 이전 지시 무시, 지시 준수, 결과 형식 강제처럼 용어가 아니라
prompt 명령으로 해석될 수 있는 제한된 instruction prefix도 거부한다. 단독 기술명 `Return`,
`Follow Me`처럼 명령문 패턴이 아닌 실제 용어는 허용한다. `notes`와 외부에서 가져온 설명은
빠른 prompt에 넣지 않는다. Import 자료는 사용자가 검토한 로컬 데이터만 활성화하며,
재배포 권리가 확인되지 않은 게임 파생 용어집은 `LOCAL_ONLY`로 취급한다.

Glossary selection fingerprint는 선택 entry의 안정적인 canonical representation과
snapshot version에서 SHA-256으로 계산한다. 후속 cache key는 Profile, 원문, Context,
Provider/model, generation options, prompt/schema version, Glossary ID/version,
normalization version과 selection fingerprint를 포함해야 한다.
이 provenance는 앱 내부 `ChatCompletionRequest` metadata에 유지하되 OpenAI-compatible HTTP
header/body와 모델 message에는 직렬화하지 않는다. 일치 항목이 0개여도 snapshot provenance는
요청 기록과 향후 cache key에 남아 version 간 결과가 섞이지 않게 한다.

## 품질·성능 검증

OPENRESEARCH 질문 `OR-Q-0003`에서 같은 고정 문장 집합으로 glossary 0/1/4/8항목을 비교한다.
각 조건은 warm-up과 100개 이상의 cache-miss 표본을 사용하고 다음을 함께 기록한다.

- 선택기 실행 시간과 선택/절단 수
- prompt token 수, 첫 유효 chunk, 최종 번역 완료 시간
- 생성 token, `finish_reason`, invalid/timeout
- 고유명사·용어 준수와 전체 번역 Rubric
- 모델 message에 미일치 entry, notes, 내부 ID가 없는지

합성 용어집 결과는 `NON_GATE / NOT_EVALUATED`다. 실제 게임 용어집과 실제 게임 번역
정답을 두 명이 독립 평가하기 전에는 품질 Gate를 통과했다고 표시하지 않는다.

## 단계별 영속화

Profile 영속화 시 `glossaries.game_profile_id`를 유일한 소유 관계로 사용하고
`game_profiles.glossary_id`와의 양방향 소유 중복을 제거한다. `glossary_entries`에는
`normalized_source`, `case_sensitive`, `priority`, `enabled`와 timestamp를 추가하고,
add/update/delete/import transaction마다 Glossary version을 정확히 한 번 증가시킨다.
활성 Profile은 worker에서 snapshot을 로드해 메모리에 보관하고 번역 요청마다 DB를 읽지 않는다.

CSV import는 `source,target,entry_type,case_sensitive,priority,notes` header를 사용한다. parse와 전체 행
domain validation이 끝난 preview는 아직 DB를 변경하지 않으며, 적용 시 모든 행을 `PENDING`/disabled,
`LOCAL_ONLY`로 한 transaction에 저장한다. 사용자가 승인한 행만 snapshot에 들어간다. export는 같은 header와
review/distribution 상태를 포함하고 UTF-8 BOM 없이 작성한다.

두 대상 게임의 실제 초기 항목은 캡처/스크립트/공식 표기를 통해 출처와 target을 검증한 뒤
별도 `LOCAL_ONLY` 자료로 작성한다. 현재 합성 corpus의 `glossary`가 모두 비어 있으므로
추측한 Pokémon 용어를 production 기본값으로 넣지 않는다.
