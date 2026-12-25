# Morning Dashboard (모닝 브리핑)

개인 아침 대시보드. 이 맥의 프로젝트 폴더가 서버다(`pipeline/mac/server.py`, 맥 `http://localhost:8780`, 폰은 같은 와이파이에서 `http://localhost:8780/connect`의 QR로 연결). **맥 전용이다.** 발행 후 `nofaildesignoffice/morning-briefing`에 push하며, 뉴스 공개본은 https://nofaildesignoffice.github.io/morning-briefing/ 에서 어디서나 열린다(기록 동기화는 맥 서버로 열었을 때만). 매일 06:30 맥의 launchd(`com.nofail.morning-briefing`)가 `pipeline/mac/run_mac.sh`를 실행한다.

## 구조
| 경로 | 역할 |
|---|---|
| `index.html` | 대시보드 UI(오늘=루틴·요약 / 뉴스레터=비서 브리핑+고수 인사이트+새 도구+6개 분야 / 기록=독서·공부·일기·인사이트, localStorage에 저장하고 맥 서버로 열면 폰·맥이 동기화). `?sample=1`이면 news/sample.json 시안 |
| `routine.json` | 사용자 루틴(사용자가 직접 관리, 편집 단계에서 수정 금지) |
| `sources.json` | 수집 출처 정본(관심사 `interests`, 분야별 RSS·Google News 검색어·HN, 전문가 `experts`, 새 도구 `tools`, 유튜브·레딧·X 계정, 출처별 "왜 보는지", 분야별 cap) |
| `pipeline/fetch.py` | 1단계 결정적 수집 → `work/<date>/candidates.json` |
| `pipeline/markets.py` | 1단계 보조. 증시·환율·금리(네이버 금융) → `work/<date>/markets.json`. 화면 숫자는 이 값을 그대로 쓴다 |
| `pipeline/social.mjs` | 2단계 에고라이트로 레딧·X 수집 → `work/<date>/social.json` |
| `.claude/skills/morning-newsletter/` | 3단계 편집 스킬(비서 말투의 briefing·voices·radar·sections) → `work/<date>/draft.json` |
| `pipeline/validate.py` | 4단계 검증(URL 조작·발언 조작·중복·cap) — 실패 시 발행 차단 |
| `pipeline/publish.py` | 5단계 `news/<date>.json`, `news/index.json`, `state/seen.json`(14일 기억) 갱신 |
| `pipeline/voice_server.py` | 음성 기록 도우미(127.0.0.1:8770, 로그인 시 작업 스케줄러 `MorningVoice`가 pythonw로 실행). 쓰기 페이지 🎙 → faster-whisper large-v3(GPU, int8_float16) 받아쓰기 → `claude -p --model sonnet`으로 항목별 정리. CUDA DLL은 pip `nvidia-cublas-cu12`·`nvidia-cudnn-cu12`. 로그 `logs/voice.log` |
| `pipeline/mac/run_mac.sh` | 맥용 일일 발행(현재 정본). 1~5단계를 순서대로 실행하고 `news/`에 발행한 뒤 push한다. pull은 하지 않는다. 파이썬 환경은 `~/.local/share/morning-dashboard/venv` |
| `pipeline/mac/server.py` | 화면 서비스·기록 동기화·음성 도우미 전달(launchd `com.nofail.morning-server`). 기록은 `data/records.json`, 접속 키는 `~/.local/share/morning-dashboard/access-key` |
| `pipeline/mac/voice_mac.py` | 맥용 음성 기록 도우미(launchd `com.nofail.morning-voice`, 로그인 시 자동). `voice_server.py`를 재사용하고 받아쓰기만 mlx-whisper로 바꾼다. 환경은 `~/.local/share/morning-dashboard/venv-voice` |

## 규칙
- `data/`는 개인 기록이다. 저장소가 공개이므로 절대 커밋하지 않는다(.gitignore).
- 편집 단계는 `work/<date>/draft.json`만 쓴다. `index.html`, `routine.json`, `sources.json`, `pipeline/`은 건드리지 않는다.
- 모든 뉴스·발언 URL은 수집 단계에서 나온 URL 그대로여야 한다(validate.py가 강제).
- 수동 실행(맥): `bash pipeline/mac/run_mac.sh` (이미 발행된 날 다시 만들려면 앞에 `FORCE=1`, 발행 없이 시험하려면 `NO_PUBLISH=1`).
