# 아키텍처 경계

```text
presentation.qt ──> application ──> domain
infrastructure  ──> application ports / domain
bootstrap       ──> 모든 구현을 한 곳에서 조립
```

- `domain`은 PySide6, SQLAlchemy, Pydantic, httpx, win32를 import하지 않는다.
- `application`은 Qt widget, ORM model, Windows 구현에 의존하지 않는다.
- Windows, text source, capture, OCR, AI, DB, hotkey는 작은 Protocol port 뒤에 둔다.
- HWND, Qt image, ORM entity, HTTP response를 계층 경계 밖으로 노출하지 않는다.
- UI thread에서 capture, OCR, AI, DB write를 실행하지 않는다.
- Windows 기능은 import 시 DLL을 열지 않고 adapter 생성 시 capability를 확인한다.
- 사용할 수 없는 기능은 성공처럼 가장하지 않고 명시적 capability 사유를 반환한다.

## Phase 2 창 연결 경계

- `WindowsWindowCatalog`는 Win32 창 열거와 PID, Process, Class, Title, Client Rect,
  screen 좌표, DPI, 최소화 상태 읽기만 담당한다.
- `TrackGameWindow`는 선택된 창과 Process/Class/Title matcher를 보유하고 이동, resize,
  DPI, 최소화, 종료, 재연결 상태를 순수 application 결과로 변환한다.
- Win32 창 열거는 취소 표시가 가능한 전용 daemon 작업 스레드에서 한 번에 하나만 실행하고
  Qt UI thread는 결과 표시와 사용자 선택만 담당한다. 종료 시에는 제한 시간 동안 회수한 뒤
  반환하지 않는 adapter를 UI·DB 수명과 분리해 앱 종료를 막지 않게 한다.
- 저장 Title이 정확히 일치하는 후보를 먼저 사용하고, exact 후보가 없을 때 Process/Class stable
  identity가 하나인 경우에만 Title 변경과 무관하게 자동 재연결한다. 여러 stable 후보는 사용자
  선택으로 되돌린다.
- Phase 2 matcher는 앱 실행 중 메모리에만 유지하며 Profile 저장·복원은 Phase 7에서
  영속화한다.

## Phase 7 Profile/Region 경계

- Profile과 Region은 immutable domain snapshot으로 검증하고 application 저장소 port를 통해
  읽고 쓴다. SQLAlchemy entity와 Session은 infrastructure 밖으로 노출하지 않는다.
- Profile 저장·삭제와 Region OCR test는 UI thread 밖의 기존 단일 작업 slot에서 실행한다.
- Profile 예시 화면 저장소는 application port 뒤의 파일 adapter로 두고 전체 Client
  `CapturedFrame`을 UI decode 상한 이하 thumbnail로 줄여 Profile ID별 PNG로 원자 교체한다. PNG에는
  Profile `updated_at` revision을 함께 기록하고 load 시 format·크기·revision·무결성을 확인해 오래되거나
  손상된 파일을 표시하지 않는다. 인코딩·쓰기·삭제는 Profile background task에서 수행하며 이미지 실패는
  DB Profile 저장을 되돌리지 않고 UI의 예시 없음/경고로 격리한다. 시작 시 직접 자식 canonical UUID PNG만
  DB Profile ID 집합과 대조하는 best-effort orphan cleanup을 수행하고 link/reparse 대상은 건드리지 않는다.
- 편집기는 Client capture를 배경으로 정규화 좌표만 다루며, 저장 시 domain 검증을 다시
  통과한 snapshot만 원자적으로 교체한다.
- 저장된 matcher는 `TrackGameWindow`에 복원한다. 제목이 바뀐 유일 stable 후보는 허용하지만,
  다중 창 일치는 자동 선택하지 않는다.
- Phase 7 편집 사각형은 설정 UI이며 Phase 9 게임 Overlay로 간주하지 않는다.

## Phase 8 Hotkey 경계

- action/chord/override/conflict 판단은 domain/application에 두고 `RegisterHotKey`와 Windows
  message pump는 infrastructure adapter 뒤에 둔다.
- Profile binding은 action 단위로 전역 binding을 덮어쓰며 disabled override도 유효한 상태다.
  전체 effective registry를 검증한 뒤 native 등록과 DB snapshot을 교체하고, 실패하면 둘 다
  이전 snapshot으로 복구한다.
- native callback은 action ID만 Qt thread로 전달한다. Capture, OCR, AI 또는 DB 작업을
  hotkey/message-pump thread에서 실행하지 않는다.
- 카드 번역창 `EDITING`은 별도 app action으로 registry에 포함한다. 기본
  `Ctrl+Alt+Shift+M`은 게임 foreground에서 no-activate 편집 mode만 전환하고, drag/resize release의
  정규화 geometry는 DB에 `VISIBLE/locked` snapshot으로 저장한다. transient `EDITING` mode 자체는
  재시작 상태로 저장하지 않는다.

## Phase 9 Overlay 경계

- Overlay는 Main Window와 분리된 Qt Tool window이며 frameless/topmost/no-activate를 유지한다.
  Windows extended style adapter는 `VISIBLE`에서 click-through를, `INTERACTIVE`/`EDITING`에서만
  포인터 입력을 허용한다.
- game Client screen rect + Profile normalized geometry로 UI thread에서 위치를 계산한다.
  worker는 immutable view model만 반환하며 OCR/모델 text는 항상 PlainText로 표시한다.
- provisional/final update는 request correlation과 최신 HWND/PID/Profile revision을 통과해야 한다.
  최소화·종료·stale·cancel 시 해당 request의 provisional view를 제거한다.

## Phase 10 Selector 경계

- Region Selector는 호출 시 Enabled Region snapshot을 만들고 1~9 입력을 app action으로 변환하는
  일회성 no-activate UI다. 선택 뒤 즉시 닫으며 Profile revision이 바뀌면 결과를 사용하지 않는다.
- Shortcut Help는 Phase 8 effective registry에서 표시 문자열을 받아 그리며 별도 단축키 상수를
  갖지 않는다.

## Phase 11 Context 경계

- Context buffer는 Profile/session별 application 메모리 상태다. 정규화된 OCR 중복 제거,
  Region type 정책, N문장/token budget, inactivity와 사용자 reset을 순수 use case로 처리한다.
- 빠른 번역에서 선택 Context는 제한된 Rosetta SYSTEM block으로만 전달하고 현재 source는 단 하나의
  USER message로 유지한다. ID·JSON·hash는 wire에 넣지 않고 app-local provenance에만 둔다.
- Phase 11은 Context 설정만 SQLite에 저장한다. sentence/session 영속화와 cache는 Phase 13/14다.

## Phase 12 Progressive 경계

- 한 사용자 action은 하나의 capture group을 만들고 Default부터 Additional 순서로 Region별 plain
  요청을 실행한다. 검증된 번역은 Region별 Overlay에 즉시 commit하며 구조화 학습 보강을 기다리지 않는다.
- 사용자 새 action은 이전 group의 아직 시작하지 않은 Region과 보강을 취소한다. 모든 chunk,
  preview, final result는 request/capture/session/sentence/region/stage correlation을 확인한다.
- 구조화 Stage 1/2는 낮은 우선순위로 실행하고 기존 `TranslateStructured`의 strict validation과
  atomic commit 경계를 재사용한다. Phase 13 전에는 검증된 결과를 in-memory session sink에만
  보존하며 DB 저장 완료를 주장하지 않는다.

## Phase 13 Learning Persistence 경계

- application의 immutable fast-record와 enrichment/event command만 persistence port로 전달한다.
  SQLAlchemy model, `Session`, SQLite 예외와 SQL은 infrastructure 밖으로 노출하지 않는다.
- 하나의 bounded serial writer가 모든 학습 DB transaction을 순서대로 실행한다. 번역 worker의
  fast/Stage 1/Stage 2 commit은 완료를 기다릴 수 있지만 Qt UI의 사용자 event는 queue에만 넣고
  즉시 반환한다. 종료 시 bounded drain 뒤 session을 닫고 engine보다 먼저 writer를 종료한다.
- 검증된 fast 결과는 session/request/sentence/performance provenance를 먼저 저장한다. 구조화
  Stage 1은 해당 sentence에 공통 item identity, 문맥별 의미와 `ENCOUNTERED` event를 원자 저장하고,
  Stage 2는 문맥별 설명, 관련 item/relation, `DETAIL_GENERATED`/`DISCOVERED_RELATED` event를 원자
  저장한다. Stage 1/2 DB transaction이 실패하면 해당 enrichment Overlay commit을 허용하지 않는다.
- 사용자 체크는 `MARKED_UNKNOWN`/`UNMARKED` append-only event다. writer가 부여한 단조 증가
  `event_order`로 현재 상태를 계산하며 기존 event를 update/delete하지 않는다. retry 가능한 DB
  오류는 같은 queue item에서 최대 3회 bounded retry하고 원문/모델 응답을 오류 로그에 넣지 않는다.

## Phase 14 Cache/Duplicate 경계

- Cache key v1은 canonical JSON의 SHA-256이며 Profile, 정규화 source, Region type, Context hash,
  provider/model, generation options, prompt/schema version, Glossary ID/version/normalization/fingerprint를
  모두 포함한다. Context 비사용 Region만 고정된 `NO_CONTEXT` 값을 사용하고 임의로 문맥을 생략하지 않는다.
- Fast 번역과 구조화 Detail은 별도 cache kind다. cache payload에는 request/session/sentence/region/item ID를
  저장하지 않는다. Detail hit는 검증된 의미 payload를 현재 work의 correlation과 app-owned item ID에
  순서대로 재결합한 뒤 기존 business validator와 DB-first commit 경계를 통과한다.
- Cache lookup은 번역 worker에서 같은 serial DB writer에 동기 요청하고, miss 결과 저장과 last-used 갱신은
  bounded queue에 비동기로 넣는다. Qt UI thread는 cache DB를 직접 읽거나 쓰지 않는다. cache 오류는 miss로
  격리하고 기존 번역을 실패시키지 않는다.
- 고정 화면 중복은 Profile/Region/Context별 최근 성공 문장에 대해 정규화 exact hash와 보수적 similarity를
  1.5초 window 안에서만 비교한다. source와 번역이 모두 같은 재요청은 새 sentence/event/enrichment를 만들지
  않으며, window 밖 재등장과 빈 대사 뒤 재등장은 새 학습 encounter로 허용한다.
- 설정·모델·prompt/schema·Glossary가 바뀌면 key가 달라져 자동 miss한다. 기존 row를 일괄 삭제하는 동기
  invalidation은 하지 않으며 후속 유지보수에서 사용하지 않는 row를 정리한다.

## Phase 15 AI/Prompt/Glossary 설정 경계

- 한 Game Profile은 `profile_translation_settings` 한 행을 통해 빠른 번역 AI, 구조화 상세 AI,
  Prompt Profile을 각각 참조한다. 설정 편집은 완성된 immutable snapshot을 저장한 뒤 active runtime에서
  원자 교체하며, 진행 중 요청은 시작할 때 받은 이전 snapshot을 끝까지 사용한다.
- `ai_profiles`에는 endpoint/model/timeout/generation option과 비밀이 아닌 Credential target ID만 저장한다.
  API key 본문은 Windows Credential Manager의 Generic Credential에만 저장하고, 저장소와 로그, 예외,
  prompt preview에는 포함하지 않는다. Credential capability가 없으면 key 저장을 비활성화하며 평문 fallback을
  만들지 않는다.
- fast/detail snapshot의 Provider kind가 app-owned `LOCAL_BUNDLED`인지 사용자 소유
  `OPENAI_COMPATIBLE`인지 결정한다. 전역 mode나 URL만으로 소유권을 추측하지 않으며 같은 loopback
  endpoint라도 외부 kind의 process는 종료하지 않는다. 외부→로컬→외부 전환을 위해 Credential
  target과 저장된 비밀은 보존할 수 있지만 `LOCAL_BUNDLED` snapshot에서는 비밀 저장소를 읽지 않고
  fast/default/detail/연결 진단 transport에 API key를 전달하지 않는다.
- Provider URL의 평문 HTTP는 `localhost` 또는 loopback IP의 완전한 Chat Completions endpoint에만
  허용한다. 원격 endpoint는 HTTPS를 요구한다.
- Prompt custom text는 내부 고정 안전 prompt를 대체하지 않고 Stage 1/2 system instruction 뒤에 제한된
  사용자 지시 block으로 추가한다. Prompt row의 단조 증가 version과 실제 text fingerprint를 cache key에
  포함한다. UI preview는 placeholder source/context/glossary만 사용하고 앱 ID나 secret을 렌더링하지 않는다.
- Profile당 `glossaries.game_profile_id UNIQUE` 한 행을 소유한다. entry add/update/delete와 검토 완료 import는
  한 transaction에서 Glossary version을 정확히 한 번 올리고 완성된 snapshot을 반환한다. 번역 worker는 이
  snapshot을 메모리에서 사용하며 요청마다 DB를 읽지 않는다.
- CSV import는 UTF-8 header 기반으로 parse/validate한 review 목록을 먼저 만들고, 사용자가 적용할 때만
  transaction으로 반영한다. export CSV도 다시 import할 수 있지만 기존 승인/활성/배포 metadata를 신뢰하지
  않고 항상 `PENDING`/disabled/`LOCAL_ONLY`로 되돌린다.
- 같은 설정 창의 Context 탭은 Phase 11 `context_settings` snapshot을 편집한다. 저장은 UI thread 밖에서
  수행하고 활성 Profile이면 runtime snapshot을 교체한 뒤 기존 메모리 대사를 초기화한다.

## Phase 16 통합 MVP 경계

- 통합 시나리오는 production bootstrap의 Qt presenter, progressive enrichment worker, serial learning
  writer와 SQLite repository를 그대로 사용한다. OS Capture/OCR와 OpenAI-compatible transport만 결정적
  fake adapter로 바꿔 Phase 2~15의 wiring을 한 흐름에서 검증한다.
- Overlay에 표시된 Stage 1 item ID는 DB `sentence_learning_items.id`와 같은 app-owned lineage다.
  사용자의 체크는 이 ID로 event queue에 들어가며, Stage 2 detail/relation과 순서가 바뀌어도 같은
  sentence lineage에 commit되어야 한다.
- cache 재표시는 provider 호출 감소와 persisted `cache_hit=true`를 동시에 만족해야 한다. 1.5초 중복
  저장 억제 구간을 지난 새 논리 대사 발생으로 검증하며, cache payload는 이전 request/session ID를
  재사용하지 않고 현재 correlation에 재결합한다.
- 합성 통합 성공은 실제 게임/모델 Gate의 대체 증거가 아니다. 실게임 latency, focus, OCR 정확도와 외부
  Provider 품질은 계속 `NOT_EVALUATED`로 기록한다.

## Phase 17 Dashboard 조회 경계

- `application`은 UTC day range, summary/performance, calendar day, transcript, vocabulary와 difficult
  sentence의 불변 read DTO/port만 소유한다. SQLAlchemy query는 별도 infrastructure reader가 맡으며
  기존 serial learning writer에 Dashboard read command를 넣지 않는다.
- Qt Dashboard controller는 번역용 `MainPresenter._active_task`와 다른 background task/generation을
  소유한다. 조회는 단일 serial reader가 실행 중 요청 외에는 가장 최신 요청 하나만 보존해
  coalesce한다. 따라서 긴 조회가 번역 버튼을 막지 않고, 날짜 변경 뒤 도착한 이전 결과는
  폐기하며 반복 클릭으로 worker/connection 수가 늘어나지 않는다.
- 어려운 문장 추가는 Dashboard worker에서 serial writer의 동기 command를 호출한 뒤 최신 snapshot을
  다시 조회한다. UI thread가 DB 완료를 기다리지 않으며 같은 snapshot의 중복 클릭을 막는다.
- UI는 FAST `total_stage1_ms`만 빠른 번역 지연으로 표시하고 표본 수를 함께 보여 준다. 비어 있는
  metric, 삭제된 Profile과 Stage 2 관련 표현의 발견 경로를 숨기거나 다른 의미로 과장하지 않는다.
- SQLite reader는 명시적 `BEGIN`으로 한 Dashboard snapshot의 모든 SELECT를 동일한 read
  transaction에 고정한다. WAL writer가 중간에 commit해도 summary와 목록의 시점이 섞이지 않는다.

## Phase 18 Packaging/Resource 경계

- frozen 여부와 무관하게 하나의 infrastructure resource locator가 immutable install root를
  결정한다. config/DB/log를 제공하는 `AppPaths`와 합치지 않으며 application/domain에는
  `sys.frozen`, Nuitka 또는 installer 경로를 노출하지 않는다.
- release manifest parser와 tree verifier는 UI와 bootstrap 조립 전에 동작하는 infrastructure
  경계다. strict JSON과 Windows-safe relative path를 사용하고 symlink/reparse, size/hash,
  component 완전성, license/redistribution 상태를 fail-closed한다. manifest error에는 OCR 원문,
  prompt, API key 또는 모델 내용을 포함하지 않는다.
- explicit/frozen install root는 canonical target으로 바꾸지 않고 lexical absolute path를 보존한다.
  manifest 생성·검증은 root까지의 기존 path component를 `lstat`해 symlink/junction을 먼저
  거부하고 canonical path는 containment 비교에만 사용한다.
- OCR factory는 resource locator가 확인한 Small/Tiny det/rec 디렉터리만 Paddle adapter에 넘긴다.
  각 디렉터리의 세 runtime 파일은 regular/nonzero/non-reparse여야 하며 packaging check와 build
  asset lock은 정확한 12개 경로만 허용한다. 패키지 mode에서 자산이 없으면 다운로드 fallback을
  하지 않고 capability reason을 반환한다.
  개발 mode의 기존 model-name 경로는 명시적인 opt-in 호환 경로로만 유지한다.
- `BASE` bootstrap은 외부 OpenAI-compatible provider만 제공한다. `FULL_LOCAL` bootstrap은 검증된
  Windows `llama-server.exe`/동반 DLL/GGUF/template component를 별도 app-owned provider로 조립하고,
  Qt UI thread 밖에서 lazy start·health·취소·bounded shutdown을 수행한다. 외부 WSL endpoint는
  app-owned process처럼 종료하지 않는다. 실제 Windows runtime/GGUF 권리·자산과 Gate는 별개다.
- local provider UI는 검증된 release-eligible FULL_LOCAL manifest 또는 명시적 테스트 runtime에서만
  활성화한다. BASE/일반 개발 실행에서 기존 local snapshot은 표시하되 새 저장·연결 테스트를 거부한다.
- FULL_LOCAL runtime/model path는 각각 required `llama-runtime`/`rosetta-model` component와 고정
  role이 직접 소유한다. structured worker는 stop/stale probe를 서버 시작까지 전달하고, 종료 실패는
  bounded retry 후에도 worker가 남으면 DB dispose를 금지한다.
- 내장 로컬 선택의 UI capability는 SKU 이름만 보지 않는다. release-eligible manifest의 exact required
  component ID·role/path ownership과 llama executable/GGUF/chat template 선언까지 runtime 시작 계약과
  같은 정책으로 통과한 FULL_LOCAL 또는 명시적인 테스트 runtime에서만 활성화한다.
- packaging check는 noninteractive composition root를 사용해 manifest/resource, migration head,
  Qt platform plugin과 component 상태를 모델 load 없이 보고한다. 계약 테스트 결과는 실제
  standalone/clean-VM 결과와 다른 Gate로 유지한다.
- packaged 일반 시작은 UI/AppPaths 생성 전에 전체 tree를 검증한다. `release_eligible`은 release
  build/Gate에서 별도로 강제하며 FULL_LOCAL app-owned runtime은 true manifest만 허용한다. DB
  bootstrap은 검증 대상인 설치 루트의 migration 디렉터리를 Alembic에 명시하고, 개발 실행만
  importlib package resource fallback을 사용한다.

## Phase 12A Text Source/melonDS GDB 경계

Phase 12A는 Phase 13보다 먼저 진행하는 선택적 PoC이며 Phase 0 또는 기존 실게임 Gate를
우회하지 않는다. 여기서 “hook”은 process injection이 아니라 stock melonDS의 GDB RSP TCP
endpoint를 읽는 infrastructure adapter를 뜻한다.

```text
Translate Region
  -> AcquireRegionText
       -> MelonDsTextSourceProvider -> GdbRemoteClient -> 127.0.0.1:3333/3334
       -> CaptureGameRegion -> RecognizeText
  -> 기존 Context/Glossary/Rosetta/Overlay pipeline
```

- application의 `TextSourceProvider` port는 immutable source text와 read timing만 반환한다.
  `AcquireRegionText`가 requested/resolved source kind, Region correlation, fallback 여부와 단계별
  상태를 결합한다. socket, GDB packet, raw guest bytes와 decoder 구현은 infrastructure 밖으로
  노출하지 않는다.
- `MelonDsTextSourceProvider`는 전용 worker에서 endpoint/CPU별 persistent single-client 연결을
  직렬화한다. 초기 `+`, `qSupported`, `QStartNoAckMode`, `vCont;c`, 요청 시 interrupt, bounded
  `m` read, finally-continue와 clean `D` detach만 transport 내부에 둔다. UI/application에
  memory/register write, breakpoint/watchpoint, reset API를 만들지 않는다.
- host는 `127.0.0.1` 상수이고 사용자가 바꿀 수 없다. stock server가 `INADDR_ANY`/무인증인 위험을
  capability 화면에 표시하고 Windows Firewall inbound 차단을 안내한다. melonDS 한 CPU의 단일
  client slot은 앱이 단독 소유하며 debugger와 공유하지 않는다.
- stable 1.1/current upstream의 watchpoint trigger를 신뢰하지 않는다. Phase 12A는 hotkey/request마다
  해당 Region의 bounded acquisition transaction을 한 번만 실행한다. 최종 1~512byte buffer는
  256byte 이하 packet으로 나누며 checksum, 응답 길이, 주소 덧셈 overflow와
  `0x02000000..0x02FFFFFF` 범위를 검증한다. timer polling과 runtime full-RAM scan은 하지 않는다.
- direct Region endpoint의 `expected_game_identity`는 필수 4-byte NDS Game Code(`[A-Z0-9]{4}`)이며,
  ARM9 mirror `0x027FFE0C`에서 매 요청 exact 비교한다. Region binding은 CPU, 주소, 최대 4개 pointer offset,
  최대 길이, `ascii-nul`/`utf8-nul`/`utf16le-nul` decoder와 1~8byte terminator만 가진다. 임의 native
  code나 script를 실행하지 않는다.
- `AcquireRegionText`는 connection/client-slot/game-code/range/pointer/decode 실패를 reason
  code로 받아 같은 Region의 OCR path로 fail closed한다. 성공한 memory text와 fallback OCR text를
  한 요청에서 합치거나 이중 commit하지 않는다.
- ROM version/header CRC, mapping hash, sentinel, 지속 polling/dedupe, developer snapshot/diff는
  Phase 12A 구현 완료 조건이 아니다. 필요하면 `OR-E-0006` 또는 별도 후속 계획을 먼저 동결한다.
- melonDS는 JIT와 GDB를 함께 사용하지 못한다. 설정 UI는 1.1+, JIT off, GDB on,
  Break on startup off, ARM9 3333/ARM7 3334와 재시작 필요를 안내한다.
- stock melonDS core static library는 custom frontend embedding의 선택지일 뿐 안정적인 외부 ABI나
  host IPC로 취급하지 않는다. 2026-08-22 현재 upstream Lua PR도 미병합이므로 stock scripting
  interface로 설계하지 않는다.

## Phase 12B Auto OCR acceptance/continuity 경계

- PP-OCRv6 Small/Tiny는 현재 고정 asset name/directory를 쓰는 통합 다국어 recognizer다. 명시 model을
  유지한 채 `lang=en`만 추가하는 것은 출력 언어를 제한하는 계약으로 취급하지 않는다. 전용 영어
  recognizer 교체는 asset lock, license, latency와 실제 fixture Gate를 별도로 동결한 뒤 진행한다.
- application의 pure English-script gate는 NFKC 분석, effective confidence, Unicode letter script와
  원문 자체의 최소 Latin evidence만 판정하고 원문을 변형하거나 사전 단어 판정을 하지 않는다.
  NFKC 뒤 `TM` 같은 Latin으로 확장되는 호환 기호도 근거로 세지 않는다. 자동 SCREEN_OCR의
  Han/Kana/Hangul/Cyrillic, 숫자·기호-only와 mixed unsupported script는 detector 이전에 거부한다.
  direct-memory text와 수동 Region OCR preview는 이 자동 gate를 통과하지 않는다.
- 강한 영어 candidate는 시각 안정 뒤 한 OCR로 기존 latency path를 유지한다. `A`/`I`와 첫
  reject/empty는 weak evidence로 유지하며 같은 결과 또는 blank가 두 번 확인될 때만 READY/CLEARED로
  승격한다. rejected text는 AI/cache/glossary/background cleaner에 전달하지 않는다.
- `CHANGING`과 새 `READY` 번역 대기 중에는 같은 lineage의 마지막 확정 card를 유지한다. stale
  in-place snapshot과 provisional만 제거하고 새 preview/final이 준비될 때 card를 원자 교체한다.
  확정 blank와 Profile/HWND/PID/client geometry/DPI 변경에서만 전체 표시 상태를 제거한다.

## Phase 12C Overlay 안정화/실시간 편집 경계

- card Overlay render는 immutable `OverlayView` equality와 live geometry를 기준으로 idempotent하게
  적용한다. 같은 view/geometry는 widget/native/z-order no-op이고, geometry-only 변경은 card tree를
  재생성하지 않는다. streaming preview는 first delta를 즉시 표시한 뒤 latest-only 50ms 이하 주기로
  합쳐 UI thread에 적용한다.
- in-place surface는 다음 payload의 background/patch/text rect/geometry를 먼저 구성·검증하고 같은
  lineage의 보이는 창에 hide/show 없이 교체한다. raw fingerprint 또는 LOW_CONFIDENCE 한 번은
  invalidation이 아니며 material change/black capture가 연속 두 번 확인될 때 snapshot만 한 번
  card Overlay로 downgrade한다. foreground/stale은 계속 즉시 fail closed한다.
- 카드형 `EDITING`은 시각적 테두리·모서리 affordance와 중앙 drag/8방향 resize를 제공한다. 게임
  keyboard focus는 유지하지만 편집 중 카드 영역의 pointer는 게임에 전달하지 않는다. in-place
  surface는 source background pixel과 정렬되어야 하므로 독립 이동/resize하지 않고 Default Dialogue
  Region editor로 위치를 바꾼다. migration `0013`과 application save 경계는 과거 또는 새 durable
  `EDITING`을 geometry 유지 `VISIBLE/locked` snapshot으로 정규화한다.
