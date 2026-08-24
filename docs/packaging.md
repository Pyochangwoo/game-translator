# Phase 18 Windows Packaging 계약

이 문서는 Phase 18의 구현·검증 기준이다. 공식 Phase 상태는 `PLAN.md`가 결정하며, 이 문서의
Generic 테스트만으로 offline 출시 가능 상태를 주장하지 않는다.

## 제품 구분

| SKU | 네트워크 없이 설치·첫 실행 | 번들 OCR | 번역 Provider | offline 표기 |
|---|---:|---:|---|---|
| `BASE` | 필수 | Small/Tiny | 사용자 구성 외부 OpenAI-compatible endpoint | `offline install`만 |
| `FULL_LOCAL` | 필수 | Small/Tiny | 앱 소유 Windows llama runtime + 승인 GGUF | 실제 Gate 뒤 `offline translation` |

`BASE`의 번역은 외부 endpoint만 사용한다. `FULL_LOCAL`용 고정 endpoint/alias, manifest 선검증,
worker의 lazy 시작·취소와 app-owned 종료, UI 선택 경로는 연결했다. 다만 재배포 승인된 Windows
llama runtime/GGUF 실물과 clean-VM 증거가 없으므로 `FULL_LOCAL`은 여전히 blocker가 있는
`NOT_EVALUATED` 상태다. WSL의 Linux binary와 고정 개발 경로는 설치 자산이 아니다.
BASE와 일반 개발 실행에서는 내장 로컬 선택을 UI에서 비활성화한다. 검증된 release-eligible
FULL_LOCAL 중 exact required component ID·role/path ownership과 llama executable/GGUF/chat template
선언을 runtime 시작 정책과 동일하게 통과하거나 명시적인 테스트 runtime이 있을 때만 해당 선택을
활성화한다.

FULL_LOCAL의 고정 alias는 `game-translator-rosetta-4b`, endpoint는
`http://127.0.0.1:18080/v1/chat/completions`다. 앱 소유 runtime은 manifest 검증 뒤
`--jinja --chat-template-file ... --reasoning off --no-webui`를 명시하고 localhost bind와
단일 parallel slot을 유지한다. runtime 버전별 option 호환성은 build input과 clean-VM smoke에서
재검증한다.

## 설치 레이아웃

```text
{app}/
  GameTranslator.exe
  _internal/                       # Nuitka/Python/Qt/native dependency
  resources/
    migrations/                    # env.py, script.py.mako, versions/*.py
    templates/rosetta_chat.jinja
  models/ocr/
    PP-OCRv6_small_det/             # inference.json/.pdiparams/.yml only
    PP-OCRv6_small_rec/             # inference.json/.pdiparams/.yml only
    PP-OCRv6_tiny_det/              # inference.json/.pdiparams/.yml only
    PP-OCRv6_tiny_rec/              # inference.json/.pdiparams/.yml only
  runtime/llama/                   # FULL_LOCAL component only
  models/llm/rosetta.gguf          # FULL_LOCAL approved model pack only
  licenses/
  release-manifest.json
  THIRD_PARTY_NOTICES.txt
```

실제 Paddle model directory 이름은 pinned build input과 manifest가 단일 기준이다. 위 레이아웃의
논리 역할을 코드에 문자열로 중복하지 않고 resource locator/component metadata로 연결한다.
각 OCR 디렉터리는 `inference.json`, `inference.pdiparams`, `inference.yml` 세 runtime 파일만
포함한다. 빌드는 각 입력이 reparse point가 아닌 regular/nonzero 파일인지 확인한 뒤 이 12개만
복사하며, 복사 직후 staging의 실제 12개 bytes를 승인 asset lock의 SHA-256과 다시
대조한다. packaging check는 12개 경로가 manifest에 정확히 선언됐는지 검증한다.
사용자 config, DB, log, Profile, Glossary는 설치 루트가 아니라 기존
`%LOCALAPPDATA%\\GameTranslator` 아래에 남긴다.

## Release manifest 계약

manifest는 UTF-8 JSON이며 duplicate key, NaN/Infinity와 알 수 없는 field를 거부한다. 최상위에는
schema/product version, source commit, target architecture, SKU, build tool versions,
network/data-preservation policy와 `release_eligible`을 둔다. component는 ID, role, required,
version, license reference, redistribution approval와 파일 목록을 갖고, 각 파일은 POSIX 형태의
상대 경로, byte size와 lowercase SHA-256을 가진다.

검증기는 다음을 fail-closed한다.

- empty/absolute/UNC/drive/backslash/ADS/`.`/`..` path
- Windows reserved name, trailing dot/space와 Unicode case-insensitive collision
- install root를 벗어나는 resolved path, symlink와 Windows reparse point. install root의
  lexical ancestor는 `lstat` 기반으로 먼저 검사하고, 통과한 뒤에만 `exists`/`is_dir`/`resolve`로
  경로를 따라간다.
- required component/file 누락, size/hash 불일치, manifest 밖의 file
- optional component 일부만 존재하거나 redistribution 승인이 없는 bundled file

FULL_LOCAL은 단순한 전역 path 존재만으로 통과하지 않는다. required `llama-runtime` component는
`LOCAL_AI_RUNTIME` role로 `runtime/llama/` namespace와 `llama-server.exe`를, required
`rosetta-model` component는 `LOCAL_AI_MODEL` role로 `models/llm/` namespace와 `rosetta.gguf`를
직접 소유해야 한다. 해당 path를 application component 등에 평탄화하면 진단과 runtime이 거부한다.

`release-manifest.json` 자체와 detached signature/checksum처럼 self-reference가 불가능한 파일은
명시된 verifier policy로만 제외한다. Generic test의 tiny asset은 항상
`release_eligible=false`이고 실제 release payload의 대체 증거가 아니다.

## Build와 installer

빌드는 저장소의 Python 3.11 venv, pinned PySide/Nuitka/build dependency와 MSVC Developer
environment를 사용한다. build script는 필요한 compiler/dumpbin/Inno Setup/SignTool과 승인된
자산이 없으면 자동 다운로드하지 않고 명확히 중단한다.

OCR 공급 입력은 별도 `ocr-asset-lock.json`으로 고정한다. lock은 `PP-OCRv6` model family,
승인 revision/provenance와 네 모델×3 runtime 파일의 exact relative path/lowercase SHA-256을
가진다. 누락·중복·추가 selector, placeholder 또는 실제 입력 hash 불일치는 staging 전에
fail-closed한다. 초기 검증 결과를 exact path별로 보존하고, Nuitka 실행 후 해당 12개만
staging에 복사한 직후 regular/nonzero 상태와 실제 SHA-256를 같은 lock으로 재검증한다.
tracked lock은 현재 `UNSET` 초안이므로 승인 snapshot을 뜻하지 않는다.

Git에 추적하는 `packaging/release-metadata.json`은 승인 정책/component selector template이다.
실제 build는 clean Git HEAD와 검사한 native tool version을
`build/phase18/work/release-metadata.resolved.json`에 주입하고 그 파생본만 manifest 생성기에 넘긴다.
tracked 파일에 자기 자신의 commit hash를 요구하는 불가능한 계약은 사용하지 않는다.

순서는 다음과 같다.

1. focused test와 wheel resource smoke
2. Nuitka standalone build 및 compilation report 검사
3. OCR/선택 runtime/model/license를 staging root에 복사
4. 내부 PE 서명 및 검증
5. 전체 staging tree manifest/SHA-256/third-party notices 생성·검증
6. Inno Setup per-user installer 생성
7. installer 서명·검증
8. clean VM Offline Gate

installer는 설치 중 다운로드를 하지 않는다. 기본 uninstall은 app/shortcut만 제거하고 사용자
data를 보존한다. purge는 별도 명시 동작으로만 제공하며 `%LOCALAPPDATA%\\GameTranslator`의
해결된 절대 경로인지 확인한 뒤 수행한다.

현재 scaffold는 junction/reparse를 따라 설치 루트 밖을 지울 수 있는 재귀 upgrade 삭제를 하지
않는다. 기존 `{app}`이 있으면 in-place upgrade를 거부하고 uninstall/reinstall만 허용한다. 별도
사용자 데이터는 보존되지만 removed-file을 포함한 안전한 N-1 upgrade Gate는 아직 미평가다.

## Packaging check

`GameTranslator.exe --packaging-check --no-model-load`에 대응하는 비대화형 진단은 최소한 다음을
검사하고 JSON/종료 코드로 결과를 반환한다.

- manifest/tree integrity와 SKU/component 상태
- Rosetta template 및 Alembic migration resource, 예상 head
  `0013_phase12c_overlay_edit_hotkey`
- Qt `platforms/qwindows.dll`과 필수 image/native dependency 존재
- Small/Tiny det/rec 각각의 세 runtime 파일 regular/nonzero 상태와 exact manifest 선언
- FULL_LOCAL이면 llama executable/model component와 loopback-only 설정 가능성

이 경로는 모델 weight를 메모리에 올리거나 UI event loop를 시작하지 않는다. 실제 OCR/LLM load는
clean VM Gate에서 별도로 수행한다.

일반 packaged 시작도 UI와 사용자 데이터 생성 전에 release tree 전체를 검증하고 변조·누락이면
fail-closed한다. `release_eligible`은 진단에 별도로 보고하고 release build/Gate에서 강제하며,
FULL_LOCAL app-owned runtime은 true manifest만 허용한다. 검증된 외부 `resources/migrations`를 실제
DB upgrade 경로에 넘기며, 개발 실행은 기존 package resource migration을 유지한다.

Profile fast/detail의 app-owned 여부는 migration `0012`가 저장하는 provider kind로 결정한다.
전역 mode와 URL을 소유권 판정에 재사용하지 않으며, structured worker의 stop/stale cancellation을
로컬 서버 startup에 전달한다. 종료 실패는 한 번 더 bounded retry하고 worker가 남으면 DB dispose를
진행하지 않는다. 외부 Credential target과 비밀은 provider 전환을 위해 보존할 수 있지만
`LOCAL_BUNDLED` snapshot의 fast/default/detail/probe에서는 이를 읽거나 API key로 전달하지 않는다.

## Gate와 현재 blocker

- Generic contract: tiny manifest 공격/변조/부분 pack, resource resolver, packaging-check와 focused
  test. 결과는 `CONTRACT_ONLY / NON_GATE / NOT_EVALUATED`다.
- BASE Offline Gate: Python/WSL/cache 없는 clean Windows user, 외부 network 차단, install/first
  launch/fresh migration/Small+Tiny OCR/upgrade/uninstall/reinstall와 외부 TCP 0건.
- FULL_LOCAL Offline Gate: BASE에 더해 승인된 Windows llama/GGUF의 health/stream 번역, loopback
  bind와 앱 종료 후 orphan process 0건.
- Release authenticity Gate: 내부 PE와 installer Authenticode, timestamp, published signed manifest,
  third-party license/redistribution 감사.

현재 개발 venv에는 Nuitka build dependency가 없고 일반 PowerShell에는 MSVC 도구, Inno Setup,
SignTool이 준비돼 있지 않다. 개발 PC의 OCR cache 디렉터리 이름은 확인했지만 release용 승인
snapshot, revision/provenance, exact SHA-256 asset lock과 완전한 license payload는 아직 없다.
Windows llama runtime/GGUF 실물과 재배포 승인,
서명 인증서도 준비되지 않았고 reparse-safe N-1 upgrade 전략도 아직 Gate를 통과하지 않았다.
따라서 실제 standalone, installer, BASE/FULL_LOCAL Offline, upgrade와 서명 Gate는 모두
`NOT_EVALUATED`다.

## 공식 근거

조사 질문과 결정은 OPENRESEARCH `OR-Q-0006`/`OR-D-0002`, 출처는 source ledger의
`OR-S-0030` 이후 항목에 기록한다. 외부 문서 검토는 설계 근거이며 실제 설치 결과가 아니다.
