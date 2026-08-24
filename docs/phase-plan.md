# 단계별 구현 계획

각 Phase의 기반 구현은 변경 경로의 필수 테스트로 빠르게 진행한다. 앞선 Phase는 정식 Gate
검증 전까지 `구현됨/승격 대기`로 유지하며, 전체 회귀·실제 Windows·100건 이상 모델 평가와
장시간 검증은 통합 MVP가 모인 뒤의 정식 Gate 및 출시 전 단계에서 집중 수행한다.

## Phase 0 — 요구사항·Fixture·SLO 동결

- 본 문서군을 기준 요구사항으로 고정
- 두 게임의 Dialogue/Choice/Battle/Description 스크린샷과 OCR 정답 수집
- 번역 100문장, context 의존 문장, negative capture 사례 준비
- 완료: Fixture ID/참조/hash가 모두 유효하고 품질·성능 Gate에 TBD가 없음

## Phase 1 — Windows Python Foundation

- Python 3.11 `.venv`, PySide6, pywin32, OpenCV, Pydantic, SQLAlchemy, Alembic, httpx
- Main Window, Tray, 설정 저장, 회전·비밀 제거 로그, SQLite foundation
- Qt/ORM/Windows 경계 분리 및 비-Windows capability fallback
- 완료: import, unit, Qt offscreen, DB, 시작·종료 자원 해제 검증 통과

## Phase 2 — Game Window Detection PoC

- EnumWindows, PID/process/class/title, client rect, DPI와 screen 좌표
- 선택 UI, matcher, 이동/resize/minimize/exit/reconnect
- 완료: 대상 게임 두 개에서 정확한 HWND 연결과 재실행 자동 연결

## Phase 3 — Capture Provider PoC

- provider interface, client capture, region crop, preview, black-frame detection, latency
- 완료: 이동 후에도 정확한 crop, 단일 capture 70ms 목표
- Gate: 대상 게임에서 GDI가 실패하면 UI 확장 전에 WGC adapter 우선 구현

## Phase 4 — PP-OCRv6 PoC

- Small/Tiny, 전처리, line sort, normalize, confidence, batch benchmark
- 완료: frozen fixture normalized exact match ≥95%, P95 preprocess+OCR ≤350ms

## Phase 5 — Rosetta Plain Translation + Structured Learning Output PoC

- 앱 소유 llama-server lifecycle과 외부 관리 WSL endpoint를 분리하고, health/연결 진단,
  OpenAI-compatible streaming client, chunk 조립, plain 번역과 Stage 1/2 schema를 검증
- 기본 빠른 번역은 Rosetta에 고정 `system` 번역 규칙과 Region별 원문 한 문장 `user` message를 보내고
  `temperature=0.7`, `max_completion_tokens=64`, `stream=true`, `n=1`을 사용해
  `response_format` 없는 plain text stream으로 받는다. 앱이 정상 EOS로 끝난 최종 번역문을
  검증한 뒤 correlation/Region ID를 결합하며 길이 상한 종료는 fail-closed한다.
- 모델 message에는 원문·최소 문맥·학습 조건만 일반 텍스트로 보내며 입력 JSON과 앱 내부
  식별자는 제외한다. Stage 1 wire 결과에는 Region ID를 요구하지 않고 앱 correlation 순서로
  검증·재결합한다.
- Pydantic/business validation, one repair, 100문장 성공률
- 완료: plain 번역과 구조화 추출을 분리 측정하고, 구조화 first-pass ≥95%, repair 후 ≥99%,
  invalid UI/DB 반영 0건

## Phase 6 — 700ms 목표 / 1초 hard maximum 사전 Gate

- plain 번역은 문장-only, single Region, Small/Tiny, OCR CPU/GPU, llama 옵션, cache/provider 조합
- context 0/1/3과 item 2/4는 번역 표시를 막지 않는 구조화 학습 보강 matrix로 별도 측정
- 단일 Region runner는 capture/crop/preprocess/OCR/model-load/glossary/first-delta/AI/validation/
  total 시간을 분리하고, 앞 단계 실패 시 뒤 단계를 호출하지 않는다.
- 저장된 Profile이 없을 때만 임시 전체 Client ROI를 사용한다. 저장된 Profile이 있으면 Default
  Region의 ROI와 OCR 옵션을 사용하지만, Main Window 결과는 Phase 9 게임 Overlay가 아니다.
- app correlation을 통과한 stream은 임시 preview만 갱신하고 취소·stale·오류 시 제거하며,
  최종 검증과 live window 재확인 뒤에만 확정 결과를 표시한다.
- 완료: warm single default plain 번역의 개별 요청 max ≤1초. P95 ≤700ms는
  이상적 목표로 별도 판정하고, 미달 시 단계별 병목과 최적화 계획을 남김
- 실패 상태에서는 Dashboard로 진행하지 않음

## Phase 7 — Profile/Multi Region Editor

- CRUD, drag/resize, normalized 좌표, Default/Additional/Enabled, override, OCR test
- Profile이 Process/Class/Title matcher를 소유하고 마지막 선택 Profile은 DB metadata로 복원
- Generic 기반 구현 완료: 저장·삭제·복원, letterbox 좌표 보정, 영역별 OCR 시험과 저장된
  Default Region의 단일 번역 runner 연결. 실제 대상 게임 검증 전에는 Gate 통과로 승격하지 않음
- Phase 8 hotkey, Phase 9 실제 Overlay, Phase 15 Glossary 내용 편집은 저장 자리만 남기고 연기
- 완료: Dialogue default, Choice/Battle additional 상태가 재실행 후 정확히 복원

## Phase 8 — Custom Hotkey Manager

- 고정 action registry, 전역/Profile override, disabled mask, chord capture/enable UI
- Windows RegisterHotKey message adapter와 전체 registry 원자 교체·실패 rollback
- 완료: 변경 즉시 적용·복원, 충돌/등록 실패 안내
- Generic 구현 완료. 실제 게임 focus 유지·충돌/복원 반복 검증 전에는 Gate 통과로 승격하지 않는다.

## Phase 9 — Overlay Foundation

- 별도 Qt Tool window, frameless/topmost/no-activate/click-through, PlainText view model
- HIDDEN/VISIBLE/INTERACTIVE/EDITING/DISABLED, Client-relative geometry와 stale suppression
- 완료: 게임 focus 유지, 클릭 통과/체크/edit 전환, 100회 표시·숨김 오류 0
- Generic 구현 완료. Profile별 설정 복원과 임시/최종 카드, 창 geometry·DPI 변화의 늦은 결과
  폐기를 검증했으며 실제 게임 focus·100회 반복 검증 전에는 Gate 통과로 승격하지 않는다.

## Phase 10 — Region Selector/Shortcut Help

- 호출 시점 Enabled Region snapshot의 1~9 1회 번역, Shift Default, Ctrl Default+Additional
- Phase 8 effective registry를 그대로 보여 주는 동적 Shortcut Help
- 완료: 설정 창 없이 region action과 단축키 확인 가능
- Generic 구현 완료. 게임 포커스를 받지 않는 native 입력, 선택 시점 Profile/창/geometry/DPI
  재검증, 선택·빠른 동작의 실제 Region 번역 실행과 동적 도움말을 연결했다. 실제 게임에서
  focus 유지와 반복 입력을 검증하기 전에는 Gate 통과로 승격하지 않는다.

## Phase 11 — Dialogue Context Buffer

- Profile/session 메모리 buffer, type 정책, N문장/token budget, reset, inactivity, dedupe, context hash
- 선택 context는 Rosetta SYSTEM block, 현재 source는 USER 한 문장; app ID/JSON/hash 비전송
- Context 설정만 SQLite 저장, sentence/session 영속화는 Phase 13
- 완료: context 0/1/3과 Dialogue→Choice 전달·reset이 fixture와 일치
- Generic 구현 완료. Profile 전환·세션·수동 초기화·비활성 시간에 generation을 바꾸고,
  성공하며 최신인 Dialogue 결과만 기록한다. Context 설정은 Profile별로 복원하며 오류 시
  번역 본체와 분리해 문맥만 비활성화한다. 실제 게임 대화 순서 검증 전에는 Gate 대기다.

## Phase 12 — Progressive Pipeline

- 한 capture group의 Default 우선·Additional 순차 plain 번역과 Region별 즉시 Overlay commit
- 빠른 번역 뒤 구조화 Stage 1 mapping/item UUID와 낮은 우선순위 Stage 2 detail+related mapping
- request별 stream 임시 미리보기, 갱신 throttle, 최종 validated commit
- chunk correlation, stale handling, cancellation, stage timeout
- Phase 13 전 검증 결과는 in-memory session sink에만 보존하며 DB 완료를 주장하지 않음
- 완료: 즉시 체크 가능, 관련 표현 최대 2개, stale detail 오반영 0
- Generic 구현 완료. 한 capture group에서 Default Region을 먼저, Enabled Additional Region을
  저장 순서대로 번역해 Region별 빠른 결과를 즉시 표시하고, 구조화 Stage 1 학습 항목과 Stage 2
  상세·관련 표현 카드는 낮은 우선순위 백그라운드 작업으로 점진 갱신한다. 검증된 학습 결과는
  현재 세션 메모리에만 보존하며 SQLite 문장·항목·관계·event 영속화는 Phase 13 범위다. 실제
  게임 stale 오염, Overlay 반복과 P95 700ms 이상적 목표·개별 1초 hard maximum Gate는 미평가다.

## Phase 12A — Text Source / melonDS GDB PoC

상태: Generic adapter·Profile/Region 저장·UI 설정·OCR fallback 구현 및 targeted 검증 완료.
실제 melonDS/ROM 정확도·지연·게임 영향 Gate는 `NOT_EVALUATED`.

- Phase 13보다 먼저 `TextSource` port와 OCR adapter를 분리하고, stock melonDS 1.1 GDB RSP를 쓰는
  선택적 read-only infrastructure adapter를 구현한다. 이는 process injection이나 host memory hook이 아니다.
- ARM9 3333을 기본으로 하고 Region binding이 요구할 때만 ARM7 3334를 사용한다. melonDS는 JIT off,
  GDB on, Break on startup off로 실행하며 CPU 포트별 단일 client를 debugger와 공유하지 않는다.
- stock server의 `INADDR_ANY`/무인증 제약 때문에 host는 `127.0.0.1`로 고정하고 Firewall 안내를
  제공한다. 앱 API는 bounded guest read만 노출하고 write/register/breakpoint/watchpoint/reset을 금지한다.
- RSP checksum, no-ack 전환, 즉시 continue, request interrupt/finally-continue, timeout/detach와
  request별 1~512byte read의 256byte chunking을 UI thread 밖에서 구현한다. watchpoint와 지속
  polling/dedupe는 사용하지 않는다.
- direct Region endpoint의 필수 `expected_game_identity`는 ARM9 mirror `0x027FFE0C`의 exact 4-byte Game Code다.
  Region binding은 ARM9/ARM7, `0x02000000..0x02FFFFFF` 주소, 최대 4 pointer offset, 1~512byte,
  세 decoder와 1~8byte terminator를 제공한다. mismatch/range/decode/transport 실패는 설정에 따라
  해당 Region의 기존 Capture/OCR로 fail closed한다.
- ROM version/header CRC, mapping hash, sentinel, 지속 polling/dedupe와 discovery snapshot/diff는
  이번 완료 조건이 아니다. stock Lua/IPC/plugin API가 있다고 가정하지 않는다.
- OPENRESEARCH `OR-Q-0005`/`OR-E-0006`에 실제 ROM PoC를 사전 등록한다. 현재 상태는
  `PLANNED / NON_GATE / NOT_EVALUATED`이며 실게임 정확도·지연·영향 Gate를 통과했다고 주장하지 않는다.
- 완료(구현 단위): fake RSP handshake/read/checksum/timeout, 금지 command 부재, Game Code exact 비교,
  범위/pointer/decoder/terminator와 OCR fallback의 targeted test 및 변경 파일 Ruff 통과. 이 완료는
  실제 ROM Gate가 아니다.
- 실게임 Gate: 고정 ROM/build와 profile, 원시 dialogue transition·timing·오류 evidence를 봉인한 뒤
  exact decode, 실패 분류/fallback, emulator 영향과 전체 700ms/1000ms를 별도 판정한다.

## Phase 12B — Auto Dialogue / On-screen Region Editor

상태: Generic 구현·focused 검증 완료. Phase 13 전에 사용자 승인으로 삽입한 선행 기능이며
실게임 Gate는 대기다.

- Profile별 opt-in 자동 번역과 Default Region 감시를 제공한다.
- OCR은 작은 ROI 시각 fingerprint로 호출을 억제하고 250ms 안정 또는 350ms bounded fallback에서
  문자열을 확인한다. 배경 픽셀 변화가 아니라 정규화된 인식 문자열을 새 대사 판정 기준으로 한다.
- 자동 SCREEN_OCR에는 effective confidence 0.50과 English-script gate를 적용한다. 원문 Latin 확장
  문자는 허용하되 비 Latin letter·숫자/기호-only와 NFKC 호환 기호 확장은 detector 전에 거부하고,
  `A`/`I`와 blank/reject는 두 번 확인한다. 수동 OCR preview는 원시 결과를 유지한다.
- melonDS는 기존 exact Game Code·bounded binding을 사용하며 100ms 이상 간격의 read-only polling만
  허용한다. 새 candidate는 이전 generation을 취소하고 늦은 결과를 화면에 반영하지 않는다.
- 실제 연결된 Client 위 별도 반투명 편집 Overlay에서 드래그 생성·이동·8방향 resize를 지원하고
  정규화 좌표를 기존 Profile Region에 반영한다. Enter 확정/Escape 취소, 창 identity/geometry/DPI
  stale 차단을 적용한다.
- 완료(구현 단위): 감지 상태 전이·중복 억제·빈 창 뒤 동일 대사 재허용, 배경 지속 변화 fallback,
  stale 결과 0, Overlay 좌표 변환·drag/resize·취소와 Profile 반영의 focused test가 통과한다.
- 실게임 Gate: 실제 typewriter/즉시 다음 대사/움직이는 배경에서 누락·중복·오표시와 마지막 글자
  이후 700ms 이상적 목표/개별 1초 hard maximum을 측정하기 전 `NOT_EVALUATED`다.

## Phase 12C — In-place Translation Overlay

상태: rollback 기준 `e782bf3`에서 핵심 opt-in prototype과 연관 UI 사용성 패치를 현재 구조에 맞춰
선택 이식하고 focused 검증을 완료했다. Phase 13~18의 현재 구현과 기본 카드 Overlay를 유지하며
실게임 Gate는 `NON_GATE / NOT_EVALUATED`다.

- 자동 Default Dialogue의 OCR 확정 시점에만 BGRA Region snapshot과 line bounds를 같은
  correlation으로 보존하고, background worker에서 bounded mask/inpaint를 수행한다.
- cleanup에 성공한 최종 번역만 게임 Client의 원래 대사 Region 위 click-through/no-activate
  surface로 표시한다. OCR bounds가 없거나 품질 경계를 벗어나면 기존 카드 Overlay로 fail-closed한다.
- 세션 단위 opt-in이며 DB migration을 추가하지 않는다. 빈 대사창, 연결/foreground 이탈,
  Profile/HWND/PID/geometry/DPI/correlation stale과 capture 재진입 위험에서는 즉시 숨긴다.
- 완료(구현 단위): snapshot 불변성, mask 품질 경계, UI-thread 밖 cleanup, surface 좌표·native style,
  auto generation stale/빈 창 처리와 기존 카드 fallback의 focused test가 통과했다.
- 연관 UI 보강: 번역 대상 창의 안전한 Title 변경 추적, 저장 Profile 전체 목록·선택적 screenshot
  preview·직접 삭제, 상태가 보이는 Overlay 제어, 같은 lineage의 마지막 확정 번역 유지 계약을
  기존 Profile/캐시/학습 구조를 바꾸지 않고 적용한다. preview는 bounded PNG와 Profile revision을
  결합하고 시작 시 canonical orphan만 정리해 손상·stale 파일을 UI에서 fail-closed한다.
- 후속 안정화 범위: 같은 card view/geometry 반복 render를 no-op으로 만들고 stream preview를
  latest-only로 합치며, `CHANGING`/새 번역 대기 중 마지막 확정 card를 유지한다. in-place payload는
  hide/show 없이 교체하고 visual invalidation은 연속 관찰로 debounce한다. 카드 Overlay는 별도 전역
  단축키로 게임 중 `EDITING`에 진입해 이동·8방향 resize하고, transient mode가 아닌 `VISIBLE/locked`
  geometry만 저장한다. 이 보강도 실제 게임 Gate를 통과시키지 않는다.
- 후속 안정화 구현 증거: 변경 경로 focused 182개, 전체 Ruff와 diff-check 통과. 전체 pytest는
  1187개 통과·2개 실패였고 Dashboard timeout은 해당 파일 단독 5개 통과, OPENRESEARCH 실패는
  tracked canonical source 39개와 기존 테스트 기대값 29개의 범위 밖 불일치다.
- 구현 증거: 위 기능과 Phase 13/16/18 연결 경로 focused 299개, 변경 Python Ruff와 diff-check가
  통과했다. 이 수치는 Generic 회귀이며 실제 게임/브라우저 사용성이나 원문 제거 품질 Gate가 아니다.
- 실게임 Gate: 움직이는 배경, 외곽선·그림자 글꼴, mixed DPI, Overlay self-capture, 원문 잔상과
  번역 가독성을 실제 게임 원시 evidence로 검증하기 전 main 표시 방식으로 승격하지 않는다.

## Phase 13 — Learning DB/Event

- 상태: Generic 구현·focused 검증 완료. 실제 게임 Fixture/Gate와 Phase 0은 계속 대기한다.
- 전체 migration, writer queue/UoW, sentence/item/relation/event 저장
- 완료: Stage별 부분 commit과 사용자 즉시 event, 문맥별 의미 보존
- 구현 순서: `0009` schema → application persistence command/port → 단일 writer → SQLAlchemy UoW →
  fast/Stage 1/Stage 2 DB-first 연결 → Overlay 체크 event 비동기 연결. 실제 게임 Gate와 Phase 0은
  별도 대기 상태를 유지한다.

## Phase 14 — Cache/Duplicate

- 상태: Generic 구현·focused 검증 완료. 실제 cache hit P95와 실게임 반복 화면 Gate는
  `NOT_EVALUATED`다.
- normalize/hash/similarity/time window, context-aware fast/detail cache, invalidation/metric
- 완료: cache hit P95 ≤500ms, context 차이 보존, 반복 화면 중복 저장 0
- 구현 순서: cache/duplicate 순수 계약과 key v1 → migration `0010` → serial writer cache command →
  SQLAlchemy lookup/upsert → Fast hit/miss 연결 → Stage 1/2 의미 payload 재결합 → 최근 문장 중복 결과로
  enrichment 억제 → focused latency/context/invalidation 회귀. 실제 P95는 실게임 Gate 전까지
  `NOT_EVALUATED`로 유지한다.

## Phase 15 — AI/Prompt/Glossary UI

- 상태: Generic 구현·focused 검증 완료. 실제 외부 Provider 품질·Credential Manager 실사용·
  실게임 cache 효과 Gate는 `NOT_EVALUATED`다.
- fast/detail provider, endpoint/model/test, prompt preview, context/glossary CRUD/import/export
- Profile별 versioned Glossary snapshot, exact phrase selection, import 검토와 cache 격리
- Windows Credential Manager API key
- 완료: stage별 profile, 즉시 prompt 반영, 비밀 평문 저장 0
- 구현 순서: migration `0011`과 immutable 설정 snapshot → repository/UoW와 Windows secret port →
  prompt composition/cache version → active Profile runtime 교체 → AI·Prompt·Context·Glossary
  편집/preview/import/export → focused DB/application/Qt/secret 회귀 128개와 변경 파일 Ruff 통과.
  실제 Provider와 게임 데이터 평가는 `NOT_EVALUATED`로 유지한다.

## Phase 16 — 통합 MVP

게임 자동 연결 → default OCR → 700ms 목표/1초 hard maximum Stage 1 → 체크 →
Stage 2 상세·관련 표현 → DB → cache 재표시 전체 시나리오를 완료한다.

- Generic acceptance는 실제 Qt presenter와 background worker, 실제 SQLite migration/repository를
  사용하되 Window/Capture/OCR/OpenAI transport만 결정적 fake로 교체한다.
- 한 시나리오에서 저장 Profile 자동 복원, Default OCR, plain Overlay commit, 구조화 Stage 1/2
  보강, 사용자 체크 event, DB lineage/relation, 같은 입력의 cache 재표시를 순서대로 검증한다.
- provider 호출 수와 `performance_metrics.cache_hit`를 함께 검사해 cache 표시를 새 추론으로
  오인하지 않는다. 재표시는 1.5초 중복 저장 억제 구간을 지난 새 논리 대사 발생으로 검증한다.
  모든 OCR/AI/DB 작업은 Qt UI thread 밖이어야 한다.
- 이 Generic 시나리오는 wiring 회귀이며 실제 Rosetta 품질, 700ms 목표/개별 1초 hard maximum,
  실제 게임 focus/Overlay, 장시간 안정성 Gate를 통과시킬 수 없다. 해당 결과는 실제 fixture와
  사전 등록 실험 전까지 `NOT_EVALUATED`다.
- 구현 증거: `tests/integration/test_phase16_mvp.py`에서 plain Overlay 선행 표시, app-owned item의
  체크 event/Stage 2 relation lineage, 새 correlation으로의 fast·detail cache 재생, provider 호출
  억제와 background thread 경계를 production bootstrap으로 검증했다. 전체 회귀 921개와 전체 Ruff,
  `pip check`를 통과했으며 실제 게임/Provider 성능 Gate는 `NOT_EVALUATED`다.

## Phase 17 — Dashboard

Today, calendar, sessions/transcript, vocabulary/expressions, difficult sentences, latency/cache 통계를 제공한다.

- Generic 구현 순서: 순수 UTC range/read DTO·query port → 별도 SQLAlchemy reader와 날짜/최신 event/
  P95 query → 독립 Dashboard background controller → 메인 `학습 기록` 탭의 Today·달력·대화 기록·
  단어/표현·어려운 문장 → serial writer를 통한 어려운 문장 추가 → runtime smoke/focused 회귀다.
- Today는 선택 날짜의 문장·distinct 세션·현재 unknown·어려운 문장 수와 FAST 평균/P95/cache hit
  비율·표본 수를 보여 준다. 달력과 모든 목록은 stable ordering, 1~200 limit, empty/error/loading을
  지원하고 삭제된 Profile을 “삭제된 창 설정” left join placeholder로 보존한다.
- Dashboard read/write와 SQLite transaction은 Qt UI thread 밖에서 실행하며 번역 작업과 별도
  generation을 사용한다. 이 Generic 조회 구현은 실제 게임 성능 Gate를 승격하지 않는다.

## Phase 18 — Packaging/Installer

상태: 설계·공식 자료 조사와 Generic packaging 기반 구현·focused 검증 완료. 실제 signed
standalone/installer와 clean VM Offline Gate는 `NOT_EVALUATED`다.

- `pyside6-deploy`/Nuitka `standalone` 디렉터리를 Inno Setup x64 per-user 설치기로 감싼다.
  `onefile`은 대용량 모델, 자식 process 경로와 매 실행 임시 추출 때문에 출시 형식에서 제외한다.
- `BASE`는 offline install/first-run/DB/OCR까지만 보장하고 번역에는 외부 endpoint가 필요하다.
  `FULL_LOCAL`은 재배포 승인된 Windows llama runtime+GGUF component와 app-owned lifecycle을
  실제 bootstrap에 연결한 뒤에만 offline translation을 주장한다.
- immutable install resource와 `%LOCALAPPDATA%\\GameTranslator` 사용자 데이터를 분리하고,
  Small/Tiny OCR 모델 네 디렉터리, Rosetta template, Alembic resource를 명시적으로 resolve한다.
- strict release manifest는 안전한 상대 경로, size/SHA-256, component/role/version/license와
  redistribution 승인을 검사한다. 경로 공격, case collision, symlink/reparse, missing/tampered/
  unlisted file과 부분 optional pack을 fail-closed한다.
- 비대화형 packaging check, deterministic staging/build script, pinned `pysidedeploy.spec`,
  third-party notices/checksum, Inno Setup install/upgrade/uninstall script를 순서대로 구현한다.
- 구현 단위 완료: tiny fake asset manifest, resource resolver, 빈 cache offline OCR 경로와
  manifest 생성 CLI, packaging-check, packaged migration, local runtime lifecycle의 focused test 및
  변경 파일 Ruff 통과. 이는 실제 release Gate가 아니다.
- 후속 보강: migration `0012`의 Profile별 app-owned/external provider kind, BASE local UI 비활성,
  lexical root ancestor reparse 거부, OCR 12-file asset lock, FULL_LOCAL component별 path ownership과
  structured startup cancellation/종료 retry 계약을 focused 회귀로 고정했다. UI availability도 같은
  exact component/runtime/model/template 정책을 사용하며 LOCAL_BUNDLED transport는 보존된 외부
  Credential을 읽거나 전달하지 않는다.
- 실제 Gate: Python/WSL/Paddle cache가 없는 clean Windows user와 차단된 외부 network에서
  silent install, first launch/migration, 실제 Small/Tiny OCR, 선택 Full Local translation,
  no orphan server, N-1 upgrade/data 보존, tamper fail, uninstall/reinstall, Authenticode와 license를
  검증한다. 각 Gate는 OPENRESEARCH 증거와 별도로 판정하며 미실행 상태를 승격하지 않는다.
- 현재 installer scaffold는 위험한 재귀 삭제 대신 기존 app root가 있으면 upgrade를 중단한다.
  reparse-safe removed-file 전략과 N-1 검증 전 `ReleaseBuild`도 명시적으로 차단한다.

## Phase 19 — Release Gate

두 게임의 기능·성능·장시간·VRAM 부족·강제 종료·invalid JSON·stale detail·DB 복구·offline 설치와 license를 검증한다. Critical bug 0, stale 오반영 0, profile 복원, Gate 충족이 출시 조건이다.
