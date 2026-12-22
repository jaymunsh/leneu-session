---
description: 이 프로젝트에서 leneu-session을 끈다. 기록은 지우지 않는다
allowed-tools: Bash(python3:*)
---

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/session_hook.py" --project "${CLAUDE_PROJECT_DIR}" --stop`

위 결과를 그대로 사용자에게 전달한다. 추가 작업이나 질문은 하지 않는다.
