# Synthetic Dialogue Capture Smoke

- 실행일: 2026-08-18
- 분류: `SYNTHETIC_NON_GATE`
- 판정: **Generic Windows GDI smoke 통과**
- Phase 0 실제 게임 Fixture Gate: **평가하지 않음**
- Phase 3 대상 게임 Gate: **평가하지 않음**

## 목적과 범위

실제 게임 자료 없이도 Phase 3의 Client Area 캡처, BGRA8 픽셀 방향, 정규화 ROI
crop, 검은 화면 판정, UI thread 분리와 Preview용 화면 품질을 반복 검증하기 위한
오리지널 합성 장면이다. Pokémon Insurgence, Pokémon Xenoverse 또는 다른 상용
게임의 화면·문장·로고·캐릭터를 사용하지 않았다.

이 결과는 OCR 정확도, 번역 품질, 실제 게임 창 연결 또는 WGC 전환 Gate의 증거가
아니다. 합성 배경은 `tests/assets/`에만 두며 Phase 0 screenshot manifest에는 넣지
않는다.

## 생성 자산

- 배경: `tests/assets/synthetic_dialogue_background.png`
- 생성 방식: built-in image generation
- 크기: 1672×941
- SHA-256: `af39af5c5955743d964fa82452d37c54dc267ea447dbf94edf2841a2e2713de3`
- 역할: 배경 미술만 제공하며, 모든 영어 텍스트와 패널은 Qt가 정확히 렌더링한다.

최종 생성 프롬프트:

```text
Use case: stylized-concept
Asset type: original synthetic desktop game test background
Primary request: Create a polished 16:9 landscape scene for a fictional creature-bonding adventure RPG dialogue test. This must be entirely original and must not imitate any named commercial game.
Scene/backdrop: moonlit forest village crossroads with soft lanterns, mossy stone path, wooden signposts, distant whimsical observatory, layered trees and hills.
Subject: one young traveler seen from behind with a small original glowing moth-like companion, facing a friendly non-human forest archivist; modest scale so the environment remains readable.
Style/medium: crisp modern pixel-art illustration, coherent 32-bit-era-inspired sprites and environment, readable at 1280x720, limited but rich color palette.
Composition/framing: wide 16:9 gameplay view, subjects around the visual center; keep the lower 34 percent calm and visually simple so a program-rendered dialogue panel can overlay it cleanly.
Lighting/mood: cool indigo night with warm amber lantern accents, adventurous and welcoming.
Constraints: background art only; absolutely no dialogue box, no UI, no text, no letters, no numbers, no logos, no watermark. Entirely original creatures, characters, props and environment.
Avoid: Pokémon, Nintendo, Poké Balls, existing monster designs, recognizable copyrighted characters, brand-specific UI, faux screenshots, text artifacts.
```

## 고정 UI 문장

- Speaker: `ARCHIVIST MYRA`
- Dialogue 1: `The moonlit trail to Astra Grove is sealed tonight.`
- Dialogue 2: `Take the lantern path, and keep your compass close.`
- Choice 1: `Ask about the observatory`
- Choice 2: `Follow the lantern path`
- Choice 3: `Leave`

Qt `drawText`에 실제 전달된 문자열·그룹·pixel rect·호출 개수를 trace해 고정 계약과
exact match했고, 여섯 텍스트 영역 모두 지정된 사각형 안에 들어갔다.

## 실제 Windows 캡처 결과

| 항목 | 결과 |
|---|---:|
| Client Area | 1280×720 |
| Pixel format / stride | BGRA8 / 5120 bytes |
| Warm-up | 3회 |
| 측정 표본 | 100회 |
| Nearest-rank P95 | 4.6503 ms |
| 목표 | ≤70 ms |
| 검은 프레임 | false |
| Dialogue crop | x=64, y=432, w=1152, h=216 |
| Choices crop | x=736, y=36, w=480, h=324 |
| UI/Capture thread 분리 | 통과 |
| 배경 hash 실행 전후 불변 | 통과 |

- 최종 PNG SHA-256:
  `95464d55c2f8fd8f37762b756ee77cdd520949c77665824fa130f9f8103fbb7f`
- 최종 BGRA frame SHA-256:
  `83054348b2b90c4a1fe4d9e65d09f0262b405f8f48d8c92b99832bff0e8e5b51`
- 시각 검증: 상하·좌우 반전, panel 잘림, text overflow, 투명 프레임 없이 통과

원시 100개 지연값, PNG와 JSON은 Git에서 제외되는
`data/smoke/synthetic-dialogue/`에 저장한다.

## 재현

```powershell
.\.venv\Scripts\python.exe tools\generate_synthetic_dialogue_fixture.py `
  --output-image data\smoke\synthetic-dialogue\captured.png `
  --output-report data\smoke\synthetic-dialogue\report.json
```

Windows 실제 데스크톱 회귀는
`tests/integration/test_synthetic_dialogue_capture_actual.py`가 임시 출력 디렉터리에서
같은 경로를 실행해 Gate 분류, 정확한 텍스트, 100표본 P95, ROI crop, PNG hash와
배경 불변성을 검증한다. Background와 출력 경로가 NTFS hard link로 같은 파일을
가리키는 경우도 쓰기 전에 거부하며 PNG·JSON은 sibling 임시 파일에서 검증한 뒤
atomic replace한다.
