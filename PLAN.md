# Game Translator 실행 계획

이 파일은 저장소의 **현재 작업 상태와 다음 작업을 결정하는 단일 실행 기준**이다. 구현 전후에 반드시 갱신한다.

## 1. 기준 문서

우선순위는 다음과 같다.

1. [요구사항 v2.0](docs/requirements-v2.0.md)
2. [단계별 구현 계획](docs/phase-plan.md)
3. [데이터 모델 계약](docs/data-model.md)
4. [성능 측정 계약](docs/performance-slo.md)
5. [프로젝트 전용 OPENRESEARCH 규약](docs/openresearch/README.md)
6. [게임별 용어집 계약](docs/glossary-design.md)
7. [Phase 18 Windows Packaging 계약](docs/packaging.md)

후속 “비슷한 단어·표현” 요구사항은 Stage 2의 정식 MVP 범위다.

## 2. 작업 원칙

- Phase 0부터 Phase 19까지 순서를 지키며, 사용자 승인으로 삽입된 Phase 12A와 12B를 Phase 13 전에 수행한다.
- 현재 Phase의 완료 조건과 Gate를 통과하기 전 다음 Phase를 `완료`로 표시하지 않는다.
- 다음 Phase의 기반 작업을 미리 만들 수는 있지만, 정식 승격은 이전 Gate 통과 후에만 한다.
- 모든 구현은 `.venv`의 Python 3.11로 실행한다.
- 기능 구현 중에는 변경 경로의 핵심 단위·통합 테스트와 변경 파일 Ruff만 실행한다.
  전체 회귀, 100건 이상 모델 평가, 장시간·실게임 검증은 통합 MVP가 모인 뒤의
  정식 Gate와 출시 전 검증에서 집중 수행한다. 단, migration·보안·자원 종료처럼
  공용 경계를 바꾸는 고위험 수정은 필요한 범위의 회귀를 즉시 실행한다.
- Windows 전용 기능은 실제 Windows 데스크톱 검증과 가짜 adapter 단위 테스트를 모두 둔다.
- UI thread에서 Capture, OCR, AI, DB write를 직접 실행하지 않는다.
- 오류가 발생하면 원인을 고치고 회귀 테스트를 추가한 뒤 다음 작업으로 넘어간다.
- 중요한 설계 변경은 먼저 이 파일과 관련 기준 문서를 수정한다.
- 외부 자료 조사와 실험은 프로젝트 전용 `OPENRESEARCH` 규약으로 질문·가설·출처·
  실행 조건·원시 근거·판정을 추적한다. 이 이름은 외부 표준이나 특정 `OpenResearch`
  제품을 의미하지 않는 저장소 내부 규약이다.
- `OBSERVATION_ONLY`, 원시 증거 미보존, 합성 입력, 운영자 제공 metadata 만으로 구성된
  자료는 반드시 `NON_GATE / NOT_EVALUATED`로 남기며 Phase 완료나 Gate 통과의
  근거로 사용하지 않는다.
- OPENRESEARCH v0.1의 `ELIGIBLE` Gate는 `docs/openresearch/evidence/<experiment>/<run>/`
  아래의 비어 있지 않은 Git 추적 원시 파일을 검증기가 직접 hash할 수 있을 때만 허용한다.
  실험 `COMPLETED`, 결론과 Gate 결과의 정합, target이 일치하는 `FINAL` Gate 결정도
  모두 갖추지 못하면 fail-closed한다.
- 기존 WordQuest 백업은 수정하거나 삭제하지 않는다.

## 3. 현재 상태

- 전면 교체 Foundation 커밋: `ae3ad821ec368f4933ed0769b008ed1c21fdbe99`
- 현재 Phase: **Phase 0 — 요구사항 동결 및 테스트 자료 준비**
- 작업 환경: 프로젝트 루트의 `.venv` / Python 3.11.16
- 마지막 전체 회귀(Phase 16 Generic): 921개 통과, 전체 Ruff와 `pip check` 통과
- Phase 7 변경 범위: 핵심 backend·Qt·runtime 테스트 76개 통과, 변경 파일 Ruff 통과
- Phase 17 변경 범위: Dashboard/application/SQLite/Qt/runtime 핵심 테스트 74개 통과,
  변경 파일 Ruff와 diff-check 통과
- Phase 18 변경 범위: packaging/provider/migration/lifecycle focused 234개 통과. 후속 감사 수정은
  credential/UI/component/reparse/OCR-lock 집중 명령 63개와 bootstrap/runtime 명령 35개를 통과했고,
  wheel smoke 1개·변경 Python Ruff·PowerShell parser·OPENRESEARCH 검증도 통과
- Phase 12C/UI 선택 이식 범위: 창 추적·자동 감시·원문 교체·Profile PNG preview/삭제·Qt UI와
  Phase 13/16/18 연결 focused 299개 통과, 변경 Python Ruff와 diff-check 통과
- Phase 12B/12C 후속 보강 Generic 구현 완료: 자동 SCREEN_OCR English-script/confidence gate,
  확정 번역 연속 표시, idempotent/atomic Overlay 갱신과 게임 중 카드 위치·크기 편집을 연결했다.
  변경 경로 focused 182개와 전체 Ruff·diff-check가 통과했다. 전체 pytest는 1187개 통과·2개 실패였고,
  Dashboard 비동기 timeout은 해당 파일 재실행 5개가 통과했으며 OPENRESEARCH canonical ledger는 Git
  기준 39개인데 기존 테스트가 29개를 기대하는 범위 밖 불일치다. 실게임 오탐/깜빡임/편집 사용성은
  계속 `NON_GATE / NOT_EVALUATED`다.
- Phase 18 실제 Gate blocker: `build-windows.ps1 -CheckOnly`는 현재 venv의 Nuitka 부재에서 먼저
  중단한다. 승인 OCR asset lock/라이선스 payload, MSVC·Inno·SignTool, 재배포 가능한 Windows
  llama/GGUF, 서명 인증서와 clean-VM/N-1 증거도 아직 없어 signed/offline Gate는 `NOT_EVALUATED`
- 선행 구현 작업: **Phase 8~17 Generic 구현·검증 완료, Phase 18 Generic Packaging 기반 구현·focused 검증 완료, Phase 12C 원문 교체형 Overlay와 연관 UI 사용성 패치 Generic 구현·focused 검증 완료**
- 통합 전 rollback 기준: commit `e782bf3`, tag
  `checkpoint/pre-inplace-overlay-integration-20260824`
- 마지막 의존성 검사: `pip check` 통과

### 상태표

| Phase | 상태 | Gate 요약 |
|---:|---|---|
| 0 | 진행 중 | 합성 계약 104문장/30문맥 통과, 실제 게임 Screenshot Gate 필요 |
| 1 | 기반 보강·Windows 검증됨, 승격 대기 | Phase 0 통과 후 Foundation 완료 재확인 |
| 2 | Generic PoC 구현·검증됨, 실게임 Gate 대기 | 대상 게임 2종 HWND 연결·재실행 검증 필요 |
| 3 | Generic PoC 구현·검증됨, 실게임 Gate 대기 | 대상 게임 Client Capture와 정식 70ms Gate 필요 |
| 4 | Generic/Synthetic PoC 구현·CPU 검증됨, 실게임 Gate 대기 | PP-OCRv6 정확도·350ms Gate |
| 5 | Rosetta plain 기반 구현·합성 검증됨, 실게임 Gate 대기 | 실게임 번역 품질 및 구조화 보강 Gate |
| 6 | Generic/Synthetic 통합 구현·검증됨, 실게임 Gate 대기 | P95 700ms 목표 / 개별 max 1초 hard Gate |
| 7 | Generic 기반 구현·검증됨, 실게임 Gate 대기 | Profile/Multi Region 편집·저장·복원 |
| 8 | Generic 기반 구현·검증됨, 실게임 Gate 대기 | Global Hotkey 충돌·복원 |
| 9 | Generic 기반 구현·검증됨, 실게임 Gate 대기 | Overlay focus/click-through 100회 |
| 10 | Generic 기반 구현·검증됨, 실게임 Gate 대기 | Region Selector/Help Overlay |
| 11 | Generic 기반 구현·검증됨, 실게임 Gate 대기 | Context 0/1/3 및 reset |
| 12 | Generic 기반 구현·검증됨, 실게임 Gate 대기 | Progressive Stage 1/2 및 stale 0건 |
| 12A | Generic 구현·검증됨, 실 ROM Gate 대기 | melonDS GDB PoC; 실게임 Gate `NOT_EVALUATED` |
| 12B | Generic 구현·검증됨, 실게임 Gate 대기 | 자동 대사 안정화·중복/stale 억제와 실제 Client 위 영역 편집 |
| 12C | Generic 구현·focused 검증 완료, NON_GATE | OCR 글자 마스크·배경 복원·원문 교체형 Overlay; 실게임 품질 `NOT_EVALUATED` |
| 13 | Generic 구현·focused 검증 완료 | Learning DB/Event/Relation; 실제 게임 Gate와 별도 |
| 14 | Generic 구현·focused 검증 완료, 실게임 Gate 대기 | Context Cache·중복 저장 0건 |
| 15 | Generic 구현·focused 검증 완료, 실환경 Gate 대기 | Profile별 AI/Prompt/Context/Glossary snapshot과 비밀 평문 저장 0 |
| 16 | Generic 통합 구현·검증 완료, 실환경 Gate 대기 | 자동 연결→OCR→plain→Stage 1→체크→Stage 2→DB→cache 재표시 |
| 17 | Generic 구현·focused 검증 완료 | Today/달력/대화 기록/단어·표현/어려운 문장/fast latency·cache 조회 |
| 18 | Generic 기반 구현·focused 검증 완료 | BASE offline install과 FULL_LOCAL offline translation을 분리; 실제 Gate 미평가 |
| 19 | 대기 | 최종 기능·성능·안정성 Gate |

## 4. Phase 0 체크리스트

### 완료

- [x] 공유 채팅 원문 확인
- [x] 요구사항 v2.0 작성
- [x] 성능 SLO 작성
- [x] 데이터 모델 계약 작성
- [x] 20개 Phase 계획 작성
- [x] Fixture 디렉터리와 초기 JSON 형식 작성
- [x] 대상 게임: Pokémon Insurgence, Pokémon Xenoverse 확정
- [x] 품질 초기값 확정: OCR exact match 95%, JSON first-pass 95%, repair 후 99%
- [x] 번역 Rubric 90%, 중대 오역 0건, 최종 구조화 출력 실패율 1% 이하 확정
- [x] 서로 다른 합성 사전 Gate 번역 평가 104문장 동결
- [x] 합성 Context 회귀 30사례/15쌍 확장
- [x] Draft 2020-12 strict JSON Schema 3종과 의미 검증기 작성
- [x] Fixture set fingerprint와 구조 검증 통과

### 미완료

- [ ] 실제 게임 스크린샷 수집
- [ ] DIALOGUE/CHOICE/BATTLE/DESCRIPTION ROI와 OCR 정답 작성
- [ ] 저대비·외곽선·작은 글씨·검은 화면 Negative Fixture 작성
- [ ] 모든 Fixture SHA-256과 출처·사용 범위 기록
- [ ] 실제 Screenshot manifest coverage Gate 통과
- [ ] 실제 TEXT Region에 연결된 번역 정답 100문장 이상과 Rubric 검토

합성 자료는 실제 게임에서 추출한 것으로 간주하지 않는다. 현재 구조 검증은 통과했지만 실제 게임 품질 Gate를 대신하지 않으며, 상세 판정과 hash는 [Phase 0 Fixture 검증 보고서](docs/phase0-fixture-report.md)에 기록한다.

### 현재 외부 입력

일반 설치 위치, 설치 프로그램 목록, 실행 Process에서 두 대상 게임을 찾지 못했다. 다음 중 하나가 필요하다.

1. Pokémon Insurgence 또는 Pokémon Xenoverse를 창 모드로 실행한다.
2. 설치 폴더 경로를 제공한다.
3. 실제 게임 스크린샷을 `tests/fixtures/screenshots/`에 제공한다.

## 5. 미리 준비된 Phase 1/2/3/4/5 기반

이 항목들은 Phase 0 Gate를 우회했다는 뜻이 아니며, Gate 통과 후 다시 검증한다.

- Python 3.11 `.venv`
- PySide6 Main Window와 Tray
- JSON 설정 저장·복원
- 비밀 제거·회전 로그와 자원 해제
- SQLite WAL/foreign key/busy timeout
- Alembic foundation migration
- Windows capability 탐지와 비-Windows fallback
- Win32 visible window enumeration
- Process/Class/Title matcher
- Client Rect와 screen 좌표 변환
- Window DPI와 최소화 상태 조회
- 비동기 창 후보 검색과 사용자 선택 UI
- 이동·resize·DPI·최소화·복원·종료 상태 추적
- Process/Class/Title matcher 단일 일치 자동 재연결과 다중 일치 재선택
- Main Window의 게임 창 탐색 버튼 경로
- 불변 BGRA8 Capture frame, Capture Provider port와 정규화 ROI crop
- 전체 Client 기준 black-frame 감지와 위상 편향 없는 제한 샘플링
- Windows GDI Client capture, top-down 픽셀 방향, opaque alpha 정규화
- 캡처 전후 HWND·최소화·Client 크기 재검증과 Win32 자원 해제
- UI thread 밖 캡처 실행, Client 미리보기와 캡처/crop 지연 표시
- 캡처 도중 disconnect·재연결·최소화 시 stale preview 폐기
- 멱등 종료와 부분 시작 실패 자원 rollback
- 설치 wheel 내부 Alembic migration과 동시 최초 실행 직렬화
- OCR 불변 결과 모델, 전처리·Provider port와 `RecognizeText` use case
- OpenCV 확대·grayscale·contrast·threshold·sharpen 전처리와 위치 기반 line sort·정규화
- PaddleOCR 3.7 lazy adapter와 PP-OCRv6 Small/Tiny 공식 모델 쌍, capability fallback
- confidence·전처리/OCR/model-load 시간과 Gate-safe raw benchmark 계약
- 저장소에 고정한 합성 대화 두 문장 CPU 100표본에서 Small exact 100%/P95 855.0953ms,
  Tiny exact 100%/P95 329.1272ms 확인(실제 게임 Gate에는 미집계)
- localhost 전용 llama-server 실행·503 loading/200 ready health·bounded 종료 lifecycle
- OpenAI-compatible `stream=true` SSE client와 strict JSON Schema `response_format`
- WSL처럼 외부에서 관리하는 OpenAI-compatible endpoint는 앱이 시작·종료하지 않는 별도
  Provider로 취급하고 URL·model·timeout 설정과 비동기 연결 진단을 제공
- 기본 빠른 번역 모델을 Rosetta 4B Q5_K_M으로 선택하고 Region별 원문 한 문장만 보내는
  plain streaming lane을 사용한다. `response_format`과 앱 내부 ID는 보내지 않으며 검증된
  번역문에 앱 correlation을 결합한다. 요청은 `temperature=0.7`, `max_completion_tokens=64`,
  `stream=true`, `n=1`을 명시하고 길이 상한 종료를 fail-closed한다.
- duplicate JSON key·NaN·extra field 거부 Pydantic Stage 1/2 codec과 business validation
- 모델 message에는 원문·최소 문맥·학습 조건만 일반 텍스트로 전달하고 JSON schema는
  출력 `response_format`에만 사용
- Stage 1 wire 출력에서 `region_id`를 제거하고 정확한 결과 수를 검증한 뒤 앱 correlation의
  Region ID를 요청 순서대로 재결합
- app-owned item ID, request/capture/session/region/sentence/item correlation과 임시 preview
- 최대 1회 repair, 두 번째 실패 commit 0, 취소·stale Stage 1 전폐기
- 늦지만 원 correlation이 유효한 Stage 2의 Overlay 억제·DB-only commit
- 취소·stale 판정과 commit을 같은 guard 임계구역에서 처리하고 DB-first 부분 실패를 명시
- 합성 104문장 Stage 1/2 first-pass·repair replay 통과와 invalid Overlay/DB commit 0 확인

## 6. 다음 작업

Phase 0의 남은 실제 Fixture를 확보한다.

1. 대상 게임 창 연결
2. DIALOGUE/CHOICE/BATTLE/DESCRIPTION 화면 캡처
3. Client Area와 정규화 ROI 기록
4. OCR 정답과 실제 번역 정답·문맥 Label 작성
5. 실제 TEXT Region과 번역 문장 참조 연결
6. Fixture hash와 manifest 갱신
7. Fixture schema·의미·coverage 검증
8. Phase 0 전체 Gate 감사
9. 통과 시 Phase 0 완료, Phase 1을 진행 중으로 변경

### Gate 대기 중 선행 구현 범위

사용자 승인에 따라 실제 게임 Fixture 확보를 기다리는 동안 다음 기반 작업을 순서대로
진행한다. 이 작업은 Phase 0 Gate를 우회하거나 후속 Phase를 완료로 승격하지 않는다.

1. Phase 1 종료 자원, 비밀 제거 로그, 설정 경로, 설치 환경 migration을 보강한다.
2. Phase 1 관련 회귀와 전체 검증을 다시 통과한다.
3. Phase 2 창 탐색을 Qt UI thread 밖에서 실행한다.
4. 사용자가 선택한 창의 Process/Class/Title matcher를 메모리에 구성한다.
5. Client Rect, screen 좌표, DPI, 이동·resize·최소화·종료 상태를 주기적으로 갱신한다.
6. 기존 HWND가 사라지면 matcher로 재탐색하고, 단일 일치 시 자동 재연결하며 다중
   일치 시 사용자 선택을 요구한다.
7. 실제 Pokémon Insurgence와 Pokémon Xenoverse에서 연결·재실행 Gate를 최종 검증한다.
8. Phase 3 Capture Provider, Client Area 캡처, 정규화 crop, black-frame 감지와 비동기 Preview를 구현한다.
9. 일반 Windows 창에서 픽셀 방향·crop·자원 해제·단일 캡처 70ms 목표를 검증한다.
10. 대상 게임에서 GDI 캡처를 검증하고 검은 프레임이면 WGC adapter를 Phase 3에서 우선 구현한다.
11. Phase 4의 dependency-free OCR port와 결과 모델, OpenCV 전처리, 위치 기반 줄 정렬,
    정규화, confidence·지연 측정 계약을 구현한다.
12. PP-OCRv6 Small/Tiny는 lazy adapter로 연결하고 합성 화면·가짜 engine으로 구조와 실패
    경로를 검증한다. 실제 게임 Fixture의 95% exact match·P95 350ms만 정식 Gate로 집계한다.
13. Phase 4 구현·전체 회귀를 별도 커밋으로 고정한 뒤 Phase 5 LLM streaming 기반을 시작한다.
14. Phase 5는 localhost llama-server lifecycle과 OpenAI-compatible `stream=true` SSE client,
    request correlation, chunk 조립, Rosetta plain 번역 및 strict Stage 1/2 schema를 구현한다.
    빠른 번역은 Region별 원문 한 문장만 user message로 보내며 `response_format`을 생략한다.
    모델 message에는 원문·최소 문맥·학습 조건만 일반 텍스트로 보내고, 입력 JSON이나
    request/session/capture/region ID를 넣지 않는다. 출력 JSON의 Stage 1 Region은 요청 순서로
    받아 앱 correlation의 ID를 재결합한다.
15. 완성 JSON만 parse → Pydantic → business validation 순서로 검증하고 최대 1회 repair한다.
    두 번째 실패와 취소·stale Stage 1은 임시 미리보기를 제거하고 UI/DB sink에 0건 commit한다.
16. 늦지만 원래 sentence/item correlation이 유효한 Stage 2는 현재 Overlay를 갱신하지 않고
    검증된 결과만 DB sink에 전달한다.
17. 합성 104문장 fixture를 first-pass와 malformed→repair 경로로 replay하되 모델 번역 품질의
    정식 Gate 증거로 집계하지 않는다. EEVE 실측은 역사 비교 증거로 보존하고 기본 모델
    Rosetta의 plain 번역 품질·지연을 별도로 평가한다.
18. Windows 또는 WSL의 실행 파일과 GGUF가 제공되면 모델·llama.cpp hash, 실행 옵션,
    raw stream 결과를 보존하고
    first-pass 95%·repair 후 99%·invalid commit 0건을 정식 Phase 5 Gate로 판정한다.
19. 게임별 Glossary는 Profile별 불변 snapshot과 정확한 whole-phrase selector를 먼저 만들고,
    현재 문장에 실제로 일치한 최대 8항목만 Rosetta SYSTEM 뒤에 붙인다. USER는 계속 원문
    한 문장과 정확히 같게 유지하며 DB·편집 UI는 Phase 7/15에서 연결한다.
20. Rosetta 옵션과 Glossary 효과는 OPENRESEARCH의 사전 동결된 단일 변수 실험으로 비교한다.
    현재 0.7/64 요청을 baseline으로 유지하고, raw 증거 없이 관찰된 수치는 Phase Gate에 쓰지 않는다.
21. Phase 6은 명시적인 단일 `NormalizedRect`를 받는 Capture→OCR→Glossary 선택→Rosetta plain
    통합 runner를 구현한다. Phase 7 Profile Region이 연결되기 전 bootstrap의 번역 테스트는
    `0,0,1,1` 전체 Client를 사용하는 임시 Generic 경로로 명확히 표시한다.
22. stream chunk는 app correlation을 통과한 임시 번역 미리보기에만 전달하고, 취소·stale·
    검은 프레임·OCR empty/low-confidence·최종 번역 검증 실패 시 즉시 제거한다. 정상 종료와
    최종 검증을 모두 통과한 결과만 in-app 정식 결과로 표시한다.
23. Capture/crop/preprocess/OCR/model-load/glossary/first-delta/AI/validation/전체 시간을 각각
    기록한다. 합성 통합 benchmark는 별도 OPENRESEARCH `NON_GATE / NOT_EVALUATED`로 남기며,
    실제 Overlay·실게임 Fixture 없는 결과를 Phase 6의 700ms 목표나
    개별 1초 hard maximum Gate 통과로 표시하지 않는다.
24. Phase 7은 순수 Profile/Region snapshot, 저장소 port, Alembic migration과 SQLite adapter를
    구현한다. 활성 Profile은 enabled Default Region을 정확히 하나 가지며, Additional/Disabled,
    Region Type, 정규화 Client 좌표와 OCR override를 저장·복원한다.
25. 연결된 Client 캡처 위에서 Region을 추가·선택·이동·크기 조절하고, 선택 영역 OCR을
    백그라운드에서 확인한 뒤 Profile을 저장하는 비기술 Qt 편집기를 연결한다.
26. 저장된 Window matcher로 앱 재실행 뒤 단일 창을 자동 재연결하고, 다중 일치는 기존 선택
    흐름으로 돌린다.
27. Phase 8은 전역/Profile/Region 단축키와 Windows 등록·원자 교체를 연결한다.
28. Phase 9는 게임 Client 상대 Overlay, 상태 전환과 stale 화면 억제를 연결한다.
29. Phase 10은 Enabled Region snapshot 기반 Selector와 실제 단축키 도움말을 연결한다.
30. Phase 11은 Profile/session 메모리 문맥, reset과 최소 Context 전송을 연결한다.
31. Phase 12는 한 capture group에서 Default 우선으로 여러 Region의 빠른 번역을 즉시 표시하고,
    구조화 Stage 1/2 학습 카드를 백그라운드에서 보강한다. Phase 13 전에는 검증된 학습 결과를
    in-memory session sink에만 보존하며 SQLite 학습 기록 완료를 주장하지 않는다.
32. Phase 13 전에 Phase 12A `TextSource` port와 stock melonDS 1.1 GDB RSP read-only adapter를
    선행 구현했다. host는 `127.0.0.1`로 고정하고 stock server의 `INADDR_ANY`/무인증 위험을
    안내하며, JIT off/GDB on/BreakOnStartup false, CPU별 단일 client, 요청별 1~512byte read,
    exact 4-byte Game Code, Region별 주소·최대 4 pointer offset/decoder/terminator와 OCR fallback을 적용한다.
33. `OR-E-0006`은 실제 ROM/profile 원시 증거가 없는 `PLANNED / NON_GATE / NOT_EVALUATED`다.
    adapter 단위 테스트가 통과해도 실게임 정확도·지연·emulator 영향 또는 700ms/1000ms Gate
    통과로 승격하지 않는다.
34. Phase 12B는 Profile별 opt-in 자동 번역을 추가한다. OCR 경로는 100ms 간격의 작은 ROI
    시각 fingerprint를 보조 신호로 사용하되 raw 화면 안정만으로 확정하지 않고, 200~300ms
    안정 뒤 또는 움직이는 배경의 bounded fallback 시 OCR 문자열을 확인한다. melonDS 경로는
    같은 Region의 bounded direct read 문자열을 안정화하며, 새 대사 generation은 이전 번역을
    취소하고 늦은 결과를 화면에 반영하지 않는다.
35. Phase 12B 영역 편집은 실제 연결된 Client 위 별도 반투명 top-level Overlay로 제공한다.
    드래그 생성·이동·8방향 resize를 Client 정규화 좌표로 저장하고 Enter 확정/Escape 취소,
    Profile/창/HWND/PID/geometry/DPI 변경 시 fail-closed한다. 게임 프로세스에는 주입하지 않는다.
36. Phase 12B 구현 뒤 Phase 13 Learning DB/Event/Relation으로 진행해 Phase 12 메모리 결과의
    영속화 경계를 추가한다.
37. Phase 13은 migration `0009`, 단일 serial writer/UoW, fast sentence/performance, 구조화
    Stage 1 item/event, Stage 2 detail/relation/event와 사용자 체크 event를 순서대로 연결한다.
    구조화 결과는 DB 성공 뒤에만 Overlay에 반영하며 UI thread는 DB 완료를 기다리지 않는다.
    migration 왕복·schema drift, writer retry/drain, 문맥별 의미와 event 순서, runtime 종료를 포함한
    focused 회귀 54개를 통과했다. 실제 게임 Gate와 Phase 0 상태는 변하지 않는다.
38. Phase 14는 migration `0010`, canonical cache key v1, Fast/구조화 Detail의 ID-free payload,
    동일 serial writer의 lookup/upsert, 현재 correlation 재결합, 1.5초 최근 문장 중복 억제를 순서대로
    연결한다. cache 오류는 miss로 격리하고 Qt UI thread에서 DB를 호출하지 않는다.
    cache·progressive·migration·runtime focused 회귀 80개를 통과했다. 실제 cache hit P95 500ms와
    실게임 반복 화면 판정은 Fixture가 없어 `NOT_EVALUATED`이며 공식 Phase 0 상태는 변하지 않는다.
39. Phase 18은 OPENRESEARCH `OR-Q-0006`/`OR-D-0002`의 공식 자료 조사에 따라 Windows x64
    Nuitka standalone + Inno Setup per-user 설치기로 고정한다. 대용량 native/model 자산과 자식
    process 경로 때문에 onefile은 출시 형식에서 제외한다.
40. `BASE`는 네트워크 없는 설치·첫 실행·DB migration·번들 Small/Tiny OCR을 보장하지만 번역은
    외부 OpenAI-compatible endpoint가 필요하다. `FULL_LOCAL`은 재배포 승인된 Windows llama
    runtime/GGUF와 app-owned lifecycle을 실제 연결한 뒤 별도 Gate로 승격한다.
41. 먼저 strict release manifest와 immutable resource locator를 구현해 safe relative path,
    size/SHA-256, component/license/redistribution, symlink/reparse, missing/tampered/unlisted/partial
    pack을 fail-closed하고, tiny asset 결과는 `CONTRACT_ONLY / NON_GATE / NOT_EVALUATED`로 남긴다.
42. PaddleOCR는 번들 Small/Tiny det/rec directory를 명시적으로 전달해 clean cache에서 다운로드를
    금지한다. Rosetta template와 Alembic migration을 frozen resource로 포함하고 noninteractive
    packaging check에서 모델 load 없이 검증한다.
43. build/installer 스캐폴딩 뒤 실제 clean Windows user에서 Python/WSL/Paddle cache와 외부 network
    없이 BASE를 검증한다. Windows llama/GGUF 권리·자산, Authenticode identity와 clean VM 증거가
    없으면 FULL_LOCAL/서명/Offline Gate를 완료로 표시하지 않는다.
44. Phase 18 Generic 기반은 strict manifest 생성·검증 CLI, immutable resource locator, 명시적
    Small/Tiny OCR directory, packaged migration, model-load 없는 JSON packaging check, packaged
    시작 전 tree 검사와 release build eligibility 검사, FULL_LOCAL lazy app-owned lifecycle과 Windows build/Inno
    scaffold까지 연결했다. tiny/static/focused 결과는 `CONTRACT_ONLY / NON_GATE / NOT_EVALUATED`이며
    toolchain·승인 자산·서명 인증서·clean VM 증거가 없는 실제 Gate는 통과시키지 않는다.
45. build provenance는 tracked template에 자기 commit을 적는 순환 계약을 금지하고, clean HEAD와
    native tool version을 build/work 파생 metadata에 주입한다. installer는 reparse/junction 경계를
    넘을 수 있는 재귀 upgrade 삭제를 하지 않으며, 안전한 removed-file 전략과 N-1 Gate 전에는
    in-place upgrade와 `ReleaseBuild`를 모두 차단한다.
46. OCR bundle은 Small/Tiny det/rec 네 디렉터리의 `inference.json`, `inference.pdiparams`,
    `inference.yml` 정확히 12개 regular/nonzero 파일만 사용한다. build 전에 승인 revision/provenance와
    source SHA-256 asset lock을 대조하고, Nuitka 후 staging에 복사한 12개의 실제 bytes도 같은
    lock으로 즉시 재검증한다. 현재 tracked `UNSET` lock은 실제 build를 fail-closed한다.
47. explicit/frozen install root는 lexical absolute path를 보존하고 manifest 생성·검증 전에 root까지의
    기존 component에서 symlink/junction을 거부한다. FULL_LOCAL runtime/model은 각각 required
    `llama-runtime`/`rosetta-model` component가 고정 role/path namespace를 직접 소유해야 한다.
48. Profile provider 소유권은 migration `0012_phase18_ai_provider_ownership`의 fast/detail snapshot으로
    저장한다. 전역 mode가 아닌 snapshot kind만 app-owned lifecycle을 시작하며 structured worker의
    stop/stale 신호를 startup에 전달하고 종료 실패를 bounded retry한 뒤에도 worker가 남으면 DB dispose를
    금지한다. BASE/일반 개발 UI에서는 local 선택을 비활성화하고 검증된 release-eligible FULL_LOCAL
    중 exact required component ID·role/path ownership과 runtime/model/template 선언을 모두 만족하거나
    명시적 테스트 runtime이 있을 때만 허용한다. `LOCAL_BUNDLED` snapshot은 보존된 외부 Credential을
    읽거나 fast/default/detail/probe 요청에 전달하지 않는다. 이 Generic 계약도 실제 Windows
    llama/GGUF·clean VM Gate를 승격하지 않는다.
49. 사용자 승인에 따라 rollback 기준 `e782bf3`에서 `codex/integrate-inplace-overlay` 브랜치를
    만들고, 오래된 `experiment/inplace-translation-overlay` 브랜치를 통째로 병합하지 않고 Phase
    13~18 계약을 유지하는 선택 이식을 수행한다. Phase 12C는 자동 Default Dialogue의 OCR 확정
    snapshot과 line bounds가 모두 있을 때만 글자 제거 배경과 검증된 한국어를 Client 위에
    click-through/no-activate로 표시한다. 세션 단위 opt-in이며 DB migration이나 기본 카드 Overlay를
    바꾸지 않는다. cleanup 실패, direct-memory text, 빈 대사창, Profile/HWND/PID/geometry/DPI/
    correlation stale, foreground 이탈에서는 즉시 숨기고 기존 카드 Overlay로 fail-closed한다.
    합성/focused 테스트는 `NON_GATE`이며 움직이는 배경·외곽선 글꼴·mixed DPI·self-capture와 실제
    원문 제거 품질은 실게임 원시 증거 전까지 `NOT_EVALUATED`다.
50. 같은 실험 브랜치의 UI 편의 패치는 현재 구조에 맞춰 기능별로 선택 이식한다. 창 연결은 UI에서
    `번역 대상 창`으로 부르고, 이미 선택한 HWND/PID의 Title 변경은 허용하되 재연결은 exact Title 우선,
    유일 stable Process/Class 후보만 fallback하며 다중 후보는 사용자 선택으로 남긴다. 저장 Profile은
    스크롤 목록·한 줄 말줄임·선택적 PNG Client preview·확인 후 직접 삭제를 제공한다. Overlay 제어는
    현재 상태와 가능한 동작을 명시하고 `DISABLED`에서도 다시 표시할 수 있어야 한다. 메인 패널은 같은
    Profile revision/HWND/PID에서 새 요청의 진행·취소·오류가 마지막 확정 번역을 지우지 않지만 lineage
    변경과 연결 해제에서는 초기화한다. 명시적 숨김은 게임 위 surface만 즉시 제거한다. screenshot 파일
    실패는 Profile DB를 막지 않는다. PNG는 bounded thumbnail과 Profile revision을 결합하고 시작 시
    canonical orphan만 정리한다. 모든 늦은 UI 결과는 generation/lineage guard를 통과해야 한다.
    구현 결과 exact Title 우선·유일 stable fallback, 저장 Profile 스크롤 목록/한 줄 말줄임/PNG
    preview/확인 삭제, 동적 Overlay 상태 버튼, 같은 lineage의 마지막 확정 번역 복원을 연결했다.
    관련 focused 299개와 변경 Python Ruff·diff-check는 통과했지만 실제 게임·브라우저·mixed DPI의
    사용성/품질 Gate는 `NON_GATE / NOT_EVALUATED`다.
51. 사용자 실게임 관찰에 따라 Phase 12B/12C 후속 안정화 계약을 추가한다. 자동 SCREEN_OCR는
    `max(Profile threshold, 0.50)`과 Latin script evidence를 detector 전에 검사해 비 Latin/기호-only
    오인식을 AI로 보내지 않는다. `A`/`I`, reject와 blank는 연속 두 sample로 확인한다. 같은 lineage의
    마지막 확정 card는 `CHANGING`과 새 번역 대기 중 유지하고 confirmed blank 또는 lineage 변경에서만
    제거한다. 동일 card render는 no-op, stream은 latest-only로 합치고 in-place는 유효 payload를
    hide/show 없이 교체하며 visual invalidation을 debounce한다. 카드 Overlay는 전역 편집 action으로
    게임 focus를 유지한 채 이동·8방향 resize하고, DB에는 transient `EDITING`이 아닌 `VISIBLE/locked`
    geometry만 저장한다. 이 결정은 PP-OCRv6를 영어 전용 모델로 승격하거나 현재 실제 게임 증거를
    Phase Gate로 인정하지 않는다. Generic 구현 후 변경 경로 focused 182개, 전체 Ruff와 diff-check가
    통과했다. 전체 pytest의 2개 실패 중 Dashboard timeout은 단독 재실행에서 통과했고, 나머지는
    tracked canonical source 39개와 기존 기대값 29개의 선행 OPENRESEARCH 불일치다.

### 후속 LLM stream 계약

사용자 승인에 따라 Phase 5/12의 OpenAI-compatible LLM 응답은 `stream=true`로 수신한다.
HTTP 요청 envelope는 Provider 규격상 JSON이지만 빠른 번역에서 매 요청마다 달라지는 모델
`user` message는 원문 한 문장뿐이다. 짧은 고정 번역 규칙은 `system` message에 두고,
앱 내부 식별자, 입력 JSON 객체, JSON Schema와 `response_format`을 보내지 않는다. plain
번역은 `temperature=0.7`, `max_completion_tokens=64`, `stream=true`, `n=1`로 받고 정상 EOS로
끝난 번역문만 검증한 뒤 앱이 원 correlation ID를 결합한다. 게임별 용어집이 있으면 현재
원문에서 exact whole-phrase로 선택된 source/target 쌍만 같은 `system` message에 최대 8개까지
추가하며, Glossary/Profile/entry ID와 notes는 보내지 않는다. 구조화 학습 추출은 원문·최소 문맥·
학습 조건만 일반 텍스트로 전달하고 JSON Schema를 출력 `response_format`에만 사용한다.
Stage 1 모델 출력에는 `region_id`를 넣지 않고 앱이 요청 순서와 정확한 결과 수를 확인해
원 correlation ID를 결합한다.
도착한 chunk는 request ID별 임시 미리보기에만 사용하고, 완성된 JSON 전체가 Pydantic과
business validation을 통과한 뒤에만 정식 Overlay 및 DB에 commit한다. 취소된 request와
stale Stage 1은 표시·저장에서 모두 제외한다. 원래 sentence/item correlation이 유효한 늦은
Stage 2는 현재 Overlay만 갱신하지 않고 최종 검증 후 DB에 저장하며 first-token/first-preview
지연을 별도 측정한다.

## 7. 검증 단계

일상 구현에서는 변경한 모듈과 직접 연결된 테스트만 지정해 실행하고, Ruff도 우선 변경
파일에 한정한다. 아래 전체 명령 묶음은 통합 MVP, 정식 Phase Gate, 출시 후보 또는 공용
계약을 크게 바꾼 시점에 실행한다. 동일 모델 100회 이상 추론과 장시간 Windows 검증도
사전 등록한 성능·품질 판단이 실제로 필요한 시점에만 수행한다.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m pip check
git diff --check
git status --short
```

## 8. 기존 WordQuest 백업

- Git tag: `backup/wordquest-web-v5-20260818-095305`
- Git bundle: 로컬 백업 저장소에 보관
- Source ZIP: 로컬 백업 저장소에 보관
- Backup guide: 로컬 백업 저장소에 보관

백업 무결성은 생성 시 SHA-256과 `git bundle verify`로 확인했다.

## 9. 진행 기록

### 2026-08-18

- 잘못 시작한 WordQuest 웹앱을 별도 복구 가능 백업으로 고정
- 공유 채팅의 최종 계획서 v2.0과 유사 표현 요구사항 확인
- 저장소를 Windows Python/PySide6 데스크톱 앱으로 전면 교체
- Phase 0 문서와 Fixture 형식 작성
- Phase 1 Foundation 및 Phase 2 generic Window Detection PoC 사전 준비
- 로그 파일 핸들, Presenter 수명, Alembic logging 간섭 문제를 검증 중 발견해 수정
- Foundation 당시 23개 테스트와 Windows visible window enumeration 검증 통과
- 번역 평가용 합성 104문장(2 Profile × 4 Region Type 균등) 동결
- Context 회귀용 합성 30사례/15쌍 동결
- strict JSON Schema, ID·참조·hash·ROI·Stage 제한 검증기와 실패 회귀 테스트 추가
- 성능 측정의 warm-up, multi-region 3개 조건과 번역·구조화 출력 품질 Gate 수치 확정
- Phase 1 종료·로그·설정 경로·wheel migration 결함을 회귀와 함께 보강
- Phase 2 창 선택 UI, DPI/Client 좌표, 상태 추적, 종료·재연결을 UI thread 밖에서 구현
- Phase 3 Capture Provider/GDI/crop/black-frame/비동기 Preview generic PoC 구현
- 실제 일반 Windows 240x120 client 100회에서 top-down 색 방향과 generic P95 0.2ms 미만 확인
- 위 결과는 일반 창 smoke이며 대상 게임·원시 결과 보존을 요구하는 정식 Phase 3 Gate는 대기
- 오리지널 합성 게임 대화 배경과 exact-text Qt 렌더러를 non-Gate smoke 자산으로 추가
- 합성 1280x720 Client를 실제 GDI로 100회 캡처해 P95 4.6503ms, BGRA8, non-black,
  Dialogue/Choices 정규화 crop과 시각 품질 통과
- 합성 결과는 [별도 보고서](docs/synthetic-dialogue-capture-smoke.md)에 기록했으며 실제
  게임·OCR·번역 품질 Gate에는 집계하지 않음
- 실제 Windows visible window 8개에서 generic catalog/runtime smoke 통과, 대상 게임은 0개
- 실제 Windows desktop session에서 System Tray 생성과 clean shutdown smoke 통과
- 196개 전체 테스트, Ruff, 의존성 검사 통과; 실제 screenshot 0개로 Phase 0은 계속 진행 중
- Phase 4 OCR 계약·OpenCV 전처리·PP-OCRv6 Small/Tiny adapter와 benchmark 기반 구현
- [Phase 4 합성 CPU 보고서](docs/phase4-ocr-poc-report.md)에 Small/Tiny 각 100표본을 기록;
  실제 게임 95%·350ms Gate는 계속 대기
- Phase 4 반영 뒤 262개 전체 테스트, Ruff, 잠금·의존성 검사를 통과
- Phase 5 localhost SSE·strict codec·llama lifecycle·correlation·1회 repair 기반 구현
- 응답 헤더 대기 취소, 환경 프록시 우회, 자식 PID/포트 소유권, health 전체 deadline을 회귀로 고정
- 최종 상태 판정+commit 원자 경계와 DB-first `COMMIT_FAILED`/`DATABASE_ONLY` 처리 구현
- [Phase 5 합성 구조 replay 보고서](docs/phase5-structured-output-poc-report.md)에 104문장
  Stage 1/2 first-pass·repair 성공과 invalid Overlay/DB commit 0을 기록
- Phase 5 반영 뒤 367개 전체 테스트, Ruff, 잠금·의존성·diff 검사를 통과
- 작업공간에 llama-server/EEVE GGUF가 없어 실제 모델 구조 성공률·번역 품질·지연 Gate는 대기
- 이후 WSL의 EEVE 10.8B로 합성 100문장 구조 성공률을 실측하고 역사 증거로 보존했으며,
  빠른 번역 기본 모델은 Rosetta 4B Q5_K_M으로 교체
- Rosetta 고정 SYSTEM + 문장-only USER의 plain stream을 구현하고 schema·앱 ID를 제거했으며,
  공식 예시와 OpenAI-compatible 교집합인 `temperature=0.7`, `max_completion_tokens=64`를 적용
- 16개 합성 문장을 설정별 2회씩 총 96회 측정한 비보존 non-Gate 옵션 smoke와 실제 앱
  연결 진단에서 `temperature=0.7`, 64-token plain stream이 정상 동작함을 확인. 이 예비 실행은
  raw artifact를 보존하지 않았으므로 정식 성능·품질 Gate 증거에는 집계하지 않음
- 프로젝트 전용 OPENRESEARCH v0.1 원장·JSON Schema·fail-closed 검증기를 추가하고,
  Rosetta option·Glossary·700ms end-to-end 질문을 미실행 `NON_GATE / NOT_EVALUATED`
  실험 계획으로 등록
- Profile별 불변 Glossary snapshot, Unicode whole-phrase 선택, 8항목/1,024자 제한,
  prompt 안전 경계와 앱 내부 provenance를 구현. 실제 게임 용어 데이터·DB·편집 UI는 계속 대기
- 558개 전체 테스트, Ruff, 의존성·잠금·diff 검사를 통과; 실제 게임 번역 품질 Gate와
  OCR→번역→Overlay production wiring은 계속 대기
- Phase 6 단일 Region runner로 Capture→OCR→Glossary 선택→Rosetta plain stream을 연결하고,
  취소·stale·오류의 임시 미리보기 제거와 단계별 timing을 구현
- Main Window에 Phase 7 구현 전 임시 전체 Client 번역 테스트를 연결하고, 최종 HWND/PID·최소화
  재검증 뒤에만 확정 번역을 표시. 실제 Region Editor와 게임 위 Overlay는 Phase 7/9 대기
- 합성 GDI→Tiny OCR→Rosetta→메모리 benchmark commit을 OPENRESEARCH
  `OR-E-0005 / SYNTHETIC / NON_GATE / NOT_EVALUATED`로 사전 동결한 뒤 3 warm-up+
  100표본 실행. first-token P95 159.113ms, 전체 P50 687.089ms, P95 777.9584ms,
  max 893.2029ms, OCR exact/valid commit 98%, invalid commit 0건을 봉인함
- 사용자 결정으로 후속 실게임 조건의 이상적 목표를 P95 700ms, hard maximum을
  개별 요청 1초로 고정. 이 기준은 OR-E-0005 실행 후 확정됐으므로 해당
  합성 결과를 소급해 Gate 통과로 사용하지 않음
- Phase 6 구현과 합성 실험 봉인 반영 뒤 594개 전체 테스트, Ruff,
  의존성·잠금·diff 검사를 통과;
  실제 게임 Fixture와 정식 700ms 목표/1초 hard maximum/Overlay Gate는 계속 대기
- Phase 7 Profile/Region aggregate, 원자적 SQLite 저장·활성 Profile 복원, matcher 재연결,
  normalized 좌표 기반 다중 영역 편집기와 영역별 OCR 시험을 구현. 저장된 Default Region의
  ROI·OCR 옵션·Region ID를 기존 Capture→OCR→Rosetta runner에 연결하고, Profile이 없을 때만
  전체 Client fallback을 유지함. 실제 두 게임 재실행·영역 정확도 Gate와 게임 위 Overlay는 대기
- Phase 8~12는 전역 단축키 → 게임 위 Overlay → Region Selector/도움말 → Dialogue 문맥 →
  다중 Region 점진 번역 순서로 Generic 구현을 완료했다. 개발 중에는 변경 경로의 필수 테스트만
  실행했으며, 전체 회귀·실제 게임 100회 Overlay·장시간·100문장 모델 평가는 통합 MVP와 정식
  Gate에서 수행한다.
- Phase 8은 전역/Profile/Region 단축키 저장·편집, Windows RegisterHotKey 메시지 펌프,
  전체 registry 원자 교체와 rollback, Qt queued dispatch, 기본 Region 번역 action 연결까지
  Generic 구현을 완료했다. 실제 게임 focus·충돌 반복 Gate는 계속 대기한다.
- Phase 9는 Profile별 Overlay 위치·표시 모드 저장, 게임 Client 상대 좌표, no-activate/
  click-through/interactive/editing 모드, stream 임시 카드와 최종 카드, Profile·HWND·PID·
  Client geometry·DPI stale 차단을 Generic 구현했다. 실제 게임 focus 유지와 100회 반복 Gate는
  계속 대기한다.
- Phase 10은 호출 시점 Enabled Region snapshot, 1~9 선택, Default/Default+Additional 빠른 동작,
  현재 effective registry 기반 도움말과 선택 뒤 Profile·창·geometry·DPI 재검증을 Generic
  구현했다. 실제 게임 focus 유지와 반복 native 입력 Gate는 계속 대기한다.
- Phase 11은 Profile/session 메모리 문맥, Dialogue→Choice 전달, 개수·token 예산, 수동·비활성·
  Profile 전환 reset과 app ID/hash 비전송을 Generic 구현했다. 실제 게임 대화 순서 Gate는
  계속 대기한다.
- Phase 12는 한 capture group의 multi-region 빠른 번역을 Default 우선으로 실행하고 Region별
  Overlay를 즉시 표시한 뒤, 구조화 Stage 1 학습 항목과 Stage 2 상세·관련 표현 카드를 낮은
  우선순위 백그라운드 작업으로 점진 보강하도록 Generic 구현했다. 검증 결과는 Phase 13 전까지
  in-memory session sink에만 보존하므로 SQLite 학습 기록은 아직 구현되지 않았다. 실제 게임
  P95 700ms 이상적 목표·개별 1초 hard maximum과 stale/Overlay Gate는 `NOT_EVALUATED`다.
- Phase 13~15는 학습 DB/Event/Relation → cache/duplicate → Profile별 fast/detail AI,
  Prompt/Context/Glossary 편집 순서로 Generic 구현했다. migration `0009`~`0011`, 활성 설정
  snapshot 교체, Prompt/Glossary cache 격리, review-first CSV, Windows Credential Manager
  전용 API key 경계를 연결했고 Phase 15 변경 경로 128개 집중 테스트와 Ruff를 통과했다.
  외부 Rosetta Provider 품질·실제 Credential Manager·실게임 cache/지연 Gate는
  `NOT_EVALUATED`다.
- 공식 melonDS 1.1/current source와 GNU GDB RSP를 조사해 Phase 12A Text Source PoC를 Phase 13
  앞에 삽입했다. stock GDB의 `INADDR_ANY`/무인증, JIT 비호환, CPU별 단일 client, 미동작
  watchpoint, ROM별 address/decoder 필요성을 계약으로 고정하고 OCR fallback을 유지했다. 이번
  slice는 hotkey/request-time 1회 bounded read와 4-byte Game Code/per-Region binding까지만 포함하며
  지속 polling/dedupe와 full ROM identity/mapping hash/sentinel은 후속 hardening으로 분리했다.
  `OR-Q-0005`와 실행 전 `OR-E-0006`을 등록했으며 실게임 결과는 `NOT_EVALUATED`다.
