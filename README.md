# Codex 리뷰 세팅 도우미

GitHub 저장소에 Codex 코드 리뷰(`@codex review`)를 붙이는 일을 명령 하나로 줄여 주는 도구입니다. 동의가 필요한 두 화면만 직접 누르고, 나머지 확인·파일 추가·연결 확인은 도구가 합니다.

세팅을 마친 뒤 PR을 리뷰받고 병합하는 방법은 [Codex 리뷰 운영 가이드](https://findex-six.vercel.app/ko/notes/codex-review-guide)에 있습니다.

## 무엇을 해 주나

| 단계 | 도구가 하는 일 | 직접 할 일 |
| --- | --- | --- |
| 1. 환경 확인 | gh 로그인 계정, 저장소 push 권한, 기본 브랜치 확인 | 없음 |
| 2. Codex 연결 | 동의 화면 두 개를 브라우저로 열어 줌 | Codex GitHub 앱 설치, ChatGPT에서 Review code 켜기 |
| 3. 파일 확인 | 리뷰 기준·PR 본문 틀·PR 검사 중 없는 것만 추려 보여 줌 | 진행할지 답하기 |
| 4. 세팅 PR | 새 브랜치에 파일을 올리고 PR 하나를 만듦 | 없음 |
| 5. 연결 확인 | 그 PR에 `@codex review`를 요청하고 봇 응답을 최대 5분 기다림 | 없음 |
| 6. 브랜치 보호 | 원하면 기본 브랜치에 "PR 검사 통과"를 병합 조건으로 걺 | 걸지 말지 답하기 |

### 안전하게 동작하는 방식

- **기본 브랜치에 바로 쓰지 않습니다.** 모든 변경은 `codex-review-setup` 브랜치의 PR로 올라가고, 병합은 직접 합니다.
- **기존 파일을 덮어쓰지 않습니다.** `AGENTS.md`가 있으면 끝에 `## Code Review Rules` 절만 더하고, 그 절이 이미 있으면 건드리지 않습니다. PR 본문 틀과 PR 검사도 이미 있으면 건너뜁니다.
- **로컬 작업 폴더를 바꾸지 않습니다.** GitHub API로만 씁니다. 커밋하지 않은 작업이 있어도 괜찮습니다.
- **기존 브랜치 보호 규칙을 바꾸지 않습니다.** 규칙이 이미 있으면 건너뛰고 알려 줍니다.
- **중간에 실패하면 되돌립니다.** 파일을 올리다 실패하면 만든 브랜치를 지워 실행 전 상태로 돌립니다.
- **미리보기가 있습니다.** `--dry-run`을 붙이면 GitHub에 아무것도 쓰지 않고 할 일만 보여 줍니다.

## 준비물

| 항목 | 조건 |
| --- | --- |
| ChatGPT 요금제 | Plus·Pro·Business·Enterprise/Edu. Free·Go와 API 키에는 GitHub 코드 리뷰가 없습니다 |
| GitHub 권한 | 리뷰할 저장소에 push 이상. 브랜치 보호까지 하려면 admin |
| GitHub CLI | [gh](https://cli.github.com) 설치 후 `gh auth login`. PR 검사 파일까지 올리려면 `workflow` 권한이 필요합니다(아래 참고) |
| Python | 3.9 이상(macOS 기본 `python3`로 충분). 추가 패키지는 없습니다 |

### gh에 workflow 권한 주기

GitHub는 `.github/workflows/` 파일을 만들 때 토큰에 `workflow` 권한을 요구합니다. `gh auth login`의 기본 권한에는 없으므로, 도구가 PR 검사 파일을 만들 계획이면 시작 전에 확인하고 아래 명령을 안내한 뒤 멈춥니다. 저장소에는 아무것도 쓰지 않습니다.

```bash
gh auth refresh -h github.com -s workflow
```

gh에 계정이 여러 개면 리뷰할 저장소의 계정으로 먼저 바꿉니다(`gh auth switch -h github.com -u 계정`). PR 검사 없이 진행하려면 `--skip-ci`를 붙입니다.

## 쓰는 방법

세 가지 중 하나를 선택합니다. 결과는 같습니다.

### A. Claude Code에서 플러그인으로(추천)

Claude Code가 저장소를 읽고 그 저장소에 맞는 리뷰 기준을 써 줍니다.

```
/plugin marketplace add findex-hub/codex-review-setup
/plugin install codex-review-setup@findex-tools
```

설치한 뒤 리뷰를 붙일 저장소 폴더에서 "Codex 리뷰 세팅해 줘"라고 말합니다.

### B. 스킬 폴더만 복사

플러그인을 쓰지 않으면 `skills/codex-review-setup` 폴더를 `~/.claude/skills/`에 복사합니다. 사용법은 A와 같습니다.

```bash
git clone https://github.com/findex-hub/codex-review-setup.git
cp -R codex-review-setup/skills/codex-review-setup ~/.claude/skills/
```

### C. 스크립트만 실행(AI 없이)

리뷰 기준은 일반 틀로 들어가므로, 세팅 PR에서 저장소에 맞게 고친 뒤 병합합니다.

```bash
git clone https://github.com/findex-hub/codex-review-setup.git
cd 내-저장소
python3 ../codex-review-setup/skills/codex-review-setup/scripts/codex_review_setup.py
```

먼저 결과만 보고 싶으면 끝에 `--dry-run`을 붙입니다.

## 명령과 옵션

| 명령 | 하는 일 |
| --- | --- |
| `setup` (기본) | 1~6단계 전체 |
| `check` | 바꾸지 않고 1·3단계만 |
| `verify --pr 번호` | 열린 PR에 리뷰를 요청하고 응답 확인 |
| `protect` | 기본 브랜치에 필수 검사 걸기 |

| 옵션 | 뜻 |
| --- | --- |
| `--repo 소유자/이름` | 지금 폴더가 아닌 저장소를 세팅 |
| `--dry-run` | GitHub에 쓰지 않고 할 일만 보여 줌 |
| `--yes` | 묻지 않고 진행. 동의 화면은 이미 마쳤다고 보고, 브랜치 보호는 걸지 않음 |
| `--protect` | 묻지 않고 브랜치 보호까지 |
| `--skip-ci` | PR 검사 워크플로를 만들지 않음 |
| `--rules-file 파일` | 직접 쓴 리뷰 기준을 `AGENTS.md`에 넣음 |
| `--review-cap 숫자` | 한 PR의 리뷰 요청 상한(기본 3) |
| `--no-browser` | 동의 화면을 브라우저로 열지 않음(주소만 출력) |
| `--timeout 초` | Codex 응답을 기다릴 시간(기본 300) |
| `--check-name 이름` | 이미 있는 워크플로를 필수 검사로 걸 때 그 검사 이름 |

## 추가되는 파일

| 파일 | 내용 | 이미 있으면 |
| --- | --- | --- |
| `AGENTS.md`의 `## Code Review Rules` 절 | 봇이 PR을 볼 때 따르는 기준: 확인할 것, 지적하지 않을 것, 리뷰 횟수 상한 | 절이 있으면 건너뜀, 파일만 있으면 끝에 추가 |
| `.github/pull_request_template.md` | 요약 · 작성자 자가 체크 · 검증 · 한정·미확인 | 건너뜀 |
| `.github/workflows/codex-review-ci.yml` | PR마다 typecheck·lint·test·build(Node: pnpm·npm·yarn) 또는 pytest(Python) | PR마다 도는 워크플로가 하나라도 있으면 건너뜀 |

PR 검사는 `package.json`에 있는 스크립트만 돌립니다. 언어를 알아내지 못하면 만들지 않고 알려 줍니다.

## 문제 해결

| 증상 | 원인과 해결 |
| --- | --- |
| "gh가 GitHub에 로그인되어 있지 않습니다" | `gh auth login`을 실행합니다. 여러 계정을 쓰면 `gh auth switch`로 리뷰할 저장소의 계정을 선택합니다 |
| "workflow 권한이 필요합니다" | `gh auth refresh -h github.com -s workflow`로 권한을 더하거나 `--skip-ci`로 진행합니다 |
| "push 권한이 없습니다" | 저장소 관리자에게 push 권한을 받거나, 권한 있는 계정으로 실행합니다 |
| "Codex가 계정 연결 안내로 답했습니다" | `@codex review` 댓글을 단 GitHub 계정(gh 로그인 계정)이 ChatGPT Codex에 연결되어 있지 않다는 뜻입니다. 그 계정을 ChatGPT에 연결하거나, ChatGPT에 연결된 GitHub 계정으로 gh에 로그인해 `verify`를 다시 실행합니다 |
| 코드 리뷰 설정에 저장소가 안 보인다 | ChatGPT 계정 하나에는 GitHub 계정 하나만 연결됩니다. 저장소 주인 계정과 ChatGPT에 연결된 GitHub 계정이 다르면, 앱을 설치해도 목록에 나오지 않습니다. 연결된 계정을 저장소 협업자로 넣거나, 저장소 주인 계정으로 다시 연결합니다 |
| 5분 안에 Codex 응답이 없다 | 코드 리뷰 설정에서 그 저장소의 Review code가 켜져 있는지, Codex GitHub 앱의 접근 목록에 저장소가 있는지 확인한 뒤 `verify --pr 번호`로 다시 확인합니다 |
| "브랜치가 이미 있습니다" | 이전에 만든 세팅 PR이 있습니다. 그 PR을 쓰거나 `--branch 새이름`으로 실행합니다 |
| 브랜치 보호에서 "GitHub Pro가 필요" | 무료 계정의 비공개 저장소는 브랜치 보호를 쓸 수 없습니다. PR 검사는 그대로 돌고, 병합 전에 결과만 직접 확인하면 됩니다 |
| 세팅 PR의 CI가 실패한다 | 만들어진 워크플로는 일반 틀입니다. 실패한 명령을 저장소에 맞게 고치거나 워크플로 파일을 지우고 병합합니다 |

## 되돌리기

세팅 PR을 병합하기 전이면 PR을 닫고 `codex-review-setup` 브랜치를 지우면 됩니다. 병합한 뒤라면 추가된 세 파일(또는 `AGENTS.md`의 절)을 지우고, Codex를 끄려면 ChatGPT 코드 리뷰 설정에서 Review code를 끕니다.

## 개발

```bash
python3 -m unittest discover -s tests -v
```

테스트는 가짜 gh로 돌아가며 GitHub를 부르지 않습니다. 구조는 다음과 같습니다.

```text
.claude-plugin/          Claude Code 플러그인·마켓 정의
skills/codex-review-setup/
  SKILL.md               Claude Code가 따르는 절차
  scripts/               세팅 스크립트(파일 하나, 표준 라이브러리만)
  references/            리뷰 기준 틀
tests/                   단위 테스트
```

## 라이선스

MIT
