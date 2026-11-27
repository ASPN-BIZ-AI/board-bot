# board-bot

주간업무 GitHub Projects 보드를 정리하는 봇입니다.

- 새로 만든 Draft 카드를 작성자 팀 저장소의 이슈로 변환하고, Assignees에 작성자를 지정합니다.
- 작성자·팀 필드가 비어 있으면 카드가 놓인 사람 열(`<이름> <연도>`)을 기준으로 채웁니다.
- Assignees가 비어 있는 이슈에 작성자를 지정합니다.
- 이관 카드(`이관 ID` 있음)와 인원표에 없는 사람의 카드는 건드리지 않습니다.
- 마지막 수정 후 2분이 지나지 않은 카드는 작성 중으로 보고 다음 실행에 처리합니다.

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
| Variable | `BOARD_ORG` | 조직 이름 |
| Variable | `BOARD_PROJECT_NUMBER` | 프로젝트 번호 |
| Variable | `BOARD_NOTICE_REPO` | 토큰 만료 알림 이슈를 열 저장소 (`owner/name`, 비공개 권장) |
| Variable | `BOARD_NOTICE_ASSIGNEE` | 알림 이슈 담당자 |
| Environment | `cadence` | Wait timer = 실행 간격(분) |

```json
{
  "이름": { "login": "github-id", "team": "팀 옵션", "repository": "저장소 이름" }
}
```

인원표와 카드 내용은 저장소나 실행 로그에 남지 않습니다. 로그에는 카드 ID와 건수만 기록됩니다.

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
