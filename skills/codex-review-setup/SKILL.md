---
name: codex-review-setup
description: GitHub 저장소에 Codex 코드 리뷰(@codex review)를 붙인다. 계정·권한 확인, 동의 화면 안내, 저장소에 맞춘 리뷰 기준(AGENTS.md)·PR 본문 틀·PR 검사(CI)를 PR 하나로 추가, 봇 응답으로 연결 확인, 원하면 브랜치 보호까지. "Codex 리뷰 세팅", "codex review 붙여 줘", "리뷰 봇 연결" 같은 요청에 쓴다.
---

# Codex 코드 리뷰 세팅

이 스킬은 `scripts/codex_review_setup.py`(이 스킬 폴더 안, Python 3.9+ 표준 라이브러리와 `gh`만 사용)를 실행해 세팅한다. 스크립트가 정해진 일을 하고, 이 스킬은 저장소에 맞는 리뷰 기준을 쓰는 일과 사용자 안내를 맡는다. 스크립트 경로는 이 스킬의 기본 폴더(Base directory) 아래 `scripts/codex_review_setup.py`다. 아래에서는 `$SCRIPT`로 적는다.

## 지킬 것

- 동의 화면(ChatGPT 로그인, Codex GitHub 앱 설치, Review code 켜기)은 사용자가 직접 한다. 브라우저를 대신 조작해 승인 버튼을 누르지 않는다.
- 사용자의 로컬 작업 폴더를 바꾸지 않는다. 스크립트는 GitHub API로 새 브랜치와 PR만 만든다.
- 기존 파일을 덮어쓰지 않는다. `AGENTS.md`에 `## Code Review Rules` 절이 이미 있으면 건드리지 않는다.
- 브랜치 보호는 사용자가 원한다고 말했을 때만 `--protect`로 건다.

## 순서

1. **확인**: `python3 "$SCRIPT" check` (다른 저장소면 `--repo 소유자/이름`). 로그인 계정, 권한, 추가될 파일과 건너뛸 파일을 사용자에게 요약한다. `gh`가 없거나 로그인이 안 됐으면 설치·`gh auth login`을 안내하고 멈춘다.
2. **동의 화면 안내**: 아래 두 주소를 사용자에게 주고 마쳤다고 답할 때까지 기다린다.
   - Codex GitHub 앱 설치(리뷰할 저장소를 접근 목록에): https://github.com/apps/chatgpt-codex-connector/installations/new
   - ChatGPT 코드 리뷰 설정(저장소 선택 → Review code 켜기, 원하면 Automatic review): https://chatgpt.com/settings/code-review
   - GitHub 연결이 처음이면 먼저 https://chatgpt.com/codex/cloud/settings/general
   - 요금제는 ChatGPT Plus·Pro·Business·Enterprise/Edu여야 한다.
   - ChatGPT 계정에는 GitHub 계정이 하나만 연결된다. 코드 리뷰 설정에 저장소가 안 보이면, ChatGPT에 연결된 GitHub 계정이 그 저장소에 접근할 수 있는지(주인이거나 협업자인지) 먼저 확인하게 한다.
   - `check`가 workflow 권한 경고를 냈으면 `gh auth refresh -h github.com -s workflow`도 사용자가 직접 실행해 브라우저에서 승인하게 한다(gh 계정이 여럿이면 먼저 `gh auth switch`). 원하지 않으면 4단계에 `--skip-ci`를 붙인다.
3. **리뷰 기준 쓰기**: 저장소의 README, 기존 `AGENTS.md`·`CLAUDE.md`, `package.json`·`pyproject.toml`, CI 워크플로를 읽고 `references/rules-template.md`를 바탕으로 이 저장소에 맞는 기준을 임시 파일에 쓴다. 실제 검사 명령, 건드리면 안 되는 경로, 비밀값 위치, 지적하지 않을 것을 채운다. 사용자에게 보여 주고 고칠 곳을 묻는다.
4. **세팅 실행**: `python3 "$SCRIPT" setup --yes --no-browser --rules-file <임시 파일>` (사용자가 원하면 `--protect`). 스크립트가 PR을 만들고 `@codex review`를 요청한 뒤 최대 5분 기다린다. 명령 시간 제한을 6분 이상으로 둔다. 먼저 보여 주고 싶으면 같은 명령에 `--dry-run`을 붙인다.
5. **결과 보고**: 종료 코드 0이면 PR 주소와 다음 할 일(리뷰 기준 검토 → CI·리뷰 통과 → 병합)을 알린다. 2면 Codex 응답이 없었다는 뜻이므로 스크립트가 출력한 점검 목록을 그대로 전하고, 설정을 고친 뒤 `python3 "$SCRIPT" verify --pr <번호>`로 다시 확인한다. 1이면 출력의 `[문제]` 줄을 전한다.

## 결과가 애매할 때

| 상황 | 할 일 |
| --- | --- |
| `codex-review-setup` 브랜치가 이미 있다 | 이전 세팅 PR을 사용자에게 보여 주고, 새로 할지 묻는다. 새로 하면 `--branch` 로 다른 이름 |
| CI를 만들지 않았다(언어 불명·스크립트 없음) | 사용자에게 검사 명령을 묻고 워크플로를 따로 제안한다. 이 스킬에서 억지로 만들지 않는다 |
| 브랜치 보호가 403 | 무료 계정의 비공개 저장소다. CI 결과를 병합 전에 직접 확인하면 된다고 알린다 |
| 추가할 파일이 없다 | 이미 세팅된 저장소다. 열린 PR 번호로 `verify`만 실행한다 |

세팅 뒤 PR을 리뷰받고 병합하는 방법은 https://findex-six.vercel.app/ko/notes/codex-review-guide 를 안내한다.
