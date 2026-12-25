#!/bin/bash
# 모닝 브리핑 일일 발행(맥 전용). 이 폴더 안에서만 만들고 pipeline/mac/server.py가 보여준다.
# 발행한 뒤 맥 전용 깃허브 저장소(morning-briefing)에 올린다. 받아오지는(pull) 않으며, 올리기에 실패해도 맥 화면에는 영향이 없다.
#   발행 없이 시험:  NO_PUBLISH=1 bash pipeline/mac/run_mac.sh
#   다시 만들기:     FORCE=1 bash pipeline/mac/run_mac.sh
set -uo pipefail
export PATH="$HOME/.local/share/morning-dashboard/venv/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export GIT_TERMINAL_PROMPT=0
export LANG=ko_KR.UTF-8 LC_ALL=ko_KR.UTF-8 PYTHONIOENCODING=utf-8 PYTHONUTF8=1 TZ=Asia/Seoul
# 이 저장소의 기존 커밋과 같은 작성자
export GIT_AUTHOR_NAME=nofaildesignoffice GIT_COMMITTER_NAME=nofaildesignoffice
export GIT_AUTHOR_EMAIL=242958821+nofaildesignoffice@users.noreply.github.com
export GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"

ROOT="${MORNING_ROOT:-$(cd "$(dirname "$0")/../.." && pwd)}"
cd "$ROOT" || exit 1
DATE="${1:-$(date +%F)}"
NO_PUBLISH="${NO_PUBLISH:-0}"
mkdir -p logs "work/$DATE"
exec > >(tee -a "logs/$DATE.log") 2>&1
echo "===== $(date '+%F %T') 모닝 브리핑(맥) $DATE 시작 ====="

# 두 번 겹쳐 실행되지 않게 잠금
LOCK="$ROOT/work/.mac-run.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  if kill -0 "$(cat "$LOCK/pid" 2>/dev/null)" 2>/dev/null; then echo "이미 실행 중. 종료"; exit 0; fi
fi
echo $$ > "$LOCK/pid"
trap 'rm -f "$LOCK/pid"; rmdir "$LOCK" 2>/dev/null' EXIT

if [ -f "news/$DATE.json" ] && [ "${FORCE:-0}" != "1" ]; then echo "이미 발행됨. 종료"; exit 0; fi

python pipeline/fetch.py "$DATE" || { echo "[error] 수집 실패"; exit 1; }

python pipeline/markets.py "$DATE" || echo "[warn] 증시 수집 실패 — 증시 숫자 없이 진행"

SOCIAL_URL="$(python -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).as_uri())' "$ROOT/pipeline/social.mjs")"
timeout 900 ego-browser nodejs -e "await import('$SOCIAL_URL')" || echo "[warn] 소셜 수집 실패 — 레딧·X 없이 진행"

rm -f "work/$DATE/draft.json"
for attempt in 1 2; do
  echo "[edit] Claude 편집 시도 $attempt"
  timeout 2400 claude -p "morning-newsletter 스킬을 사용해 $DATE 호를 편집해. 작업 폴더는 현재 repo다. work/$DATE/draft.json을 쓰고 python pipeline/validate.py $DATE 를 통과시켜. 끝나면 분야별 건수만 한 줄로 보고해." \
    --model sonnet \
    --permission-mode acceptEdits \
    --allowedTools "Read" "Write" "Edit" "Glob" "Grep" "WebFetch" "WebSearch" "Skill" "Bash(python pipeline/validate.py:*)" "Bash(python pipeline/read.py:*)" \
    < /dev/null
  python pipeline/validate.py "$DATE" && break
  [ "$attempt" = 2 ] && { echo "[error] 검증 실패 — 발행하지 않음"; exit 1; }
done

if [ "$NO_PUBLISH" = "1" ]; then echo "[done] 시험 실행 완료 — 발행하지 않음"; exit 0; fi

python pipeline/publish.py "$DATE" || exit 1
echo "[done] 발행 완료 http://localhost:8780/#newsletter"
git add news state && git commit --quiet -m "newsletter: $DATE" -- news state || echo "[warn] 커밋 실패"
timeout 120 git push --quiet origin main && echo "[done] 깃허브 공개본 https://nofaildesignoffice.github.io/morning-briefing/" || echo "[warn] 깃허브 올리기 실패 — 다음 발행 때 함께 올라감"
