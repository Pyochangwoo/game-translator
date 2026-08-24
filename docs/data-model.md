# 데이터 모델 계약

모든 시각은 UTC로 저장하고 UI에서 현지 시간으로 표시한다. 식별자는 애플리케이션에서 생성한 UUID를 사용한다. SQLite는 `foreign_keys=ON`, WAL, 5초 busy timeout으로 연다.

## 설정과 Profile

### `games`

`id`, `name`, `created_at`

### `game_profiles`

`id`, `game_id`, `name`, `process_name`, `window_class`, `title_pattern`,
`default_region_id`, `created_at`, `updated_at`

- 활성 Profile에는 enabled Default Region이 정확히 하나 있어야 한다.
- Default Region은 additional target이 될 수 없다.
- Window matcher는 Profile이 직접 소유하며 Process/Class/Title 정규식을 모두 저장한다. Title은
  창 후보를 좁히는 우선 정보로 사용하고, 이미 선택한 창과 exact 후보가 없는 유일 재연결 후보의
  runtime identity는 Process/Class로 판정한다.
- 마지막으로 선택한 Profile ID는 `app_metadata.active_game_profile_id`에 저장한다. 앱 시작 시
  저장 Title exact 후보를 먼저 사용한다. exact가 없을 때 stable identity 후보가 정확히 하나면
  제목이 바뀌어도 자동 연결하고, 여러 개면 사용자 선택에 맡긴다.
- AI, Prompt, Context, Hotkey, Overlay의 추가 Profile 소유 설정은 각 기능 Phase의 migration에서
  연결한다. Glossary는 `glossaries.game_profile_id UNIQUE` 단방향만 사용한다.

### `ocr_regions`

`id`, `game_profile_id`, `display_order`, `name`, `type`, `normalized_x`, `normalized_y`,
`normalized_width`, `normalized_height`, `enabled`, `is_additional_target`, `ocr_model`,
`ocr_scale`, `ocr_grayscale`, `ocr_contrast`, `ocr_threshold`, `ocr_sharpen`,
`ocr_confidence_threshold`, `context_enabled`, `overlay_anchor`, `created_at`, `updated_at`

- 정규화 좌표는 0~1이며 사각형 전체가 Client Area 안에 있어야 한다.
- Phase 7은 Region마다 유효 OCR 설정을 직접 저장한다. 재사용 가능한 preprocess preset은
  실제 필요가 생길 때 후속 migration으로 분리한다.
- `default_region_id`는 같은 Profile의 Region만 가리키도록 복합 지연 FK와 domain aggregate
  검증을 함께 사용한다.

### `hotkey_bindings`

`id`, `game_profile_id NULL`, `region_id NULL`, `action`, `key`, `ctrl`, `alt`, `shift`, `win`, `enabled`

- `action`은 `TRANSLATE_DEFAULT`, `TRANSLATE_DEFAULT_AND_ADDITIONAL`,
  `TRANSLATE_ALL_ENABLED`, `OPEN_REGION_SELECTOR`, `RESET_CONTEXT`, `TOGGLE_OVERLAY`,
  `TOGGLE_OVERLAY_INTERACTION`, `SHOW_SHORTCUT_HELP`, `TRANSLATE_REGION` 중 하나다.
- `key`는 대문자 canonical symbolic key다. modifier만 있는 chord와 예약된 Windows chord는
  저장하지 않는다.
- Region action이 아닌 `(game_profile_id, action)`과 Region action의
  `(game_profile_id, action, region_id)`는 각각 unique다. SQLite NULL은 일반 unique로 전역
  중복을 막지 못하므로 global/profile partial unique index를 사용한다.
  `TRANSLATE_REGION`은 non-NULL Profile과 같은 Profile의 enabled Region을 요구하고, 다른 action은
  region_id를 갖지 않는다. `game_profile_id IS NULL`은 전역 기본이며 Profile row가 우선한다.
  disabled Profile row는 전역 binding을 되살리지 않고 명시적으로 가린다.
- DB 저장과 Windows 등록은 별도 경계다. 전체 effective registry의 중복·native 등록 성공을
  확인한 뒤 활성 registry를 교체하며 실패 시 DB와 native registry를 이전 상태로 되돌린다.

### `overlay_settings`

`id`, `game_profile_id`, `overlay_type`, `enabled`, `activation_mode`, `x`, `y`, `width`, `height`, `opacity`, `locked`

- `(game_profile_id, overlay_type)`은 unique다. 초기 `overlay_type`은 `TRANSLATION`이다.
- `activation_mode`는 `HIDDEN`, `VISIBLE`, `INTERACTIVE`, `EDITING`, `DISABLED` 중 하나다.
- x/y/width/height는 게임 Client 기준 0~1 정규화 좌표이며 사각형 전체가 Client 안에 있어야
  한다. opacity는 0.1~1.0이다. `VISIBLE`은 click-through/no-activate,
  `INTERACTIVE`/`EDITING`만 포인터 입력을 받는다.

### `context_settings`

`id`, `game_profile_id`, `enabled`, `previous_sentence_count`, `token_budget`, `include_previous_translation`, `inactivity_reset_minutes`

- `game_profile_id`는 unique다. previous_sentence_count는 0~10(기본 3), token_budget은
  1~1200(기본 700), inactivity_reset_minutes는 0(사용 안 함) 또는 1~1440이다.
- Context entry 자체는 Phase 11에서 메모리 session buffer로 유지한다. 문장/Session의 영속화는
  Phase 13에서 추가하며, Phase 11 설정만 Profile과 함께 저장한다.

### `profile_text_sources`

`game_profile_id PK/FK`, `kind`, `arm9_port`, `arm7_port`, `timeout_ms`,
`expected_game_identity`, `created_at`, `updated_at`

- migration `0007` 계약이다. `game_profile_id`는 `game_profiles`를 `ON DELETE CASCADE`로 참조하고,
  `kind`는 Phase 12A에서 `MELONDS_GDB`다. row가 없으면 Profile source는 `SCREEN_OCR`이며 별도 OCR
  row를 만들지 않는다.
- port는 각각 1~65535이고 서로 달라야 하며 기본값은 ARM9 3333/ARM7 3334다. `timeout_ms`는
  10~5000이다. host는 저장하지 않고 infrastructure adapter가 `127.0.0.1`로 고정한다.
- `expected_game_identity`는 direct Region Profile에 필수인 `VARCHAR(4)`이며 exact
  `[A-Z0-9]{4}` NDS Game Code다. ROM title, ROM version, header CRC 또는 ROM hash를
  이 필드로 해석하지 않는다.

### `region_text_sources`

`region_id PK/FK`, `kind`, `cpu`, `address`, `pointer_offsets`, `max_bytes`, `decoder_id`,
`terminator`, `fallback_to_ocr`, `created_at`, `updated_at`

- `region_id`는 `ocr_regions`를 `ON DELETE CASCADE`로 참조하고 `kind`는 `MELONDS_GDB`, `cpu`는
  `ARM9`/`ARM7`이다. row가 없는 Region은 `SCREEN_OCR`다.
- `address`는 `0x02000000..0x02FFFFFF`, `pointer_offsets`는 최대 깊이 4의 정수 배열을 canonical
  JSON `VARCHAR(128)`로 저장한다. `max_bytes`는 1~512다. pointer 계산은 overflow, null/out-of-range와
  최종 범위를 domain/application에서 다시 검증한다.
- `decoder_id`는 `ascii-nul`/`utf8-nul`/`utf16le-nul`, `terminator`는 1~8byte blob이다.
  임의 decoder/script는 저장하지 않는다. `fallback_to_ocr`은 memory read/game-code/decode 실패 때
  같은 Region의 기존 Capture/OCR를 사용할지 결정한다.

### `auto_translation_settings`

`game_profile_id PK/FK`, `enabled`, `poll_interval_ms`, `stability_ms`,
`max_ocr_interval_ms`, `created_at`, `updated_at`

- Phase 12B migration `0008` 계약이며 Profile 삭제 시 cascade한다. row가 없으면 자동 번역 OFF와
  기본값 100ms/250ms/350ms를 사용한다.
- `poll_interval_ms`는 100~1000, `stability_ms`는 150~2000,
  `max_ocr_interval_ms`는 250~5000이며 max OCR 간격은 poll 간격보다 작을 수 없다.
- 대사 문자열, 화면 fingerprint와 감지 이력은 세션 메모리에만 유지하고 DB에 저장하지 않는다.
- Profile aggregate save는 `profile_text_sources`와 모든 `region_text_sources`를 함께 원자 upsert/
  delete한다. Profile/Region 삭제 시 cascade하며 다른 Profile의 Region binding을 허용하지 않는다.
- ROM version/header CRC, mapping hash와 sentinel은 migration `0007` 또는 Phase 12A 구현 완료
  조건이 아니다. 도입하려면 별도 migration과 검증 계획을 먼저 작성한다.

## AI, Prompt, Glossary

### `ai_profiles`

`id`, `owner_game_profile_id`, `stage`, `name`, `provider`, `base_url`, `model`, `timeout_ms`, `max_new_tokens`, `temperature`,
`token_limit_field`, `credential_id`, `enabled`, `created_at`, `updated_at`

API key는 저장하지 않고 Windows Credential Manager의 별도 credential ID로 연결한다.
`max_new_tokens`는 애플리케이션의 Provider-neutral 상한이며 OpenAI 최신 Chat Completion에는
`max_completion_tokens`, 구형 호환 Provider에는 명시적으로 선택한 `max_tokens`로 직렬화한다.
Rosetta 빠른 번역 기본값은 `max_new_tokens=64`, `temperature=0.7`이다.
평문 HTTP endpoint는 loopback host에만 허용하고 원격 endpoint는 HTTPS를 사용한다.

### `prompt_profiles`

`id`, `owner_game_profile_id UNIQUE`, `name`, `version`, `stage1_custom_prompt`, `stage2_custom_prompt`, `created_at`, `updated_at`

Prompt 저장 transaction마다 `version`을 정확히 한 번 증가시킨다. cache에는 version과 실제 prompt text의
fingerprint를 함께 넣어 같은 version을 잘못 재사용하더라도 결과가 섞이지 않게 한다.

### `profile_translation_settings`

`game_profile_id PK`, `fast_ai_profile_id`, `detail_ai_profile_id`, `prompt_profile_id`, `created_at`, `updated_at`

Game Profile당 정확히 한 설정 binding을 사용한다. 세 참조 row는 해당 binding이 소유하고 Profile 삭제 시
cascade한다. migration 이전 Profile은 최초 로드 시 현재 비밀 없는 JSON AI 설정을 fast/detail 초기값으로
복사하되, 그 이후 runtime 번역은 DB snapshot을 기준으로 한다.

### `glossaries`

`id`, `game_profile_id UNIQUE`, `name`, `version`, `normalization_version`, `created_at`, `updated_at`

Profile당 활성 Glossary 하나를 소유하며 add/update/delete/import transaction마다 `version`을
정확히 한 번 증가시킨다. `game_profiles.glossary_id`와 양방향 소유 관계를 만들지 않는다.

### `glossary_entries`

`id`, `glossary_id`, `source`, `normalized_source`, `target`, `entry_type`, `case_sensitive`,
`priority`, `enabled`, `notes`, `review_status`, `distribution_scope`, `created_at`, `updated_at`

`(glossary_id, normalized_source)`는 unique다. 대소문자 정책이 다른 동일 source도 target
선택을 모호하게 만들 수 있으므로 같은 snapshot에 함께 두지 않는다. source/target은 prompt data로
사용되므로 개행·제어 문자·Provider template token·Glossary delimiter·prompt line syntax를
허용하지 않는다. 상세 선택·렌더링 계약은 [게임별 용어집 계약](glossary-design.md)을 따른다.
Import entry는 기본 `PENDING`/disabled이며 UI 검토에서 승인된 entry만 `APPROVED`/enabled로 전환한다.
게임 파생 자료의 기본 `distribution_scope`는 `LOCAL_ONLY`다.

## 실행과 번역

### `sessions`

`id`, `game_id`, `game_profile_id`, `started_at`, `ended_at`

- 생성 시 game/profile을 모두 요구한다. 학습 기록이 생긴 뒤 Profile을 사용자가 삭제하면 session의
  두 FK는 `SET NULL`로 전환해 기록을 보존하며, 설정 cascade가 학습 이력을 삭제하지 않게 한다.

### `translation_requests`

`id`, `session_id`, `capture_group_id`, `request_type`, `status`, `provider`, `model`, `context_hash`,
`prompt_version`, `schema_version`, `glossary_id`, `glossary_version`,
`glossary_normalization_version`, `glossary_selection_fingerprint`, `started_at`, `completed_at`,
`error_code`, `requested_text_source`, `resolved_text_source`, `text_source_fallback_used`

- Phase 13 `request_type`은 `FAST`, `STRUCTURED_STAGE_1`, `STRUCTURED_STAGE_2`다. fast request가
  sentence와 timing provenance를 소유하고 구조화 request는 같은 session/capture/sentence lineage를
  검증한 뒤 항목 또는 상세 transaction을 기록한다.
- `requested_text_source`/`resolved_text_source`는 `SCREEN_OCR`/`MELONDS_GDB`이며 fast request에만
  저장한다. `text_source_fallback_used`는 requested와 resolved가 달라진 OCR fallback을 뜻한다.

Phase 12A의 `AcquireRegionTextResult`가 운반한 requested/resolved/fallback provenance는 Phase 13
migration `0009`부터 `translation_requests`에 저장한다. 안전한 `error_type`은 실패 request의
`error_code`에만 허용하며 원문·raw guest bytes는 오류 row나 로그에 넣지 않는다.

### `sentences`

`id`, `translation_request_id`, `region_id`, `source_text`, `normalized_text`, `translation`, `sentence_hash`, `context_hash`, `created_at`

`region_id`는 Capture/Profile에서 이미 결정된 애플리케이션 소유 값이다. 빠른 번역은
Region별 한 요청으로 plain text 한 개만 받고, 검증 뒤 요청 correlation의 Region ID를
결합한다. 후속 구조화 Stage 1 LLM wire 출력에도 이 값을 포함하지 않는다. 모델은 요청된
Region 순서대로 결과 배열만 반환하며, 앱은 배열 길이를 정확히 검증한 다음 보관 중인
correlation의 Region ID를 위치별로 결합한다. LLM `messages`에도 이 ID나 입력 JSON 객체를
보내지 않는다.

## 학습 항목

### `learning_items`

공통 정체성만 저장한다.

`id`, `kind`, `normalized_text`, `created_at`, `updated_at`

- `(kind, normalized_text)`는 unique다. `normalized_text`는 NFKC, 연속 공백 축약, casefold를 적용한
  identity이며 문맥별 표면형과 뜻은 이 table에 저장하지 않는다.

### `sentence_learning_items`

문장별 표면형, 뜻과 설명을 저장해 `make it`처럼 문맥에 따라 달라지는 의미가 서로를 덮어쓰지 않게 한다.

`id`, `sentence_id`, `learning_item_id`, `surface_text`, `meaning_in_context`, `explanation_in_context`, `display_order`, `detail_status`

- 직접 추출 항목은 app correlation의 `item_id`를 row ID로 사용한다. Stage 1은 `PENDING`, Stage 2
  설명 완료는 `COMPLETE`, 관련 표현으로 발견한 문맥 row는 `RELATED`다. 같은 sentence에서
  learning item과 display order는 각각 unique다.

### `learning_item_relations`

`id`, `source_learning_item_id`, `related_learning_item_id`, `relation_type`, `meaning_in_context`, `difference`, `source_sentence_id`, `generated_by`, `created_at`

- MVP relation은 `NEAR_SYNONYM`, `ALTERNATIVE_EXPRESSION`만 허용한다.
- 한 source item의 한 sentence에 관련 항목은 최대 2개다.
- `generated_by`의 초기값은 `AI_STAGE_2`다.

### `learning_events`

`id`, `event_order`, `sentence_learning_item_id NULL`, `sentence_id NULL`, `event_type`, `created_at`

- `event_order`는 serial writer가 부여하는 양의 전역 단조 증가 정수이며 unique다. event는 item 또는
  sentence 중 정확히 하나를 대상으로 한다. 현재 체크 상태는 가장 큰 `event_order`의
  `MARKED_UNKNOWN`/`UNMARKED`로 계산한다.

초기 Event:

- `ENCOUNTERED`: 게임 원문에서 직접 발견
- `DISCOVERED_RELATED`: Stage 2가 관련 항목으로 추가 발견
- `MARKED_UNKNOWN`: 사용자가 모른다고 선택
- `UNMARKED`: 선택 해제
- `SENTENCE_DIFFICULT`: 문장 자체가 어려움
- `DETAIL_GENERATED`: 상세 설명 생성 완료

Event는 append-only로 기록하고 현재 상태는 Event 순서로 계산한다.

## Cache와 성능

### `translation_cache`

`id`, `cache_key`, `cache_kind`, `result_json`, `provider`, `model`, `prompt_version`,
`schema_version`, `glossary_id NULL`, `glossary_version NULL`, `created_at`, `last_used_at`, `hit_count`

- `cache_kind`는 `FAST`, `DETAIL_STAGE_1`, `DETAIL_STAGE_2`다. Fast와 Detail row는 독립적으로
  생성·조회하며 한쪽 miss가 다른 쪽 hit를 무효화하지 않는다.
- `result_json`은 strict app-owned cache schema다. Fast는 번역문만, Detail은 과거 correlation ID를
  제거한 순서 기반 의미 payload만 저장한다. 조회 시 현재 correlation ID를 재결합하고 validation한다.
- `cache_key`는 unique lowercase SHA-256이고 `hit_count >= 0`이다. cache hit의 `last_used_at`/`hit_count`
  갱신은 serial writer에서 수행한다.

Cache key는 Profile, source text, region type, context hash, provider, model, generation options,
prompt/glossary/schema version, Glossary normalization version과 선택 항목 fingerprint를 포함한다.
Context-independent Region만 명시적으로 context hash를 제외한다.

Phase 14 migration `0010`이 이 테이블을 추가한다. key algorithm/version은 payload가 아니라 canonical
key 입력에 포함해 algorithm 변경 시 기존 결과와 섞이지 않게 한다.

### `performance_metrics`

`id`, `translation_request_id`, `hotkey_ms`, `text_source_ms`, `capture_ms`, `crop_ms`, `preprocess_ms`, `ocr_ms`, `model_load_ms`, `glossary_ms`, `context_build_ms`, `queue_wait_ms`, `prompt_eval_ms`, `stage1_first_token_ms`, `stage1_first_preview_ms`, `generated_tokens`, `tokens_per_second`, `stage1_ai_ms`, `stage2_ai_ms`, `validation_ms`, `overlay_ms`, `total_stage1_ms`, `cache_hit`, `vram_used_mb`, `created_at`

Phase 13 migration `0009`는 direct read의 `text_source_ms`와 OCR `preprocess_ms`/`ocr_ms`를 별도
column으로 보존한다. 사용하지 않은 단계는 0으로 기록하며 둘을 하나의 OCR timing으로 합치지 않는다.

## Phase 17 Dashboard 조회 계약

- Dashboard는 새 저장 table을 만들지 않고 Phase 13~15의 학습·성능 row를 read model로
  투영한다. 각 조회는 UTC aware `start_utc <= created_at < end_utc` 반개구간을 사용한다.
- 날짜별 문장 수는 `sentences.created_at`, 세션 수는 그 문장을 소유한 distinct FAST
  `translation_requests.session_id`를 기준으로 한다. 어려운 문장은 `SENTENCE_DIFFICULT` event가
  존재하는 문장이며 선택한 날짜의 문장 목록 안에서 집계한다.
- 현재 unknown 상태는 각 `sentence_learning_items.id`별 가장 큰 `event_order`의 mark/unmark
  event로 계산한다. `RELATED` 문맥 row와 `DISCOVERED_RELATED` event는 직접 등장/사용자 unknown과
  구분해 표시한다.
- FAST 성능 평균/P95/cache 비율의 모집단은 선택 기간에 생성된 `performance_metrics` 중
  FAST request에 연결되고 `total_stage1_ms`가 존재하는 row다. 표본 수를 함께 표시하며 빈 표본은
  0ms 또는 0%가 아니라 “자료 없음”으로 표현한다.
- 세션/Profile 표시는 `sessions.game_profile_id`를 left join한다. 삭제로 FK가 NULL이거나 Profile
  row가 없으면 학습 row는 유지하고 UI label만 “삭제된 창 설정”으로 대체한다.
- 목록은 `created_at DESC, id DESC` 같은 안정적인 tie-breaker와 1~200 limit을 사용한다.
  Dashboard read는 명시적 SQLite read `BEGIN`과 단일 reader worker에서 실행하고 serial writer
  queue를 막지 않는다. 실행 중 요청 뒤에는 최신 날짜 요청 하나만 보존한다.

## 삭제 정책

- Profile 삭제는 사용자 확인 후 관련 설정을 cascade할 수 있다.
- Profile 예시 화면은 DB blob이 아니라 앱 data 디렉터리의
  `profile-previews/<profile-id>.png`에 저장하는 bounded thumbnail 파생 로컬 파일이다. PNG metadata의
  Profile `updated_at`이 현재 DB snapshot과 같은 파일만 표시한다. Profile 저장 worker가 원자 교체하고
  Profile 삭제 worker가 함께 제거하며, 다음 시작에는 canonical orphan을 best-effort로 정리한다. 파일이
  없거나 손상·크기 초과·revision 불일치여도 Profile DB snapshot은 유효하며 UI는 예시 없음으로 처리한다.
- 학습 기록이 있는 game/session/sentence/item은 자동 cascade 삭제하지 않는다.
- 전체 학습 데이터 삭제는 별도 명시적 작업이며 백업/내보내기 선택을 먼저 제공한다.
- DB migration은 Alembic만 사용하고 운영 시작 시 `upgrade head`를 실행한다.
