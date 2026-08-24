# Phase 4 PP-OCRv6 PoC 검증 보고서

- 실행일: 2026-08-18
- 분류: `SYNTHETIC_NON_GATE`
- 정식 Phase 4 Gate: `NOT_EVALUATED`

## 구현 범위

- dependency-free OCR 결과 모델, 전처리·Provider port와 `RecognizeText` use case
- BGRA8 stride를 보존하는 OpenCV 확대·grayscale·contrast·threshold·sharpen 전처리
- 위치 기반 행 정렬, NFKC·공백·문장부호 정규화, confidence 필터
- PaddleOCR 3.7 lazy adapter와 PP-OCRv6 Small/Tiny 공식 검출·인식 모델 쌍
- Paddle runtime 탐지, 명시적 fallback, 잘못된 결과 shape·길이 fail-closed
- warm-up·원시 표본·nearest-rank P95·exact match를 분리하는 Gate-safe benchmark helper

이 저수준 helper는 지표와 목표 충족 여부만 계산하며 정식 Gate pass/fail은 반환하지 않는다.
동결 fixture fingerprint·coverage·모델 hash·원시 결과를 저장소 기준으로 대조하는 별도
evaluator가 구현되기 전까지 모든 결과는 fail-closed로 `phase_gate_passed=null`이다.

## 실행 환경

- Windows 11 x64 / Python 3.11.16
- PaddlePaddle 3.3.1 CPU
- PaddleOCR 3.7.0 / PaddleX 3.7.2
- OpenCV 4.10.0 / NumPy 2.3.5
- Small: `PP-OCRv6_small_det` + `PP-OCRv6_small_rec`
- Tiny: `PP-OCRv6_tiny_det` + `PP-OCRv6_tiny_rec`

Windows CPU의 PaddlePaddle 3.3.x oneDNN/PIR 호환 결함을 실제 재현했으며, 기본 adapter는
`enable_mkldnn=False`인 안정 경로를 사용한다. GPU와 수정된 runtime은 호출자가 명시적으로
설정할 수 있다.

## 합성 화면 측정

- 입력: 기존 합성 대화 Client 캡처의 두 문장 영역 `x=90, y=470, w=1100, h=115`
- 입력 PNG SHA-256: `95464d55c2f8fd8f37762b756ee77cdd520949c77665824fa130f9f8103fbb7f`
- 모델별 warm-up 3회 뒤 성공 표본 100회
- confidence threshold 0.2, 1.5배 BGR 전처리, CPU

| 모델 | normalized exact | 실패 | preprocess+OCR P95 |
|---|---:|---:|---:|
| Small | 100/100 | 0 | 855.0953ms |
| Tiny | 100/100 | 0 | 329.1272ms |

Small은 이 CPU 조건에서 350ms 목표를 넘었고 Tiny는 목표 안이었다. 다만 같은 합성 문장을
반복 측정한 결과이므로 두 수치 모두 실제 게임 품질·성능 Gate 판정에는 사용할 수 없다.

재실행 가능한 입력은 `tests/assets/synthetic_dialogue_ocr_input.png`, 원시 200개 표본과
warm-up·환경·설정·구현 파일·모델 디렉터리 hash는
`docs/evidence/phase4-ocr-synthetic-report.json`에 함께 보존했다. 입력 SHA-256은
`95464d55c2f8fd8f37762b756ee77cdd520949c77665824fa130f9f8103fbb7f`, 보고서 SHA-256은
`118d47dbb8975bdae2282718573e9adc48f158b256c157c1fed4c02615471b69`이다.

## 남은 정식 Gate

- Pokémon Insurgence/Xenoverse의 동결된 실제 TEXT Region 100개 이상
- 게임·Region Type별 normalized exact match 95% 이상
- false positive 0건과 실패·timeout 0건
- 동일 실제 조건의 Small/Tiny 및 CPU/GPU 100표본 P95
- 환경·모델 디렉터리 hash와 원시 결과 보존

따라서 Phase 4 구현 기반은 준비됐지만, Phase 0 실제 Fixture가 제공되기 전에는 Phase 4를
정식 완료로 승격하지 않는다.
