# board-bot

주간업무 GitHub Projects 보드를 정리하는 봇입니다.

- 새로 만든 Draft 카드를 작성자 팀 저장소의 이슈로 변환하고, Assignees에 작성자를 지정합니다.
  지난 주(월~일이 끝난 주)의 카드는 변환하면서 닫습니다.
- 작성자·팀 필드가 비어 있으면 사람 열(`<이름> <연도>`), 없으면 Draft를 만든 사람(인원표 login)으로 채웁니다.
- 옛 Draft(`이관 ID` 있는 이관 카드·간트 막대)는 `BOARD_BACKFILL_LIMIT`만큼 실행마다 이슈로 변환합니다.
- Assignees가 비어 있는 이슈에 작성자를 지정합니다.
- 이관 카드(`이관 ID` 있음)와 인원표에 없는 사람의 카드는 건드리지 않습니다.
- 마지막 수정 후 2분이 지나지 않은 카드는 작성 중으로 보고 다음 실행에 처리합니다.
- **간트 일정**: 주차(Iteration 필드 `주차`, 또는 사람 열)와 소요 기간으로 조직 이슈 필드 `Start date`·`Target date`를
  계산해 넣습니다(이슈에만 들어가므로 Draft는 변환 뒤). 지난 주의 열린 카드는 닫습니다(인원표 저장소의 이슈만). 카드를 다른 주로 옮기거나
  소요 기간을 바꾸면 다음 실행에서 날짜가 따라갑니다. 시작일은 그 주 월요일, 길이는 소요 기간(올림, 최대 5일),
  소요 기간이 없으면 월~금입니다.
- **간트 묶음 막대**: 같은 사람이 같은 제목(공백·대소문자 무시)으로 이어서 쓴 주간 카드(최근 26주)를 막대 하나(Draft)로
  묶어 Start date~Target date를 늘려 갑니다. `BOARD_BARS_REPO`가 있으면 막대는 그 저장소의 이슈이고,
  끝난 막대는 닫고 보드에서 뺍니다. 1주 비는 건 이어지고 2주 연속 비면 막대를 나눕니다. 본문은 주차별 카드 목록입니다. 묶음 막대는
  `이관 ID`에 `wbs:…` 표시가 있고 `팀`·주차 열이 비어 있어 사람별 탭에는 보이지 않습니다. 봇이 만들고 고치고 지우므로
  직접 수정하지 않습니다. `제목 없음` 카드는 묶지 않습니다.
- **주간 열(최신 주가 앞)**: Iteration 보드는 옛 주가 앞에 고정되고 단일 선택은 옵션 50개가 한도라서, 봇이 최근 주를
  최신 순으로 담은 단일 선택 필드 두 개를 관리합니다. `주간`은 다음 주·이번 주·지난 4주(주간업무 탭), `연간`은 지난 47주까지
  (연도 탭, `주차` 범위로 필터). 열 이름은 그 주 보고일(금요일, 공휴일·`BOARD_DAYS_OFF`면 그 전 평일)이고, 다음 주 열은 이번 주
  보고일 오전 6시(KST)에 생깁니다. 어느 칸에서 카드를 옮겨도 `주차`와 다른 칸이 따라가며, 숨김 텍스트 필드 `주간 동기`가
  마지막으로 맞춘 주를 기억합니다. 창을 벗어난 주의 열은 사라지고 기록은 `주차`에 남습니다.
- **과제 자동 분류** (과제가 빈 카드만, 사람이 고른 과제는 그대로):
  1. 과제 이름·별칭: 옵션 이름 `번호 영역 · 과제`(또는 `-`)의 과제 단어, `· 공통`이면 영역 단어, Secret `BOARD_TASK_KEYWORDS` 별칭.
     구체 키워드 > 영역 단어, 제목 앞 `[태그]` > 본문, 긴 키워드 > 짧은 키워드.
  2. 보드에서 배우기: 같은 `[태그]` 카드가 2장 이상이고 60% 이상 한 과제에 있으면 그 과제로(`· 기타`는 학습에서 제외).
  3. 새 일: 처음 보는 `[태그]`가 이번 카드와 `· 기타`에 있는 카드를 합쳐 2장 이상이면 `9.x 신규 - 태그` 과제를 자동 추가(회색). 기타에 있던 같은 태그 카드도 옮김. 관리자가 나중에 번호·이름을 고치면 카드·막대가 따라감.
     과제가 50개 한도 3개 전이면 더 만들지 않음.
  4. 나머지(의미 없는 제목·한 번뿐인 일)는 `· 기타` 과제로.
  5. 나중에 과제를 추가하면, 봇이 `· 기타`에 넣어 둔 카드 중 제목이 새 과제와 맞는 카드를 그 과제로 옮김(이관 카드 제외).
  고객사·과제 이름은 저장소와 로그에 남지 않습니다(로그는 건수만).

## 동작 방식

`Board sync` 워크플로는 실행이 끝날 때마다 다음 실행을 예약합니다. 다음 실행은 `cadence`
환경의 대기 타이머(10분)가 지난 뒤 시작되므로, GitHub 예약 실행(cron)의 지연·누락과 관계없이
일정한 간격으로 돕니다. 매시 17분의 cron은 체인이 끊겼을 때 다시 시작하는 용도입니다.

```
sync ─▶ next ─(dispatch)─▶ cadence (10분 대기) ─▶ sync ─▶ next ─▶ …
```

동시에 두 개 이상의 체인이 생기지 않도록, 이미 대기 중인 실행이 있으면 새 실행을 예약하지 않습니다.

## 설정

| 종류 | 이름 | 내용 |
| --- | --- | --- |
| Secret | `BOARD_TOKEN` | Fine-grained PAT. 조직 저장소 Issues 읽기/쓰기, 조직 Projects 읽기/쓰기 |
| Secret | `BOARD_MEMBERS` | 인원표 JSON (아래 형식) |
| Secret | `BOARD_TASK_KEYWORDS` | 선택. 과제 별칭 JSON `{"WBS 번호": ["단어", ...]}` |
| Variable | `BOARD_ORG` | 조직 이름 |
| Variable | `BOARD_PROJECT_NUMBER` | 프로젝트 번호 |
| Variable | `BOARD_NOTICE_REPO` | 토큰 만료 알림 이슈를 열 저장소 (`owner/name`, 비공개 권장) |
| Variable | `BOARD_NOTICE_ASSIGNEE` | 알림 이슈 담당자 |
| Variable | `BOARD_BARS_REPO` | 간트 막대 이슈를 둘 저장소 이름(비공개 권장). 없으면 막대는 Draft |
| Variable | `BOARD_DAYS_OFF` | 회사 휴무일(공휴일 외), `2026-12-31 2027-01-02`처럼 공백·쉼표 구분. 주간 열 이름에 반영 |
| Variable | `BOARD_BACKFILL_LIMIT` | 실행마다 이슈로 바꿀 옛 Draft 수. 0이면 끔 |
| Environment | `cadence` | Wait timer = 실행 간격(분) |

```json
{
  "이름": { "login": "github-id", "team": "팀 옵션", "repository": "저장소 이름" }
}
```

인원표와 카드 내용은 저장소나 실행 로그에 남지 않습니다. 로그에는 카드 ID와 건수만 기록됩니다.

## 과제 관리 (보드 화면에서)

보드 Settings → Fields → `과제` 에서 옵션을 관리합니다. 옵션 ID가 유지되므로 이름·색을 바꿔도 카드 값은 그대로입니다.

| 할 일 | 방법 |
| --- | --- |
| 과제 추가 | Add option → 이름 `번호 영역 · 과제` (예: `3.9 세무 · 종합소득세`). 설명은 비워 둡니다 |
| 이름 변경 | 옵션 ⋯ → Edit option |
| 삭제 | 옵션 ⋯ → Delete. 그 과제 카드는 `과제`가 비고, 키워드가 맞으면 다음 실행에서 다시 채워집니다 |
| 별칭 추가 | Secret `BOARD_TASK_KEYWORDS` 를 `{"2.2": ["회의록", "agenda ai"]}` 형식(WBS 번호 → 단어)으로 갱신 |

## 운영

- **일시 중지**: Actions → Board sync → ··· → Disable workflow
- **다시 시작 / 즉시 실행**: Actions → Board sync → Run workflow
- **간격 변경**: Settings → Environments → `cadence` → Wait timer
- **인원 변경**: Settings → Secrets and variables → Actions → `BOARD_MEMBERS` 수정
- **토큰 갱신**: 만료 30일 전에 `BOARD_NOTICE_REPO`에 안내 이슈가 열립니다.

## 로컬 실행

```sh
export BOARD_TOKEN=... BOARD_ORG=... BOARD_PROJECT_NUMBER=1 BOARD_MEMBERS="$(cat members.json)"
PYTHONPATH=src python -m boardbot          # 미리보기
PYTHONPATH=src python -m boardbot --apply  # 반영
PYTHONPATH=src python -m unittest discover -s tests
```
