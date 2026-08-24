# 게임 기반 실시간 OCR 번역·영어 학습 프로그램 요구사항 v2.0

- 기준일: 2026-08-17
- 구현 기준 확정일: 2026-08-18
- 원본: 프로젝트 내부 기획 기록(공개 저장소에서는 제외)
- 대상: Windows 11 창 모드 영어 게임
- 기준 하드웨어: RTX 3060 12GB
- 우선 검증 게임: Pokémon Insurgence, Pokémon Xenoverse

이 문서는 공유 채팅의 최종 계획서 v2.0과 후속 “비슷한 단어·표현” 요구사항을 하나의 구현 기준으로 병합한다. 충돌 시 v2.0이 v1.3보다 우선하며, 후속 유사 표현 요구사항은 Stage 2의 정식 MVP 요구사항으로 취급한다.

## 1. 제품 목표

사용자는 게임 영어를 먼저 직접 읽고 필요한 순간에만 번역을 요청한다. 앱은 번역 대상 창과 지정 OCR 영역을 캡처하고 문맥을 반영해 번역하며, 사용자가 실제로 몰랐다고 선택한 단어·표현만 문장·게임·세션·날짜와 함께 축적한다.

필수 사용자 흐름:

1. 창 Profile 자동 연결 및 정규화된 OCR Region 복원
2. 사용자 Hotkey 입력
3. 지원되는 Text Source 선택: 일반 게임은 Capture/OCR, 검증된 melonDS ROM은 선택적 read-only GDB
4. Rosetta plain 빠른 번역을 즉시 표시
5. Context Build와 구조화 학습 항목 보강을 번역 표시와 분리해 실행
6. 사용자가 모르는 항목을 즉시 체크
7. Stage 2 상세 설명·유사 표현·뉘앙스 차이를 백그라운드 생성
8. 현재 문장과 일치할 때만 Overlay 카드 갱신
9. 문장, 항목, 관계, 사용자 Event, 성능 Metric을 SQLite에 저장
10. 같은 문장 재등장 시 문맥 인식 Cache로 빠르게 표시

## 2. 확정 기술 스택

| 영역 | 기술 |
|---|---|
| 언어 | Python 3.11 |
| GUI/Overlay | PySide6 / Qt Widgets + 필요한 Win32 extended styles |
| Windows 제어 | pywin32 + ctypes |
| Process | psutil |
| 이미지 | OpenCV contrib 4.10 + Pillow |
| OCR | PaddleOCR >=3.7,<4, PP-OCRv6 Small/Tiny |
| 선택적 Emulator Text Source | melonDS 1.1 stock GDB RSP, loopback request-time bounded read |
| 로컬 AI | llama.cpp `llama-server.exe` |
| 기본 빠른 번역 모델 | YanoljaNEXT-Rosetta-4B-2511 Q5_K_M GGUF |
| 외부 AI | OpenAI-compatible HTTP provider |
| HTTP/검증 | httpx + Pydantic |
| DB | SQLite + SQLAlchemy 2 + Alembic |
| 테스트 | pytest + pytest-qt |
| 패키징 | pyside6-deploy/Nuitka, Windows installer |

MVP에서 Windows Service, kernel driver, DLL injection, DirectX hook은 사용하지 않는다.
Phase 12A의 melonDS “engine hook”은 프로세스 주입이 아니라 emulator가 제공하는 GDB 서버를
통한 요청 시점의 bounded guest-memory read다.

## 3. 기능 요구사항

### WIN — 번역 대상 창 관리

- `WIN-001` Process name, Window class, Title pattern을 함께 사용해 창을 식별한다.
- `WIN-002` HWND, PID, Client Rect, Client-to-screen 좌표를 제공한다.
- `WIN-003` 이동, Resize, DPI, 최소화, 종료를 감지한다.
- `WIN-004` 번역 대상 창 재실행 시 Profile을 자동 재연결하고 다중 일치 시 선택을 요청한다.
- `WIN-005` UI 명칭은 게임에 한정하지 않고 `번역 대상 창`으로 통일한다. 이미 선택한 HWND/PID는
  Process/Class stable identity가 같으면 페이지·게임 상태에 따른 Title 변경을 허용한다. 재연결 후보는
  exact Title을 먼저 선택하고, exact가 없을 때 stable identity 후보가 정확히 하나인 경우에만 자동
  fallback한다. 여러 stable 후보가 있으면 잘못 연결하지 않고 사용자 선택을 요청한다.

### PROFILE — 창 Profile과 Region

- `PROFILE-001` Profile은 Window matcher, Region, AI, Prompt, Glossary, Context, Hotkey, Overlay 설정을 소유한다.
- `PROFILE-002` 저장 Profile은 스크롤 가능한 목록에서 모두 조회할 수 있어야 하며 긴 이름·창 제목은
  한 줄 말줄임으로 표시한다. 각 항목은 저장 시점의 Client screenshot 예시를 선택적으로 보관·표시하되
  preview는 UI decode 상한 안의 thumbnail과 Profile revision metadata로 저장한다. 누락·손상·크기 초과·
  revision 불일치는 예시 없음으로 처리하고 Profile 조회와 번역 실행을 막지 않는다.
- `PROFILE-003` 저장 Profile은 목록에서 선택해 확인 후 삭제할 수 있다. DB 삭제 성공이 기준이며 연결된
  screenshot preview 정리는 best-effort로 수행한다. 다음 시작에는 canonical preview 파일만 현재 Profile
  ID 집합과 대조해 orphan을 재정리하고, 삭제 중인 Profile의 늦은 UI 결과는 폐기한다.
- `REGION-001` Profile당 Default Region은 정확히 하나다.
- `REGION-002` Additional Target Region은 0개 이상이며 Default와 중복되지 않는다.
- `REGION-003` Disabled Region은 모든 자동 번역 대상에서 제외한다.
- `REGION-004` Region 좌표는 번역 대상 창 Client Area 기준 0~1 정규화 좌표로 저장한다.
- `REGION-005` Region별 Type, OCR/preprocess override, Context, quick hotkey, overlay anchor를 지원한다.
- `REGION-006` Type은 DIALOGUE, CHOICE, BATTLE, DESCRIPTION, MENU, CUSTOM이다.

### ACTION/HOTKEY — 번역 동작

- `ACTION-001` Default Region 번역
- `ACTION-002` Default + Additional 번역
- `ACTION-003` Region Selector에서 특정 Region 1회 번역
- `ACTION-004` 모든 Enabled Region 번역
- `ACTION-005` Dialogue Context Reset
- `HOTKEY-001` 모든 주요 Action은 사용자 지정 가능하다.
- `HOTKEY-002` 내부 중복, Windows 등록 실패, global/profile override 충돌을 즉시 표시한다.
- `HOTKEY-003` 변경 사항은 재등록되고 Shortcut Help Overlay에 즉시 반영된다.
- `HOTKEY-004` 전역 binding 위에 Profile binding을 action별로 덮어쓴다. Profile의 disabled
  binding은 같은 action의 전역 binding도 명시적으로 가리며, 유효 registry 전체를 검증한 뒤
  native 등록을 원자 교체한다. 일부 등록 실패 시 이전 registry로 복구한다.
- `HOTKEY-005` MVP action registry는 Default 번역, Default+Additional 번역, 모든 Enabled
  번역, Region Selector, Context Reset, Overlay 표시 전환, Overlay 상호작용 전환,
  Shortcut Help와 Profile Region 직접 번역을 포함한다. Region 직접 binding은 Profile에만
  속하며 삭제되거나 disabled된 Region을 가리킬 수 없다. 앱 action ID와 Profile/Region ID는
  모델에 전달하지 않는다.
- `HOTKEY-006` 카드 번역창의 `EDITING` 진입·종료는 별도 전역 action으로 제공하고 기본 chord는
  `Ctrl+Alt+Shift+M`으로 한다. 게임이 foreground인 동안 호출해도 focus를 빼앗지 않으며, 다시
  호출하면 `VISIBLE` click-through로 복귀한다. action은 effective registry, 설정 UI, Shortcut Help,
  native 등록과 DB 제약에서 같은 식별자를 사용한다.

### CAPTURE/OCR — 화면 획득과 OCR

- `CAP-001` CaptureProvider 포트 뒤에 구현을 격리한다.
- `CAP-002` MVP는 보이는 Client Area 캡처를 사용하고 검은 화면이면 WGC 전환 Gate를 실행한다.
- `CAP-003` 창 이동 후에도 Region crop이 정확해야 한다.
- `OCR-001` Small은 정확도, Tiny는 지연 최적화용으로 제공한다.
- `OCR-002` 확대, grayscale, contrast, threshold, sharpen, confidence threshold를 Profile별 저장한다.
- `OCR-003` OCR 결과는 위치순 line sort 후 공백·줄바꿈·문장부호를 정규화한다.
- `OCR-004` Region preview에는 원문, confidence, capture/preprocess/OCR 시간을 표시한다.
- `OCR-005` 영어 게임의 자동 `SCREEN_OCR` 경로는 `max(Profile threshold, 0.50)`을 모든 포함 line에
  적용한 뒤 NFKC 기반 English-script gate를 통과해야 한다. 모든 Unicode letter가 Latin 계열이고
  일반 candidate에는 정규화 전 원문 자체의 실제 Latin letter가 최소 두 개 있어야 하며,
  Han/Kana/Hangul/Cyrillic 등 비 Latin letter나 숫자·기호-only 결과는 번역 후보로 사용하지 않는다.
  `TM` 등으로 NFKC 확장되는 호환 기호는 Latin evidence가 아니다. `Pokémon` 같은 Latin 확장 문자와
  영어 문장부호는 허용하고 한 candidate의 일부 비 Latin line만 조용히 제거하지 않는다. 단독 영어
  단어 `A`/`I`는 mean confidence 0.90 이상인 같은 결과가 두 OCR sample에서 확인될 때만 허용한다.
  이 gate는 자동 감시에만 적용하고 Region OCR preview의 원시 결과와 검증된 direct text source는
  바꾸지 않는다. 새 Profile의 OCR threshold 기본값도 0.50으로 한다.

### TEXT SOURCE — 선택적 melonDS 게스트 텍스트 획득

- `TSRC-001` application의 `AcquireRegionText`가 optional `TextSourceProvider`와 기존
  Capture/OCR 경로를 선택한다. raw guest-memory 구현은 port 뒤에 격리하고, melonDS 경로를 쓸 수
  없으면 기존 Capture/OCR가 기본 fallback이며 두 경로의 결과 provenance와 성능 metric을 섞지 않는다.
- `TSRC-002` Phase 12A 지원 기준은 stock melonDS 1.1이며 최소 호환선은 GDB가 처음 배포된 1.0이다.
  사용자는 JIT를 끄고 GDB stub을 켜며 `Break on startup=false`로 둔다. 기본 포트는 ARM9 `3333`,
  ARM7 `3334`이고 대사 profile이 명시하지 않으면 ARM9만 사용한다.
- `TSRC-003` stock GDB 서버는 `INADDR_ANY`에 bind하고 인증을 제공하지 않으므로 앱은 host를
  `127.0.0.1`로 고정하고 non-loopback 입력을 거부한다. UI는 Windows Firewall inbound 차단과
  신뢰할 수 없는 네트워크에서의 위험을 알리며 포트 변경을 인증 수단으로 표현하지 않는다.
- `TSRC-004` CPU별 서버는 한 클라이언트만 수용하므로 앱은 endpoint/CPU별 persistent client 하나를
  소유하고 같은 포트의 일반 debugger와 동시 사용을 지원하지 않으며 번역 요청을 직렬화한다. 연결 시
  checksum을 검증하고 `qSupported` 뒤 `QStartNoAckMode`로 전환한 다음 즉시 continue(`vCont;c`)로
  게임 실행을 유지한다. 요청 시 내부 interrupt로 잠깐 멈춰 bounded read를 마치고 반드시 continue하며,
  종료 시 `D`로 detach한다. timeout과 reconnect는 UI thread 밖에서 처리한다.
- `TSRC-005` application port는 decode된 text와 read timing만 반환하고 raw guest bytes를 노출하지
  않는다. transport 내부의 handshake, interrupt/continue와 detach 외에 `M`/`X` memory write,
  `P` register write, `Z` breakpoint/watchpoint,
  reset/restart 명령을 만들거나 노출하지 않는다. Phase 12A는 번역 요청마다 Region binding의
  bounded acquisition transaction을 한 번만 수행하고, 최종 text `max_bytes` 1~512를 256byte 이하
  RSP chunk로 나눠 checksum·응답 길이를 검증한다. identity와 pointer 해석에 필요한 작은 read는
  같은 transaction 안에서만 허용한다.
- `TSRC-006` direct melonDS Region의 `expected_game_identity`는 필수이며 더 넓은 ROM title/identity가
  아니라 정확한 4-byte NDS header Game Code(`[A-Z0-9]{4}`)다. ARM9 mirror `0x027FFE0C`의
  4byte와 매 요청 exact 비교하고 누락·불일치 시 대사 메모리를 읽기 전에 fail-closed한다.
- `TSRC-007` Region binding은 `ARM9`/`ARM7`, 주소 `0x02000000..0x02FFFFFF`, 최대 4개의
  signed pointer offset, `max_bytes` 1~512, decoder `ascii-nul`/`utf8-nul`/`utf16le-nul`, 1~8byte
  terminator와 OCR fallback 여부를 strict하게 검증한다. 산술 overflow, null/out-of-range pointer,
  범위 이탈, 비허용 decoder와 malformed terminator는 요청 전에 거부한다.
- `TSRC-008` stable 1.1과 2026-08-22 현재 upstream의 watchpoint는 대사 변경 이벤트로 신뢰하지
  않는다. 수동 번역은 요청 시 Region별 bounded read 한 번만 수행한다. Phase 12B의 명시적
  Profile opt-in 자동 번역만 같은 검증된 Region binding을 100ms 이상 간격으로 polling하며,
  전체 RAM scan·주소 discovery·write/watchpoint는 계속 금지한다. full identity(ROM version/header
  CRC), mapping hash, sentinel과 developer snapshot/diff는 `OR-E-0006` 또는 별도 후속 hardening을
  먼저 동결한 뒤 구현한다.
- `TSRC-009` 연결 실패, 다른 debugger 점유, Game Code/Profile 불일치, 안전 범위 위반,
  빈 값·decode 실패는 명시 상태로 반환하고 해당 요청을 Capture/OCR fallback으로 보낸다. fallback도
  실패하면 기존 `ERR-001` 계약대로 종료하며 잘못 읽은 bytes를 번역하지 않는다.
- `TSRC-010` 이 기능은 범용 대사 추출을 주장하지 않는다. ROM별 주소와 decoder가 필요하고,
  프로세스 주입, DLL, host `ReadProcessMemory`, memory write는 MVP 범위 밖이다. 실제 ROM 정확도,
  request-time read의 영향과 전체 700ms/1000ms 목표는 `OR-E-0006` 실행 전까지 `NOT_EVALUATED`다.

### CONTEXT/PROMPT — 문맥과 Prompt

- `CTX-001` 이전 문장 수는 0~10, 기본 3이다.
- `CTX-002` 기본 token budget은 700, 최대 1200이다.
- `CTX-003` DIALOGUE는 기본 ON, CHOICE는 직전 Dialogue를 참조하고 BATTLE/DESCRIPTION/MENU는 기본 OFF다.
- `CTX-004` Session 변경, 사용자 Reset, 선택적 비활성 시간 초과 시 Context를 초기화한다.
- `CTX-005` 중복 OCR 문장은 Context에 반복 삽입하지 않는다.
- `CTX-006` 빠른 번역의 선택 Context는 Rosetta `system` instruction의 제한된 context block에만
  넣고 현재 OCR 원문은 유일한 동적 `user` message로 유지한다. Profile/session/region/sentence
  ID와 입력 JSON 객체는 Context block에 넣지 않는다.
- `CTX-007` context hash와 선택된 문장 수·token 추정·reset 사유는 앱 내부 provenance로
  보존한다. hash는 Profile, session, 정책 version과 실제 선택된 정규화 문맥에 귀속하며 모델
  wire에는 보내지 않는다.
- `PROMPT-001` 구조화 학습 보강 prompt는 Internal prompt, stage prompt, user prompt, region
  instruction, glossary, context, current text 순으로 구성한다. plain 빠른 번역은 `AI-007`의
  USER 문장-only 계약과 선택된 Glossary SYSTEM block을 우선한다.
- `PROMPT-002` 고유명사는 현재 Profile의 관련 glossary를 우선하고 학습 항목에서 제외한다.
  빠른 번역에는 전체 Glossary가 아니라 현재 원문에서 정확히 일치한 source/target 쌍만 보낸다.
- `PROMPT-003` Prompt/schema/glossary version을 cache key와 request 기록에 포함한다.
- `PROMPT-004` 빠른 번역의 동적 user message에는 원문 한 문장만 전달한다. 구조화 학습
  보강의 `messages`에는 원문, 최소 문맥, 학습 항목 조건만 일반 텍스트로 전달한다.
  request/session/capture/region ID와 입력 JSON 객체는 어느 경로에도 보내지 않는다.
  OpenAI-compatible HTTP envelope와 출력 제약용 `response_format`은 이 규칙의 입력 JSON에
  해당하지 않는다.

### AI PROVIDER — 로컬 모델과 구조화 스트림

- `AI-001` 앱이 시작한 `llama-server.exe`만 소유·종료하며 localhost에만 bind한다. 실행 파일,
  GGUF, 명시적 인자를 검증하고 `/health`의 loading/ready·조기 종료·timeout을 구분한다.
- `AI-001A` WSL 또는 사용자가 별도로 실행한 OpenAI-compatible endpoint는 외부 Provider로
  취급해 앱이 프로세스를 시작·종료하지 않는다. 평문 HTTP는 loopback 주소만 허용하고,
  URL·model·timeout을 검증하며 API key는 JSON 설정에 저장하지 않는다.
- `AI-001B` app-owned 여부는 URL 추측이나 전역 설정이 아니라 요청 snapshot의 Provider kind로
  결정한다. Profile fast/detail 설정은 `LOCAL_BUNDLED` 또는 `OPENAI_COMPATIBLE`을 각각 저장하며,
  같은 loopback URL이라도 외부 kind이면 사용자가 소유한 process를 시작·종료하지 않는다.
  `LOCAL_BUNDLED` snapshot은 전환 전 외부 Credential target을 보존할 수 있지만 그 비밀을 읽거나
  OpenAI-compatible 요청의 API key/Authorization으로 전달해서는 안 된다.
- `AI-002` OpenAI-compatible chat 요청은 `stream=true`, `n=1`을 사용한다. Rosetta 빠른 번역은
  `temperature=0.7`, `max_completion_tokens=64`를 명시하고 `response_format`을 보내지 않으며,
  모델 출력도 번역문 plain text로 받는다. 구조화 학습 추출 요청만 stage별 strict JSON Schema
  `response_format`을 사용한다. SSE reasoning/role/usage chunk는 번역문이나 구조화 결과에
  조립하지 않는다. 토큰 상한으로 끝난 `finish_reason=length` 응답은 완성 번역으로 승인하지 않는다.
- `AI-003` HTTP/SSE 오류, 조기 EOF, malformed event, 응답 크기 초과와 사용자 취소를 구분하고
  취소 시 response를 즉시 닫는다. 오류·로그에는 Authorization, prompt, 원문을 포함하지 않는다.
- `AI-004` JSON은 중복 key와 NaN/Infinity를 거부하고 extra field를 허용하지 않는다. strict
  parse·Pydantic·business validation 중 하나라도 실패하면 최대 1회 repair한 뒤 fail-closed한다.
- `AI-005` 외부 Provider 연결 진단은 UI thread 밖에서 빠른 번역 방식으로 실행하고 transport
  연결, 첫 stream chunk, 완성 번역문의 plain validation과 각 지연을 구분해 표시한다.
  종료·취소 시 대기 중인 응답을 닫고 늦은 결과는 UI에 반영하지 않는다.
- `AI-006` JSON Schema는 구조화 학습 추출의 출력 형식을 제한하는 `response_format`에만
  전달한다. 빠른 번역 요청에는 schema와 `response_format`을 보내지 않는다. 같은 schema,
  correlation 또는 앱 내부 식별자를 prompt message에 중복 삽입하지 않는다.
- `AI-007` 빠른 번역의 짧은 고정 번역 규칙은 `system` message에 두고, 매 요청에서
  달라지는 `user` message는 번역할 원문 한 문장과 정확히 같아야 한다. 출력은 비어 있지 않음,
  크기 상한, 한국어 포함, 원문 그대로 복사 아님, template token 미노출을 검증한 뒤 앱 소유
  correlation과 결합한다. 샘플링을 조정할 때는 `temperature`와 `top_p`를 동시에 바꾸지 않고,
  OpenAI 표준이 아닌 llama.cpp 확장 옵션은 Provider 전용 설정으로 분리한다. 선택된 게임
  용어 데이터는 같은 `system` message의 고정 번역 규칙 뒤에만 추가할 수 있으며 entry/Profile/
  Glossary ID와 notes는 모델에 보내지 않는다.

### GLOSSARY — 게임별 용어 선택

- `GLOSS-001` 한 Game Profile은 한 시점에 하나의 immutable Glossary snapshot을 사용한다.
  Snapshot은 `glossary_id`, `profile_id`, 단조 증가 version, normalization version과 entry를
  포함하며 요청 도중 변경하지 않는다.
- `GLOSS-002` source matching은 Unicode NFKC, whitespace collapse, entry별 case 정책과
  whole-word/whole-phrase 경계를 사용한다. fuzzy·stemming·regex 추측은 MVP에서 사용하지 않고
  변형은 명시적인 alias entry로 관리한다.
- `GLOSS-003` 같은 snapshot의 정규화 source 중복은 거부한다. 겹치는 후보는 더 긴 phrase,
  높은 priority, 안정적인 entry ID 순으로 선택한다.
- `GLOSS-004` 빠른 번역은 현재 원문에서 일치한 서로 다른 최대 8항목과 1,024자 이내의
  `source -> target` block만 SYSTEM에 넣는다. USER 원문은 byte-for-byte 그대로 유지하고,
  미일치 항목·notes·내부 ID는 보내지 않는다.
- `GLOSS-005` source/target의 개행·제어 문자·Provider template token, Glossary delimiter,
  prompt line syntax와 제한된 instruction-like prefix를 거부한다. 외부 import 자료는 사용자가
  검토하기 전 활성화하지 않고 재배포 권리가 불명확한 게임 파생 자료는 `LOCAL_ONLY`로 취급한다.
- `GLOSS-006` Glossary가 없거나 일치 항목이 없으면 기존 plain 요청 message와 동일해야 한다.
- `GLOSS-007` add/update/delete/import는 같은 transaction에서 version을 한 번 증가시키며,
  실행 중인 Profile은 worker에서 완성된 snapshot을 원자 교체한다.
- `GLOSS-008` cache/request 기록에는 Glossary ID/version, normalization version과 선택 항목
  fingerprint를 포함해 Profile 간 또는 version 간 결과가 섞이지 않게 한다.

### PIPE — Progressive Translation

- `PIPE-000` 빠른 번역은 Region별 한 요청으로 실행하고 plain 번역문을 먼저 표시한다.
  여러 Region의 결과 연결은 모델 ID나 출력 배열이 아니라 앱 correlation으로 처리한다.
- `PIPE-001` Stage 1은 자연스러운 번역과 최대 4개의 핵심 단어·표현 및 짧은 뜻만 반환한다.
- `PIPE-002` 여러 단어가 하나의 뜻이면 표현 전체를 우선한다.
- `PIPE-003` Stage 1에는 상세 설명, 예문, CEFR, 빈도, 유사 표현을 넣지 않는다.
- `PIPE-004` Stage 1 전체 응답이 검증에 성공한 직후 Overlay와 DB에 부분 결과를 반영한다.
- `PIPE-005` Stage 2는 Stage 1을 수정하지 않고 `item_id`별 상세 설명 1~2문장을 추가한다.
- `PIPE-006` Stage 2 실패는 Stage 1 결과를 제거하거나 지연시키지 않는다.
- `PIPE-007` Stage 2는 항목별 관련 항목을 최대 2개 생성한다.
- `PIPE-008` MVP 관계는 `NEAR_SYNONYM`, `ALTERNATIVE_EXPRESSION`만 허용한다.
- `PIPE-009` 관련 항목은 짧은 뜻과 원 항목과의 뉘앙스 차이 한 문장을 포함하고 예문은 제외한다.
- `PIPE-010` 고유명사, 지나치게 드문 표현, 문맥 무관 항목은 관련 항목에서 제외한다.
- `PIPE-011` OpenAI-compatible LLM 요청은 `stream=true`를 사용하고 번역 응답을 도착 순서대로 조립해 임시 미리보기를 갱신한다.
- `PIPE-012` Stage 1 모델 출력에는 `region_id`를 포함하지 않는다. 모델은 입력 Region과 같은
  순서로 결과만 반환하고, 앱이 정확한 결과 수를 검증한 뒤 원래 correlation의 `region_id`를
  위치별로 결합한다.
- `PIPE-013` Phase 6 단일 기본 영역 runner는 UI thread 밖에서 Client capture, 지정 ROI crop,
  OCR, 현재 문장 Glossary 선택, Rosetta plain 번역을 순서대로 실행한다. Phase 7 Profile Region이
  연결되기 전 bootstrap의 전체 Client ROI는 Generic 테스트 전용이며 실제 게임 기본 영역으로
  저장하거나 Gate 증거로 간주하지 않는다.
- `PIPE-014` 취소·stale·최소화·검은 프레임·capture 오류·OCR empty/low-confidence/error·
  번역/correlation/provider 오류를 명시 상태로 반환하고, 앞 단계가 성공하지 않으면 뒤 단계를
  호출하지 않는다. 오류 결과와 로그에는 OCR 원문이나 모델 응답 원문을 포함하지 않는다.
- `PIPE-015` plain stream의 첫 유효 chunk와 누적 text는 app correlation을 통과한 임시
  in-app 미리보기에만 전달한다. 취소·stale·오류·최종 검증 실패 시 미리보기를 제거하며,
  정상 EOS와 최종 validation 뒤 같은 HWND/PID·비최소화 상태를 재확인한 결과만 확정 표시한다.

빠른 번역 lane의 wire 출력은 JSON이 아닌 검증 대상 plain Korean text다. 아래 Stage 1/2
schema는 번역 표시를 막지 않는 후속 학습 항목 추출 lane에만 사용한다.

Stage 1 schema:

```json
{"regions":[{"translation":"...","items":[{"item_id":"uuid","kind":"expression","surface_text":"give up","meaning":"포기하다"}]}]}
```

Stage 2 schema:

```json
{"details":[{"item_id":"uuid","surface_text":"give up","explanation":"...","related_items":[{"surface_text":"stop trying","meaning":"시도를 그만두다","relation":"ALTERNATIVE_EXPRESSION","difference":"행동을 중단한다는 뜻을 더 직접적으로 나타낸다."}]}]}
```

### SCHED/CORRELATION — 우선순위와 Race 방지

- `SCHED-001` 우선순위는 Stage 1, 사용자 상세 분석, 자동 Stage 2, 보고서 순이다.
- `SCHED-002` Stage 2는 Stage 1 queue가 비어 있을 때만 실행한다.
- `SCHED-003` 중복 Stage 2 요청을 방지한다.
- `SCHED-004` 한 capture group의 빠른 번역은 Default Region을 먼저, Enabled Additional
  Region을 Profile 저장 순서대로 처리하고 검증된 Region별 결과를 즉시 표시한다. 사용자 새
  번역 요청은 남은 Additional/구조화 보강보다 우선하며 기존 group을 취소한다.
- `CORR-001` request, capture group, sentence, region, session, item ID를 앱이 생성한다. 이 중
  request/capture group/sentence/region/session ID는 모델 입력과 출력에 맡기지 않고 앱 내부
  correlation에만 유지한다.
- `CORR-002` 늦은 Stage 2의 sentence ID가 현재 Overlay와 다르면 DB에만 저장한다.
- `CORR-003` 새 Stage 1은 진행 중인 낮은 우선순위 작업보다 먼저 처리되어야 한다.
- `CORR-004` 모든 stream chunk는 request, capture group, sentence, region, session, stage ID에 귀속한다. 취소된 request와 stale Stage 1의 chunk는 조립, 임시 UI, 정식 결과, DB에서 모두 폐기한다.
- `CORR-005` 이미 시작된 Stage 2가 현재 Overlay보다 늦어져도 원래 sentence/item correlation이 유효하면 조립과 최종 검증을 완료한다. 현재 Overlay 갱신은 억제하고 검증된 결과만 `CORR-002`에 따라 DB에 저장한다.
- `CORR-006` 취소·stale·Overlay 현재성 판정과 최종 commit 시작은 scheduler의 같은 원자 경계에서 처리한다. 검증된 결과는 DB에 먼저 저장하며, DB 실패 시 Overlay를 갱신하지 않고, Overlay 실패 시 이미 저장한 DB 결과를 유지한 채 `DATABASE_ONLY`로 구분한다.

### VALIDATION — 구조화 출력

- `VAL-001` JSON constraint → parse → Pydantic → business validation 순으로 검증한다.
- `VAL-002` Stage 1 wire 결과의 Region 수·순서, item ID, item 수, 비어 있지 않은 번역,
  관련 ID, relation allowlist를 검증한다. Region ID는 모델 값으로 검증하지 않고 검증된
  wire 결과에 앱 소유 correlation ID를 결합한다.
- `VAL-003` 잘못된 응답은 최대 1회 repair/retry한다.
- `VAL-004` 계속 실패하면 잘못된 구조를 UI/DB에 넣지 않고 명시적 fallback/error를 사용한다.
- `VAL-005` stream chunk는 확정 데이터가 아니다. 완성된 응답 전체가 JSON parse, Pydantic, business validation을 통과한 뒤에만 정식 Overlay와 DB에 commit하며, 실패한 임시 미리보기는 제거하고 오류 상태로 전환한다.

### OVERLAY — 화면 표시

- `OVR-001` Always-on-top, frameless, no-activate, click-through를 기본으로 한다.
- `OVR-002` HIDDEN, VISIBLE, INTERACTIVE, EDITING, DISABLED 상태를 명시적으로 전환한다.
- `OVR-003` Stage 1을 즉시 표시하고 Stage 2를 카드 단위로 점진 갱신한다.
- `OVR-004` 관련 항목은 작은 Overlay에서 접고 Study View에서 펼친다.
- `OVR-005` Large 3~4열, Medium 2열, Small 1열, 매우 좁으면 접힘/Carousel로 반응한다.
- `OVR-006` 개별/전체 ON·OFF, 위치·크기·투명도·잠금을 Profile별 저장한다.
- `OVR-007` VISIBLE 상태에서는 게임 입력을 통과시키고 INTERACTIVE에서만 항목 선택을 받는다.
- `OVR-008` Overlay 위치는 현재 게임 Client의 screen rect와 Profile의 정규화 설정으로 매번
  계산한다. 창 이동·Resize·DPI·최소화·종료 또는 correlation stale이면 늦은 화면 갱신을
  폐기하고, Overlay 표시 때문에 게임 focus를 빼앗지 않는다.
- `OVR-009` OCR·모델에서 온 문자열은 임시/확정 상태 모두 plain text로만 표시한다.
- `OVR-010` Overlay 표시·상호작용 버튼은 현재 상태에 맞는 동적 문구와 상태 설명을 제공하고,
  `DISABLED`에서도 표시 버튼으로 다시 켤 수 있어야 한다. 적용 실패는 성공처럼 보이지 않게 명시한다.
- `OVR-011` 메인 번역 패널은 같은 Profile revision과 HWND/PID lineage에서 새 요청이 진행·취소·
  실패하더라도 마지막으로 확정된 번역을 유지한다. 다른 Profile/revision, HWND/PID 변경 또는 연결
  해제에서는 패널을 초기화하며 늦은 요청이 새 lineage의 결과를 복원하지 못하게 한다. 명시적 Overlay
  숨김은 게임 위 surface를 즉시 제거하되 메인 패널의 확정 기록까지 지울 필요는 없다.
- `OVR-012` 같은 Overlay view와 같은 Client geometry의 반복 render는 widget tree, native style,
  visibility와 z-order를 갱신하지 않는다. geometry만 바뀌면 기존 card widget을 유지한 채 위치만
  갱신하고, streaming preview는 첫 delta를 즉시 표시한 뒤 latest-only 50ms 이하 주기로 합쳐 그린다.
- `OVR-013` 카드 번역창 `EDITING`은 가운데 drag 이동과 보이는 테두리·모서리의 8방향 resize를
  제공한다. 편집 mode는 세션 상태로만 유지하고 release 때 정규화 rect를 `VISIBLE/locked` snapshot으로
  저장한다. 원문 교체 surface는 배경 pixel과 정렬되어야 하므로 독립 이동·resize하지 않으며 위치는
  Default Dialogue Region 편집으로만 바꾼다.

### SELECTOR — Region Selector와 도움말

- `SELECT-001` Selector는 호출 시점의 Enabled Region을 Default 우선·Profile 저장 순서로
  snapshot하고 1~9 번호로 한 Region을 1회 번역한다. Selector가 닫힌 뒤 늦은 키 입력이나
  Profile revision이 바뀐 결과는 폐기한다.
- `SELECT-002` Selector에는 현재 유효 단축키를 기준으로 Default, Default+Additional,
  All Enabled, Context Reset, Overlay/상호작용/카드 위치·크기 편집 전환을 표시한다. Shift는 Default
  빠른 동작, Ctrl은 Default+Additional 빠른 동작으로 안내하며 실제 action registry와 별도
  하드코딩하지 않는다.
- `SELECT-003` Profile 영역 편집기는 연결된 번역 대상 창 Client 위에 별도 반투명 top-level Overlay를
  띄워 사각형 생성·이동·8방향 resize를 지원한다. 좌표는 Client 기준 0~1로 변환하고 Enter 확정,
  Escape 취소를 제공하며 Profile revision, HWND/PID, Client geometry 또는 DPI가 바뀌면 저장하지 않는다.
  편집 Overlay는 번역 대상 프로세스에 주입하지 않고 캡처 직전에는 화면에서 제거한다.

### AUTO — 자동 대사 감지와 번역

- `AUTO-001` 자동 번역은 Profile별 명시적 opt-in이며 enabled Default Region만 감시한다. 연결 해제,
  최소화, Profile 변경, 영역 편집, 앱 종료 시 즉시 일시정지한다.
- `AUTO-002` OCR 경로는 기본 100ms 간격으로 저장 ROI만 캡처하고 작은 시각 fingerprint를 OCR
  호출 억제용 보조 신호로만 사용한다. 시각 변화 자체를 새 대사로 확정하지 않으며, 기본 250ms
  안정 뒤 OCR하고 배경이 계속 움직이면 최대 350ms 간격의 bounded OCR fallback을 사용한다.
- `AUTO-003` 최종 새 대사 판정은 NFKC·공백 정규화한 OCR/direct 문자열로 한다. 같은 문자열은
  중복 번역하지 않고, 빈 대사창이 안정적으로 관찰된 뒤 같은 문자열이 다시 나타나면 새 대사로
  허용한다. 타이핑으로 문자열이 늘어나면 최신 candidate가 다시 안정될 때 이전 요청을 대체한다.
- `AUTO-004` 새 문자열 candidate가 확인되면 기존 자동 번역 generation을 취소하고 늦은 stream/
  완료 결과를 Overlay와 현재 결과에 반영하지 않는다. 사용자의 수동 번역은 자동 요청보다 우선한다.
- `AUTO-005` melonDS 자동 경로는 exact Game Code와 기존 bounded Region binding 검증을 매 read에
  적용하고 100ms보다 빠르게 polling하지 않는다. 오류·빈 값은 raw bytes를 노출하지 않고 감시만
  일시정지하거나 설정된 OCR fallback으로 전환한다.
- `AUTO-006` 자동 OCR의 language/confidence gate 거부는 즉시 새 generation이나 번역을 만들지 않는다.
  같은 안정 화면에서 두 번 연속 거부되거나 빈 결과가 확인된 경우에만 빈 대사로 확정한다. `CHANGING`과
  새 `READY` 번역 대기 중에는 같은 lineage의 마지막 확정 card를 유지하고 provisional/final이 준비될
  때 원자 교체한다. stale in-place snapshot은 `CHANGING`에서 숨기되, 전체 표시는 확정 빈 대사
  `CLEARED` 또는 Profile/HWND/PID/client geometry/DPI lineage 변경에서만 제거한다.

### REPLACE — 원문 교체형 번역 Overlay

- `REPLACE-001` 원문 교체형 Overlay는 자동 Default Dialogue에만 적용하는 세션 단위 명시적
  opt-in이다. Profile DB schema와 기본 카드 Overlay 표시 정책은 바꾸지 않으며 앱 재시작 뒤에는
  다시 OFF로 시작한다.
- `REPLACE-002` OCR이 확정한 BGRA Region snapshot, crop의 Client pixel rect와 OCR line bounds를
  같은 acquisition correlation으로 확보한 경우에만 background cleanup을 시도한다. melonDS direct
  read처럼 화면 글자 좌표가 없는 경로, 빈 line bounds, 과도한 mask, 비정상 크기에서는 원문 교체를
  만들지 않고 기존 카드 Overlay를 유지한다.
- `REPLACE-003` cleanup과 mask/inpaint는 Qt UI thread 밖에서 실행한다. UI에는 원문이 제거된 메모리
  snapshot과 최종 검증된 한국어만 전달하며 OCR/모델 문자열은 항상 plain text로 그린다.
- `REPLACE-004` surface는 게임 Client의 Region 위치에 맞춘 frameless, no-activate,
  click-through 창이다. Profile/HWND/PID/client geometry/DPI/correlation 변경, 최소화·연결 해제,
  foreground 이탈, 자동 감지가 확정한 빈 대사창에서는 즉시 숨기고 늦은 결과를 표시하지 않는다.
- `REPLACE-005` Overlay 자신이 다음 capture에 재진입하지 않도록 capture 직전 숨김 또는 동등한
  exclusion을 적용한다. 움직이는 배경·외곽선 글꼴·mixed DPI·self-capture와 원문 제거 품질은 실제
  게임 원시 증거로 검증하기 전까지 `NON_GATE / NOT_EVALUATED`다.
- `REPLACE-006` 유효한 다음 in-place payload는 새 image/text/geometry를 먼저 검증·구성한 뒤 보이는
  surface에 hide/show 없이 원자 교체한다. 단일 fingerprint 변화나 `LOW_CONFIDENCE`만으로는 snapshot을
  무효화하지 않고 material change 또는 black capture가 연속 두 번 확인될 때 한 번만 card Overlay로
  downgrade한다. foreground 이탈과 lineage stale은 기존처럼 즉시 숨긴다.

### LEARN/DB — 학습 기록

- `LEARN-001` AI 추출은 `ENCOUNTERED`, 사용자 미인지는 `MARKED_UNKNOWN`으로 구분한다.
- `LEARN-002` `UNMARKED`, `SENTENCE_DIFFICULT`, `DETAIL_GENERATED`, `DISCOVERED_RELATED`를 지원한다.
- `LEARN-003` 관련 항목은 게임에서 직접 등장한 항목과 다른 발견 경로로 기록한다.
- `LEARN-004` 선택은 즉시 자동 저장하며 별도 저장 버튼을 두지 않는다.
- `DB-001` SQLite WAL과 직렬 DB writer/UoW를 사용한다.
- `DB-002` 같은 정규 항목의 문맥별 뜻·설명은 `sentence_learning_items`에 분리한다.
- `DB-003` `learning_item_relations`는 source/related item, relation, 문맥 뜻, 차이, source sentence, 생성 주체를 저장한다.
- `DB-004` Stage 1 직후 문장/항목, 사용자 선택 즉시 event, Stage 2 뒤 설명/관계를 저장한다.
- `DB-005` API key는 SQLite나 JSON에 평문 저장하지 않는다.

### DASH — 학습 기록 조회

- `DASH-001` 메인 UI의 학습 기록 탭은 Today 요약, 달력, 세션/대화 기록, 단어·표현,
  어려운 문장과 빠른 번역 latency/cache 통계를 제공한다.
- `DASH-002` 선택한 현지 날짜는 UTC 반개구간 `[start, end)`으로 변환해 조회한다. 날짜를
  바꾸거나 새로고침한 뒤 늦게 도착한 이전 generation 결과는 표시하지 않는다.
- `DASH-003` 현재 모르는 항목은 문장별 학습 항목의 가장 큰 `event_order`에 있는
  `MARKED_UNKNOWN`/`UNMARKED`로 계산한다. Stage 2 관련 표현은 직접 등장 항목과 별도 발견
  경로로 표시하고 모르는 항목 수에 자동 포함하지 않는다.
- `DASH-004` latency는 FAST 요청의 `performance_metrics.total_stage1_ms`만 평균과 nearest-rank
  P95로 표시한다. cache 비율은 같은 FAST metric row의 `cache_hit` 비율이며 전체 Overlay 또는
  Stage 2 종단 지연으로 이름 붙이지 않는다.
- `DASH-005` 삭제된 Profile의 기록도 left join으로 보존해 “삭제된 창 설정”으로 표시한다.
  목록 조회는 1~200개의 명시적 limit과 안정적인 최신순 정렬을 사용한다.
- `DASH-006` Dashboard DB read와 어려운 문장 event write는 Qt UI thread 밖에서 실행한다.
  read repository는 serial learning writer와 분리하고 한 snapshot의 모든 SELECT를 명시적 read
  transaction에 묶는다. 조회 worker는 하나만 두고 실행 중에는 최신 요청 하나로 병합하며,
  write는 기존 직렬 writer를 통과한다.
- `DASH-007` 사용자는 대화 기록에서 문장을 “어려운 문장”으로 추가할 수 있다. 같은 화면
  snapshot에서 이미 표시된 문장은 중복 추가하지 않고 성공 뒤 현재 날짜를 다시 조회한다.

필수 테이블 그룹:

- 설정: games, game_profiles, ocr_regions, hotkey_bindings, overlay_settings, context_settings
- AI: ai_profiles, prompt_profiles, glossaries, glossary_entries
- 실행: sessions, translation_requests, sentences
- 학습: learning_items, sentence_learning_items, learning_item_relations, learning_events
- 성능: translation_cache, performance_metrics

### CACHE/ERROR/PRIVACY

- `CACHE-001` Fast cache와 Detail cache를 독립적으로 저장한다.
- `CACHE-002` key는 source, region type, context hash, provider/model, prompt/glossary/schema version을 포함한다.
- `CACHE-003` exact hash, similarity, time window로 고정 화면 중복을 막는다.
- `ERR-001` 번역 대상 창 없음, 최소화, 범위 이탈, 검은 capture, OCR empty/low confidence, AI loading/timeout, invalid JSON, DB 실패를 사용자에게 구분해 알린다.
- `ERR-002` Stage 2 오류 시 부분 결과 유지, DB 오류 시 retry queue를 사용한다.
- `PRIV-001` Local mode에서는 OCR·번역·학습 데이터를 외부 전송하지 않는다.
- `PRIV-001A` `LOCAL_BUNDLED`의 fast/detail/연결 진단은 저장되었거나 새로 입력된 외부 API key를
  무시하며, app-owned localhost 요청에도 Authorization header를 만들지 않는다.
- `PRIV-002` 외부 provider 사용 시 현재 provider를 명확히 표시한다.
- `PRIV-003` API key와 authorization header는 로그에 남기지 않는다.
- `PRIV-004` OCR 원문 로그는 기본 OFF이며 사용자 설정으로만 허용한다.

### PACKAGING — Windows standalone/offline 배포

- `PKG-001` 출시 산출물은 Windows x64용 Nuitka `standalone` 디렉터리를 Inno Setup
  per-user 설치기로 감싼다. 설치·실행에 저장소, `.venv`, 별도 Python 또는 WSL을 요구하지
  않으며 모델과 native runtime 때문에 `onefile`을 출시 형식으로 사용하지 않는다.
- `PKG-002` 제품 SKU를 분리한다. `BASE`는 네트워크 없이 설치·첫 실행·DB migration·번들
  OCR을 수행하지만 번역에는 사용자가 구성한 OpenAI-compatible endpoint가 필요하다.
  `FULL_LOCAL`은 별도 승인된 Windows llama runtime과 GGUF component를 포함하고 앱이
  loopback server를 시작·검사·종료할 때만 OCR와 번역까지 offline이라고 표시한다. BASE UI는
  app-owned provider 선택을 비활성화하고 외부 provider만 새 설정으로 저장할 수 있어야 한다.
- `PKG-003` 설치 루트의 실행 파일·runtime·모델·template·migration은 읽기 전용 자산으로
  취급한다. config, SQLite DB, log와 사용자 생성 Profile/Glossary는 계속
  `%LOCALAPPDATA%\\GameTranslator`에 저장해 upgrade 및 기본 uninstall 뒤에도 보존한다.
- `PKG-004` PP-OCRv6 Small/Tiny의 detection/recognition 네 디렉터리를 설치 자산으로 명시하고
  Paddle adapter에 `text_detection_model_dir`와 `text_recognition_model_dir`를 전달한다.
  각 디렉터리의 `inference.json`, `inference.pdiparams`, `inference.yml`만 regular/nonzero runtime
  파일로 허용하고 승인 revision/provenance와 exact source SHA-256 lock을 build 전에 검사한다.
  Nuitka 실행 뒤 실제로 복사된 staging 12개 파일의 SHA-256도 같은 lock과 즉시 다시
  대조해 초기 검사와 복사 사이의 입력 변경을 fail-closed한다.
  clean user와 빈 PaddleX cache에서 외부 다운로드 없이 로드할 수 있어야 한다.
- `PKG-005` 모든 release tree와 선택 component는 strict UTF-8 JSON manifest를 가진다. 각
  파일은 안전한 상대 경로, byte size, SHA-256, role, component/version, license reference와
  redistribution 승인 상태를 기록한다. duplicate key, NaN, 추가 field, 절대/UNC/drive/ADS/
  traversal/reserved path, 대소문자 충돌, symlink/reparse point, 누락·변조·미등록 파일을
  fail-closed한다.
- `PKG-006` 선택 component는 원자 단위다. 일부 파일만 있거나 hash가 다른 OCR/llama/GGUF
  pack은 component 전체를 거부한다. 라이선스가 `NOASSERTION`이거나 재배포 승인이 없는 GGUF는
  installer에 넣지 않으며 사용자 지정 모델도 앱 실행 전 exact hash 정책을 명시한다.
  FULL_LOCAL의 runtime과 model은 각각 required `llama-runtime`/`rosetta-model` component가
  정해진 role과 path namespace를 직접 소유해야 하며 다른 component에 파일을 평탄화하지 않는다.
- `PKG-007` `rosetta_chat.jinja`, Alembic `env.py`, `script.py.mako`, 모든 migration revision과
  Qt platform/image plugin을 frozen runtime에 명시적으로 포함한다. clean first-run migration과
  이전 설치 DB upgrade를 실제 standalone에서 검증한다.
- `PKG-008` installer는 설치 중 네트워크 다운로드를 하지 않고 Start Menu/shortcut과 app
  uninstaller를 설치한다. upgrade는 사용자 데이터를 보존하고 기본 uninstall도 사용자 데이터를
  삭제하지 않는다. 데이터 삭제는 별도 명시적 purge 동작과 정확한 경로 확인을 거쳐야 한다.
- `PKG-009` build 입력은 Python/PySide/Nuitka/Inno/MSVC runtime 버전과 외부 component의 exact
  version/hash를 고정한다. 내부 PE를 먼저 Authenticode 서명한 뒤 release manifest와 checksum을
  만들고 최종 installer를 서명한다. SHA-256만으로 제작자 진위를 주장하지 않는다.
- `PKG-010` 비대화형 packaging check는 manifest, 필수 resource, DB migration head, Qt plugin과
  선택 component 상태를 모델 load 없이 검사할 수 있어야 한다. 실제 Offline Gate는 Python/WSL/
  Paddle cache가 없는 clean Windows user에서 외부 네트워크를 차단하고 실행한 증거로만 판정한다.
- `PKG-011` Generic tiny-asset 계약 테스트나 개발 PC smoke는 `CONTRACT_ONLY / NON_GATE /
  NOT_EVALUATED`다. `BASE offline install`, `FULL_LOCAL offline translation`, Authenticode,
  upgrade/uninstall 보존 Gate를 서로 독립적으로 보고한다.

### OPENRESEARCH — 프로젝트 전용 조사·실험 근거 규약

- `OPENR-001` `OPENRESEARCH`는 이 저장소에서만 정의하는 조사·실험 provenance
  규약이다. 보편적인 단일 연구 방법론, 외부 표준, 특정 기관 또는 `OpenResearch`
  제품과의 호환성을 주장하지 않는다.
- `OPENR-002` 조사 질문은 반증 가능한 가설·기간·Phase 범위를 뒤에 누적된 증거와
  분리해 기록한다. Gate 후보 실험은 실행 전에 baseline, 변수, 표본, 지표,
  판정 기준을 machine-readable manifest로 동결한다.
- `OPENR-003` 외부 주장은 URL·제목·발행 주체·접근일·지지하는 claim·라이선스
  상태를 source ledger에 남긴다. 바뀐 정책과 원본 제작자 문서를 우선하며,
  재배포 권리가 불명확한 원문 snapshot은 저장하지 않는다.
- `OPENR-004` 실험 원시 증거는 도출 지표와 분리해 저장하고 SHA-256와 생성 환경을
  기록한다. seal 후에는 덮어쓰지 않고 정정 실행이 이전 실행을 `supersedes`
  하도록 한다. Git과 hash는 변조 탐지 장치이며 외부 WORM 저장소와 같은 물리적
  불변성을 주장하지 않는다.
- `OPENR-005` 증거는 반드시 `evidence_scope`, `evidence_class`, `gate.eligibility`,
  `gate.outcome`을 갖는다. `OBSERVATION_ONLY`, 원시 증거 미보존, 합성 입력,
  운영자가 제공한 hash/metadata만 있는 기록은 `NON_GATE / NOT_EVALUATED`이며
  Phase 승격에 사용하지 않는다. v0.1의 `ELIGIBLE` 자료는 비어 있지 않은 실제
  원시 파일이 `docs/openresearch/evidence/<experiment>/<run>/` 아래에서 Git 추적되고,
  검증기가 그 byte 수와 SHA-256를 직접 재계산할 수 있는 `REPOSITORY` artifact만
  허용한다. `LOCAL_ONLY`와 `EXTERNAL_IMMUTABLE`은 검증 가능한 locator 계약이
  도입되기 전까지 `NON_GATE`다.
- `OPENR-006` 연구 결정은 관련 question, source, experiment/run ID와 한계를 참조하고
  대안과 Gate 영향을 기록한다. 자료가 유리한 가설과 다르더라도 관찰과 실패 표본을
  제외하지 않으며, 정식 Gate 판정은 기존 Phase 문서의 완료 조건을 따로 감사한다.
  `PASS`, `FAIL`, `BLOCKED`는 실험 상태가 `COMPLETED`이고 결론이 각각 `SUPPORTS`,
  `REFUTES`, `INCONCLUSIVE`일 때만 허용한다. Gate target과 결과가 일치하는
  `FINAL / GATE_DECISION` 결정이 실험을 상호 참조해야 한다.
- `OPENR-007` 증거는 `OPEN`, `RESTRICTED`, `LOCAL_ONLY`, `SECRET_NEVER_RECORD`로
  분류한다. API key·Authorization은 절대 기록하지 않고, 게임 스크린샷·대사·
  파생 용어집은 재배포 권리를 확인하기 전에 `LOCAL_ONLY`로 취급한다. 라이선스가
  불명확하면 `NOASSERTION`으로 기록한다.

## 4. 성능 및 품질 Gate

세부 측정 계약은 [performance-slo.md](performance-slo.md)를 따른다.

- Warm default region Stage 1 ideal P95 ≤ 700ms
- Warm default region Stage 1 hard maximum ≤ 1,000ms
- Multi-region Stage 1 P95 ≤ 4,000ms
- Capture ≤ 70ms
- Preprocess + OCR P95 ≤ 350ms
- Cache hit display P95 ≤ 500ms
- Overlay update ≤ 50ms
- OCR normalized exact match ≥ 95% on the frozen fixture set
- Structured JSON first-pass ≥ 95%, one repair 후 ≥ 99%
- 고정 100문장 이상 번역·학습 항목 Rubric 합격률 ≥ 90%, 중대 오역 0건
- Structured JSON timeout 포함 최종 실패율 ≤ 1%
- 유효하지 않은 결과의 UI/DB 반영 0건
- Stale detail 오반영 0건

1초 hard maximum Gate가 실패하면 prompt/context 최적화, Tiny/GPU OCR,
llama.cpp 옵션, 빠른 Stage 1 provider, Stage 1/2 provider 분리를 순서대로 평가한다.
P95 700ms는 이상적 목표로 별도 보고하며, hard maximum Gate 해결 전 Dashboard
개발로 넘어가지 않는다.

## 5. MVP와 후속 범위

MVP는 창 탐색, Profile, multi-region editor, custom hotkey, context, OCR Small/Tiny, progressive Stage 1/2, 관련 표현, overlay, 학습 event, cache, tray, 설정 UI를 포함한다. melonDS Text Source는 Phase 13 전에 만드는 선택적 PoC이며, 지원 ROM profile이 없는 게임은 OCR로 동작한다.

Dashboard, calendar, transcript와 vocabulary 조회는 통합 MVP 뒤에 구현한다. CEFR, corpus frequency, spaced repetition, mastery score, AI report, quiz, grammar analysis, cloud sync, multiple profiles는 초기 DB/port 자리만 확보하고 AI 응답에는 요구하지 않는다.

## 6. 단계별 구현 순서

Phase 0부터 Phase 19까지 순서대로 진행하며 각 Phase의 테스트와 Gate가 통과하기 전 다음 단계로 승격하지 않는다.

0. 요구사항 동결·fixture·SLO
1. Python/PySide6 foundation·설정·로그·Tray·SQLite
2. Game window detection PoC
3. Capture provider PoC와 WGC Gate
4. PP-OCRv6 Small/Tiny benchmark
5. Rosetta plain translation + structured learning output PoC
6. 700ms 이상적 목표 / 1초 hard maximum 사전 성능 Gate
7. Profile/multi-region editor
8. Custom hotkey manager
9. Overlay foundation
10. Region selector/help overlay
11. Dialogue context buffer
12. Progressive pipeline와 관련 표현
12A. Text Source port와 melonDS stock GDB request-time read-only PoC
13. Learning DB/event/relation
14. Cache/duplicate suppression
15. AI/prompt/glossary settings UI
16. 통합 MVP
17. Dashboard/학습 조회
18. EXE/installer/offline packaging
19. 최종 기능·성능·안정성 release Gate
