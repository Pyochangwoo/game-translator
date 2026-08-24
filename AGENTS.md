# Repository working rules

1. 작업 전에 루트의 `PLAN.md`와 연결된 기준 문서를 읽는다.
2. `PLAN.md`의 현재 Phase와 다음 작업을 벗어난 구현을 임의로 진행하지 않는다.
3. 중요한 설계 변경은 코드보다 먼저 `PLAN.md`와 요구사항 문서에 반영한다.
4. 모든 Python 명령은 프로젝트 루트의 `.venv\Scripts\python.exe`로 실행한다.
5. 각 구현 단위 뒤에는 변경 경로의 핵심 테스트와 변경 파일 Ruff만 실행한다. 전체 pytest,
   전체 Ruff, 장시간 Windows 검증과 100건 이상 모델 평가는 통합 MVP·정식 Gate·출시 후보 또는
   migration/보안/자원 종료 같은 공용 고위험 계약을 검증할 때 실행한다.
6. `domain`과 `application`에 PySide6, SQLAlchemy, Pydantic, httpx, pywin32 구현 의존성을 넣지 않는다.
7. 실제 Windows API/OCR/AI/DB 작업을 Qt UI thread에서 실행하지 않는다.
8. 기존 WordQuest 백업 파일은 수정하거나 삭제하지 않는다.
9. Phase Gate가 미완료면 상태를 완료로 과장하지 말고 `PLAN.md`에 blocker와 증거를 기록한다.
