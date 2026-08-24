# Game Translator

Windows 게임 창의 지정 영역을 OCR로 읽고, 문맥을 반영한 한국어 번역과 영어 학습 항목을 오버레이로 제공하는 로컬 우선 데스크톱 애플리케이션입니다.

## 화면 미리보기

### 번역·오버레이

![번역 결과와 게임 오버레이 제어 화면](docs/assets/readme/translation-overlay.png)

| 번역 대상 연결·캡처 | AI·단축키 설정 |
| --- | --- |
| ![번역 대상 연결과 캡처 화면](docs/assets/readme/app-overview.png) | ![AI 서버와 단축키 설정 화면](docs/assets/readme/ai-hotkey-settings.png) |

작업을 시작할 때는 먼저 [실행 계획](PLAN.md)을 확인합니다. 세부 기준은 [요구사항 v2.0](docs/requirements-v2.0.md), [단계별 계획](docs/phase-plan.md), [데이터 모델](docs/data-model.md), [프로젝트 전용 OPENRESEARCH 규약](docs/openresearch/README.md), [게임별 용어집 계약](docs/glossary-design.md)입니다.

## 핵심 흐름

```text
게임 창 → Text Source 선택
       ├─ 일반 게임: Region Capture → PP-OCRv6
       └─ 지원 ROM의 melonDS: 요청 시 stock GDB bounded read
          (연결/game code/Region binding/decoder 불일치 시 OCR fallback)
       → Context Builder
       → Rosetta plain 빠른 번역 → Overlay 즉시 표시
       → 구조화 학습 항목/상세 설명/유사 표현 → 카드 갱신 → 현재 세션 메모리
       → Phase 13 Learning DB → SQLite 학습 기록
```

## 개발 환경

- Windows 11
- Python 3.11
- PySide6 / pywin32 / OpenCV
- SQLite / SQLAlchemy / Alembic
- llama.cpp `llama-server` + Rosetta 또는 OpenAI-compatible provider

## 실행

현재 작업 환경은 프로젝트 루트의 `.venv`와 Python 3.11.16으로 고정되어 있습니다.

번역 테스트를 빠르게 시작하려면 PowerShell 창 두 개에서 프로젝트 루트의 스크립트를
순서대로 실행합니다. 첫 번째 창은 AI 서버 로그를 표시하므로 번역 테스트 중에는 닫지
않습니다.

```powershell
.\start-rosetta-server.ps1
```

서버 준비 메시지가 표시되면 다른 PowerShell 창에서 앱을 실행합니다.

```powershell
.\start-game-translator.ps1
```

서버 없이 UI만 확인할 때는 `.\start-game-translator.ps1 -SkipServerCheck`를 사용할 수
있습니다. 기본 WSL 배포판이 Ubuntu가 아니면 서버 스크립트에
`-Distribution <배포판 이름>`을 지정합니다.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\game-translator.exe
```

### WSL의 외부 AI 서버 연결

WSL에서 `llama-server`를 별도로 실행한 뒤 앱의 **설정 → AI 서버 설정**에서 다음 값을
저장하고 **연결 테스트**를 실행합니다.

- 연결 방식: `WSL / 외부 OpenAI 호환 서버`
- 서버 주소: `http://127.0.0.1:18080/v1/chat/completions`
- 모델: `game-translator-rosetta-4b`

현재 검증한 WSL 실행 예시는 다음과 같습니다. WSL 터미널에서 실행하며 프로세스가 실행되는
동안 터미널을 유지합니다. 이 llama.cpp build에서는 Rosetta 내장 template 대신 저장소의
호환 template을 명시해야 하고, literal BOS는 추가하지 않습니다.

```bash
export CUDA_VISIBLE_DEVICES=1
/usr/local/bin/llama-server \
  --model /models/game-translator-candidates/rosetta/Q5_K_M/YanoljaNEXT-Rosetta-4B-2511-bf16-q5_k_m.gguf \
  --alias game-translator-rosetta-4b \
  --host 127.0.0.1 \
  --port 18080 \
  --ctx-size 2048 \
  --parallel 1 \
  --gpu-layers 99 \
  --flash-attn on \
  --jinja \
  --chat-template-file <project-root-wsl>/src/game_translator/infrastructure/ai/templates/rosetta_chat.jinja \
  --reasoning off \
  --no-webui
```

`curl -fsS http://127.0.0.1:18080/health`가 `{"status":"ok"}`를 반환한 뒤 앱의 연결
테스트를 실행합니다. 이 실행은 WSL 종료 뒤 자동 복원되는 영구 서비스가 아니며, 영구 user
service packaging은 후속 배포 작업으로 남겨 둡니다.

이 모드에서 앱은 WSL 프로세스를 시작하거나 종료하지 않습니다. OpenAI-compatible HTTP
요청 envelope는 프로토콜상 JSON이지만, 빠른 번역은 짧은 고정 규칙을 `system`에 두고
`user`에는 OCR 원문 한 문장만 전달합니다. 입력 JSON, `response_format`,
request/session/capture/region ID는 보내지 않고,
검증된 plain 번역문에 앱이 자체 correlation을 결합합니다. 후속 구조화 학습 추출에서만
JSON Schema를 출력 `response_format`에 사용합니다.

게임별 용어집은 전체 목록을 매 요청에 넣지 않습니다. 활성 Profile의 불변 snapshot에서
현재 원문과 exact whole-phrase로 일치한 최대 8개의 `source -> target`만 SYSTEM 규칙 뒤에
추가하고, USER에는 계속 원문 한 문장만 보냅니다. 실제 용어집 DB·편집/import UI는
Phase 15 설정 단계에서 현재 Profile 영속화 계층에 연결합니다.

게임별 영역 설정에서 **새 대사가 완성되면 자동으로 번역**을 켜면 저장된 기본 영역만
100ms 간격으로 가볍게 감시합니다. 화면이 안정된 뒤 OCR 문자열이 이전 문장과 다를 때만
번역하며, 배경이 계속 움직이는 게임은 최대 350ms 간격으로 OCR을 확인하되 화면 픽셀만으로
새 대사를 확정하지 않습니다. melonDS 직접 읽기 영역은 같은 설정과 Game Code 검증을 유지한
채 bounded read를 사용합니다. 빠르게 다음 대사로 넘어가면 이전 자동 요청을 취소하고 최신
문장을 우선합니다.

연결된 게임 Profile에는 기본 영역과 추가 영역을 저장할 수 있습니다. **번역 영역 선택**을
열면 게임 포커스를 유지한 채 1~9로 한 영역, Shift로 기본 영역, Ctrl로 기본+추가 영역을
실행합니다. **단축키 도움말**은 현재 Profile에 실제 적용된 전역·재정의 단축키를 그대로
표시합니다. 게임 창이나 Profile, 위치·크기·DPI가 선택 이후 바뀌면 오래된 요청은 폐기됩니다.

대화 문맥은 현재 실행 세션의 메모리에만 보관합니다. 기본적으로 최근 Dialogue 영어 원문만
제한된 개수와 토큰 예산 안에서 다음 Dialogue/Choice 번역에 사용하며, 현재 OCR 문장은 계속
별도의 `user` 한 문장으로 전송합니다. Profile 전환이나 문맥 초기화 단축키는 이전 기록을 즉시
끊고, 취소되거나 화면이 바뀐 늦은 결과는 문맥에 추가하지 않습니다. 문장 기록 영속화는
Phase 13 이후 범위입니다.

Phase 12의 Generic 점진 파이프라인은 한 번의 capture group에서 Default Region을 먼저 번역하고
Enabled Additional Region을 저장 순서대로 처리해 각 빠른 결과를 Overlay에 즉시 표시합니다.
빠른 번역이 모두 끝난 뒤 구조화 Stage 1 학습 항목과 Stage 2 상세 설명·관련 표현 카드를 낮은
우선순위 백그라운드 작업으로 보강합니다. 이 학습 결과는 현재 in-memory session sink에만
남으며, 문장·학습 항목·관계·event의 SQLite 영속화는 Phase 13에서 연결합니다.

Phase 6 개발 실행은 PP-OCRv6 Tiny의 detection/recognition 모델이 PaddleX 로컬 cache에
준비되어 있다고 가정합니다. cache가 비어 있으면 첫 OCR에서 모델 다운로드가 발생할 수 있고,
그 native 초기화 구간은 현재 취소할 수 없습니다. 설치본에 OCR 모델을 포함하고 완전 offline
동작을 보장하는 작업은 Phase 18 packaging Gate에서 수행합니다.

## OPENRESEARCH

이 저장소의 `OPENRESEARCH`는 특정 외부 제품이나 보편 표준이 아니라 조사·실험 provenance를
검증하는 프로젝트 전용 규약입니다. 질문과 반증 조건을 먼저 등록하고, 실행 조건과 판정 기준을
동결한 뒤 원시 결과와 SHA-256를 보존합니다. 합성 입력이나 raw 미보존 관찰은 항상
`NON_GATE / NOT_EVALUATED`이며 Phase 완료 근거가 아닙니다.

```powershell
.\.venv\Scripts\python.exe -m game_translator.openresearch.validation `
  docs/openresearch --requirements docs/requirements-v2.0.md
```

## 검증

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m game_translator.fixtures.validation tests/fixtures --requirements docs/requirements-v2.0.md
```

실제 게임 창 감지, 캡처, 전역 단축키, 오버레이 포커스 테스트는 Windows 데스크톱 세션에서 수행합니다.

현재 Phase 0의 합성 번역 104문장과 문맥 30사례는 구조 검증을 통과했습니다. 실제 게임 Screenshot이 아직 없으므로 Phase 0 Coverage Gate는 미완료이며, 근거와 남은 항목은 [Fixture 검증 보고서](docs/phase0-fixture-report.md)에 분리해 기록합니다.

Phase 1~12B의 Generic 기반은 선행 구현되어 있습니다. melonDS Text Source는
read-only GDB adapter, Profile/Region 설정·저장, 요청 시 직접 읽기와 OCR fallback까지 구현됐습니다.
다만 실제 melonDS와 지원 ROM에서 주소 profile을 검증한 Gate는 아직 수행하지 않았습니다.
현재 앱은 Win32 창 연결·상태 추적과
GDI Client 캡처를 지원하고, OCR 계층은 OpenCV 전처리와 PP-OCRv6 Small/Tiny를 CPU에서
실행할 수 있습니다. LLM 계층은 localhost llama-server lifecycle, OpenAI-compatible SSE,
Rosetta plain 번역 검증, strict Stage 1/2 JSON 검증과 1회 repair를 지원합니다. [Phase 4 OCR 보고서](docs/phase4-ocr-poc-report.md)와
[Phase 5 구조화 스트림 보고서](docs/phase5-structured-output-poc-report.md)의 합성 smoke는
통과했습니다. EEVE 실측은 역사 비교 증거로 보존하고 기본 외부 모델은 WSL의 Rosetta
4B Q5_K_M으로 전환했습니다. 빠른 번역 요청은 Rosetta 공식 예시를 기준으로
`temperature=0.7`, 최대 64토큰의 plain stream을 사용합니다. 실제 게임 자료가 없으므로 대상 게임 품질 Gate와 전체
Phase 5 Gate는 아직 판정하지 않았습니다.

게임 창을 연결한 뒤 **게임별 영역 설정**에서 미리보기 사각형을 조절하거나 **실제 게임 위에서
영역 지정**을 눌러 반투명 화면에서 새 영역을 드래그하고, 이동·8방향 크기 조절을 할 수 있습니다.
Default/Additional/Enabled와 영역별 OCR 옵션을 저장·시험할 수 있습니다. 저장된 Profile은
재실행 시 Process/Class/Title matcher로 복원되며, 번역 테스트는 저장된 Default Region을
사용합니다. Profile이 없을 때만 기존 전체 Client fallback을 사용합니다. 저장된 Profile 번역은
게임 Client 위 별도 Overlay에 임시 stream과 검증된 최종 결과를 표시할 수 있고, 표시/숨김·상호작용·
위치 편집 상태를 Profile별로 복원합니다. 실제 게임 focus 유지와 100회 반복 Gate는 아직 대기입니다.
후속 실게임 성능 기준은 전체 완료 P95 700ms를 이상적 목표로, 개별 요청
1,000ms를 hard maximum으로 사용합니다. 실제 게임 자료와 정식 측정이 없어 두 기준과 Phase 0
Coverage Gate는 아직 평가하지 않았습니다.

### melonDS Text Source 선행 PoC

Phase 12A의 “엔진 후킹”은 프로세스 주입이나 `ReadProcessMemory`가 아닙니다. 구현된 선택 경로는 melonDS 1.1의
내장 GDB Remote Serial Protocol 서버에 TCP로 연결해, 번역 요청 시 해당 Region에 설정된 작은
게스트 메모리 구간을 한 번 읽는 선택 기능입니다. 기본 설정은 ARM9 `3333`, ARM7 `3334`이며 melonDS에서
JIT를 끄고 GDB stub을 켜고 `Break on startup`은 꺼야 합니다. 같은 CPU 포트에는 클라이언트 하나만
연결할 수 있으므로 일반 debugger와 동시에 사용하지 않습니다.

stock melonDS GDB 서버는 `INADDR_ANY`에 bind하고 프로토콜 인증을 제공하지 않습니다. 앱은 원격
host 설정을 제공하지 않고 `127.0.0.1`만 사용하며 Windows Firewall에서 외부 inbound를 차단하라고
안내합니다. 앱의 public port는 읽기 전용이며 메모리 쓰기·register 쓰기·breakpoint/watchpoint·
reset 명령을 노출하지 않습니다. stable/current 구현의 watchpoint는 대사 이벤트 소스로 신뢰할 수
없습니다. 수동 번역은 요청 시점에만 읽고, Profile에서 자동 번역을 명시적으로 켠 경우에만 같은
검증된 Region을 100ms 이상 간격으로 polling합니다.

대사 주소와 문자열 형식은 ROM마다 다릅니다. endpoint의 `expected_game_identity`는 NDS header의
정확한 4-byte Game Code(`[A-Z0-9]{4}`)이며 ARM9 mirror `0x027FFE0C`에서 확인합니다. Region binding은
CPU, 주소와 최대 4단계 pointer offset, 최대 512byte, 허용 decoder/terminator를 고정합니다.
game code 불일치, 범위 이탈, transport·decode 실패는 fail-closed하고 기존 Capture/OCR 경로로
되돌아갑니다. ROM version/header CRC, mapping hash와 sentinel은 이번 구현의 완료 조건이 아닌
후속 hardening입니다. 실제 ROM에서 정확도·지연·게임 영향은
`OR-E-0006`에 `PLANNED / NON_GATE / NOT_EVALUATED`로 등록되어 있으며 현재 수치를 주장하지 않습니다.
