#!/usr/bin/env python3
"""leneu-session 훅 공용 (Stop / PreCompact / PostCompact / SessionStart / SessionEnd / PreToolUse).

자기검증: python3 session_hook.py --selftest
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatch
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows. 잠그지 않아도 다시 읽고 자기 칸만 고친다
    fcntl = None


DIR = ".leneu-session"
DEFAULTS = {"context_window": 1000000, "clear_recommend_pct": 30, "checkpoint_every_pct": 5, "keep_log_days": 0, "keep_handoffs": 0}
MIN_INTERVAL = 20000  # 기본(1M)보다 작은 창에서 체크포인트 사이의 최소 토큰. 200K의 5%는 1만이라 너무 잦다
LOCK_WAIT = 0.5  # 상태 저장은 몇 ms면 끝난다. 이보다 오래 잠겨 있으면 저장을 포기한다
MAX_DEFER = 8  # 완료 알림이 끝내 안 오는 작업을 이 횟수의 Stop까지만 기다린다
PENDING = ".pending-checkpoint.md"  # 세션을 모를 때(예전 버전, 테스트) 쓰는 이름
PENDING_OF = re.compile(r"^\.pending-checkpoint-([\w-]{1,8})\.md$")
MAX_INJECT = 8000
# additionalContext가 10,000자를 넘으면 파일로 빠지고 앞 2,000자만 전달된다 (공식 문서, 2026-12-02 실측). 안내문까지 합쳐 이 안에 둔다
CONTEXT_CAP = 9500
MAX_OTHERS = 5  # 다른 터미널 작업은 최근 것만 알린다
TURNS_ROOM = 2000
OWNER_ROOM = 2000  # 이어갈 때 넣는 오너의 말. 전체 상한에서 남는 자리만 쓴다
FLUSH_WAIT = 2.0
HEADER = re.compile(r"^## (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) (turn|checkpoint|compact)\b.*$", re.M)
USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
EDIT_TOOLS = {"Edit", "Write", "NotebookEdit", "MultiEdit"}
AGENT_TOOLS = {"Agent", "Task"}  # Task는 예전 이름
SYSTEM_TAG = re.compile(
    r"<(system-reminder|task-notification|command-[a-z-]+|local-command-[a-z-]+)>.*?</\1>", re.S
)
COMMAND = re.compile(r"\s*(?:<command-message>.*?</command-message>\s*)?<command-name>(.*?)</command-name>", re.S)
COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
# Orca는 오너의 말 앞에 "[Orca: …]" 같은 덩어리를 붙인다. 뒤에 <<< 자료 >>>가 딸리기도 한다 (2026-12-22 실제 기록)
ORCA_HEAD = re.compile(r"^\[(?:Orca\b|Your (?:SOUL\.md|MEMORY\.md|memory/)|Conversation context carried|End of prior )", re.M)
ORCA_BLOCK = re.compile(  # 어디서 끝나는지 아는 것만. SOUL.md와 규칙 갱신은 끝이 없어 뒤의 말과 가를 수 없다
    r"\[(?:Orca: |Your MEMORY\.md |Your memory/ |End of prior )(?:"
    r"[^\n]*:\n<<<\n.*?\n>>>\n[^\n]*\](?=\n|$)"
    r"|[^\n]*\](?=\n|$)(?:(?:\n(?:Changed|Added|Removed):[^\n]*)*\n<<<\n.*?\n>>>)*)", re.S)
MAIL = "──── From: "  # 다른 에이전트가 보낸 메일
# 봇 대화가 바깥(Slack·GitHub 등)이나 다른 사람과 이어졌다는 Orca의 표식. 바깥 연결은 바깥 메시지나 바깥 이벤트로만 생기고
# 둘 다 대화에 아래 글을 남긴다 (2026-12-22, Orca 1.4.316 코드로 확인. 실제 스레드 기록으로는 못 봤다)
OUTSIDE = re.compile(r"^(?:\[Orca: [^\n]* · from |\[Orca: their message\]|Only \[Orca: |\[Orca event: |\[Orca sent this "
                     r"|\[Orca: this (?:chat|message) is |\[Orca: this mail did not come from "
                     r"|\[Orca: [^\n]*\byour final message )", re.M | re.I)
# 사람이 치지 않은 글: 자료 덩어리, Orca·워커가 보내는 정해진 문구
NOT_OWNER = re.compile(r"^(?:<<<|>>>)$|\A(?:<[a-z]|You have \d+ orchestration message|You are working inside Orca"
                       r"|Orca restarted\.|## First run$|Look around: find |Name this chat from |This is a naming-only task)", re.M)
PASTED = re.compile(r"<pasted_content\b.*?(?:</pasted_content[^>]*>|\Z)", re.S)
# 혼자서는 뜻이 없는 답. 자모·숫자·기호를 뺀 뒤에 본다
EMPTY_REPLY = re.compile(r"(?:네|넵|예|응|웅|어|음|그래|좋아|오케이|굿|고고|계속|이어서|마저|일단|그럼|바로)*"
                         r"(?:진행)?(?:해|해줘|하자|해봐|해보자)?|ok|okay|yes|yep|go|continue|proceed|sure|thanks", re.I)
# re.A: 한글은 글자로 치지 않아 "키는sk-…를"처럼 붙어 있어도 키만 가린다. 평범한 말이 걸리는 sk-와 Bearer는 숫자가 있어야 한다.
# sk-의 {0,80}과 eyJ 앞의 조건은 같은 글을 되풀이해 훑지 않게 한다
SECRET = re.compile(
    r"\bsk-(?=[\w-]{0,80}\d)[\w-]{16,}|\bgh[pousr]_\w{16,}|\bgithub_pat_\w{10,}|\bglpat-[\w-]{16,}|\bnpm_[A-Za-z0-9]{30,}"
    r"|\bA[KS]IA[0-9A-Z]{16}\b|\bAIza[\w-]{30,}|\b[sr]k_live_\w{16,}|\bxox[a-z]-[\w-]{8,}|\bxapp-[\w-]{8,}"
    r"|\bBearer\s+(?=[\w.~+/-]*\d)[\w.~+/-]{10,}|(?<![\w-])eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+"
    # 개인 키는 끝줄까지. 끝줄이 없으면(잘린 기록) 키로 보이는 줄까지만 가려 뒤의 글을 지우지 않는다
    r"|-----BEGIN [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
    r"(?:(?:[\w\s+/=:,.\\\"'>|]|-(?!----))*-----END [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----|(?:[\s\\\"'>|]*[A-Za-z0-9+/=]{20,})+)", re.A
)
# 백그라운드 Bash·모니터는 기다리지 않는다. 개발 서버처럼 끝나지 않는 명령이 흔하다 (실제 기록 13세션 중 다수)
NO_WAIT_TASKS = {"shell", "monitor"}
DONE_STATUSES = {"completed", "failed", "killed", "stopped"}
# Orca 봇: 홈 채팅만 기록한다. 스레드·자동화 대화의 마지막 답은 Slack 등 바깥에 그대로 올라간다
ORCA_HOME = "Home"  # Orca가 홈 채팅에 붙이는 이름. 자동화는 Tidy-up 등, 스레드는 스레드 제목 (Orca 1.4.281 확인)
NEW_CHAT = ".new-chat"  # 홈 채팅이 new-chat을 실행하며 남기는 표식. 다음 새 홈 채팅이 이 세션을 잇는다
NEW_CHAT_WINDOW = 24 * 3600  # 새 홈 채팅은 첫 메시지가 와야 시작된다 (2026-12-02 실측 3분 14초). 이름으로 거르므로 넉넉해도 된다
NEW_CHAT_CMD = re.compile(r"\bbot\s+new-chat\b")
OWN_ONLY = "*own*"  # 세션 목록에 넣으면 그 세션들의 표시가 있는 기록만 쓴다. 표시 없는 기록도, 폴더의 최신 기록도 쓰지 않는다
TITLE_CHUNK = 64 * 1024  # 대화 이름은 수십 줄마다 다시 붙는다 (2026-12-18 실측: 3,691줄에 152번). 끝에서 이만큼씩 거꾸로 읽는다


def find_root(cwd):
    """켜져 있는 프로젝트 루트. 가장 가까운 .git 또는 홈 위로는 올라가지 않는다."""
    start = Path(cwd or os.getcwd()).resolve()
    home = Path.home().resolve()
    for d in (start, *start.parents):
        if d == home:  # 홈에 폴더가 있어도 하위 전체를 기록하게 두지 않는다
            return None
        if (d / DIR).is_dir():
            return None if (d / DIR / "disabled").exists() else d
        if (d / ".git").exists():
            return None
    return None


def work_dir(cwd, transcript, init=False):
    """기록할 프로젝트를 찾기 시작할 폴더. cwd는 대화 도중의 cd를 따라가므로 Claude Code를 시작한 폴더(CLAUDE_PROJECT_DIR)를 먼저 본다.
    그 폴더가 켜져 있지 않으면 예전처럼 cwd를 쓰되, 켤 때(init)와 봇이 얽힌 때는 쓰지 않는다. 옮겨 간 하위 폴더가 켜지거나,
    봇의 스레드가 다른 프로젝트에 기록되면 안 된다.
    대화 도중 worktree로 들어가면(EnterWorktree) 그 worktree가 프로젝트다. 이때는 대화 기록의 폴더 이름도 worktree 경로로 바뀐다.
    cd로 다른 worktree에 간 때에는 바뀌지 않는다 (2026-12-22, Claude Code 2.1.354 실측)."""
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if not project:
        return cwd
    here = Path(cwd or os.getcwd()).resolve()
    chat = Path(transcript).parent.name if transcript else None
    # ponytail: 아주 긴 경로는 Claude Code가 폴더 이름을 줄여 맞지 않는다. 그때는 시작한 폴더에 기록한다
    if any((d / ".git").is_file() and re.sub(r"[^A-Za-z0-9]", "-", str(d)) == chat for d in (here, *here.parents)):
        return str(here)
    if init or find_root(project) or in_bot_folder(project) or in_bot_folder(here) or not find_root(here):
        return project
    return str(here)


def _read_json_dict(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_config(root, window=None):
    """window: 훅이 알려 준 창 크기(Claude Code 2.1.345부터). 직접 적은 값이 먼저고, 둘 다 없으면 기본값이다."""
    raw = _read_json_dict(root / DIR / "config.json")
    defaults = {**DEFAULTS, "context_window": window} if type(window) is int and window > 0 else DEFAULTS
    return {
        k: raw[k] if isinstance(raw.get(k), (int, float)) and not isinstance(raw.get(k), bool) and raw[k] > 0 else v
        for k, v in defaults.items()
    }


def load_state(root):
    return {
        sid: sess for sid, sess in _read_json_dict(root / DIR / ".state.json").items()
        if isinstance(sess, dict) and isinstance(sess.get("last_ckpt", 0), (int, float))
    }


def _lock(root):
    """상태 폴더를 잠근 fd. 닫으면 풀리고, 훅이 도중에 죽어도 풀린다. 못 잠그면 None."""
    fd = os.open(root / DIR, os.O_RDONLY)
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.01)
        except OSError:  # 잠금을 지원하지 않는 디스크. 예전처럼 잠그지 않고 저장한다
            return fd


def save_state(root, changed):
    """바뀐 세션 칸만 최신 상태에 덮어쓴다. 같은 폴더의 다른 세션이 그 사이 저장한 것을 지우지 않는다.
    쓰다가 죽어도 깨지지 않게 교체한다. 끝내 못 잠그면 저장하지 않는다. 다음 턴에 한 번 더 적힐 수 있지만 남의 칸은 안전하다.
    저장하지 못하면 오류만 적고 False를 준다. 저장 때문에 이미 만든 안내문을 버리지 않는다."""
    lock = None
    try:
        lock = _lock(root) if fcntl else None
        if fcntl and lock is None:
            raise TimeoutError(f"상태 파일 잠금을 {LOCK_WAIT}초 안에 얻지 못해 저장하지 못했습니다")
        state = load_state(root)
        for sid, sess in changed.items():
            state.pop(sid, None)
            state[sid] = sess  # 최근에 쓴 세션이 뒤에 온다
        fd, tmp = tempfile.mkstemp(dir=root / DIR, prefix=".state-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(state, f)
            os.replace(tmp, root / DIR / ".state.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return True
    except OSError as e:  # TimeoutError도 OSError다
        log_error(root, e)
        return False
    finally:
        if lock is not None:
            os.close(lock)


def log_error(root, exc):
    if root is None:
        return
    try:
        with (root / DIR / "hook-errors.log").open("a") as f:
            f.write(f"{type(exc).__name__}: {exc}\n")
    except OSError:
        pass


def _read_from(path, start):
    """대화 기록을 start 바이트부터 읽어 (항목들, 다음에 읽을 위치)를 준다. 항목의 "_pos"는 그 줄이 시작하는 위치다."""
    out = []
    if not path or not Path(path).is_file():
        return out, start
    with open(path, "rb") as f:
        f.seek(start)
        for line in f:
            try:
                e = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                if not line.endswith(b"\n"):  # 아직 쓰는 중인 줄. 다음에 이 줄부터 다시 읽는다
                    break
                e = None
            if isinstance(e, dict):
                e["_pos"] = start
                out.append(e)
            start += len(line)
    return out, start


def load_new(path, sess):
    """지난번 마지막 항목(커서)부터 읽는다. 기록이 짧아졌거나 그 자리에 커서가 없으면 전체를 읽는다."""
    pos, cursor = sess.get("pos"), sess.get("cursor")
    if cursor and isinstance(pos, int) and pos > 0:
        entries, end = _read_from(path, pos)
        if entries and entries[0]["_pos"] == pos and entries[0].get("uuid") == cursor:
            return entries, end
    return _read_from(path, 0)


def _message(entry):
    m = entry.get("message")
    return m if isinstance(m, dict) else {}


def _last_main_text(entries):
    for e in reversed(entries):
        if e.get("type") == "assistant" and not e.get("isSidechain"):
            text = _text(_message(e).get("content")).strip()
            if text:
                return text
    return None


def load_settled(path, message, sess=None, wait=None):
    """Stop 시점에 마지막 응답이 아직 transcript에 안 쓰였을 수 있어 잠깐 기다린다.
    늦게 읽으면 토큰 수가 한 턴 밀리고 결과가 비어서 기록된다."""
    entries, end = load_new(path, sess or {})
    if not message:
        return entries
    deadline = time.monotonic() + (FLUSH_WAIT if wait is None else wait)
    while _last_main_text(entries) != message.strip() and time.monotonic() < deadline:
        time.sleep(0.05)
        more, end = _read_from(path, end)
        entries += more
    return entries


def context_tokens(entries):
    """마지막 메인 응답이 쓴 컨텍스트 크기. 출력 토큰은 포함하지 않는다."""
    for e in reversed(entries):
        if e.get("isSidechain") or e.get("type") != "assistant":
            continue
        usage = _message(e).get("usage")
        if not usage or not isinstance(usage, dict):
            continue
        try:
            total = sum(usage.get(k, 0) for k in USAGE_KEYS)
        except TypeError:
            return None
        if total > 0:  # 합성 오류 메시지는 usage가 0이다
            return total
    return None


def _tokens(entries, sess):
    """새로 읽은 부분에 토큰 수가 없으면 지난번에 본 값을 쓴다."""
    tokens = context_tokens(entries)
    if tokens is None:
        return sess.get("tokens")
    sess["tokens"] = tokens
    return tokens


def _text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        b["text"] for b in content
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    )


def _prompt(text):
    """슬래시 명령은 `/이름 인자`로 적는다. 펼쳐진 본문은 isMeta로 따로 온다."""
    command = COMMAND.match(text)
    if not command:
        return SYSTEM_TAG.sub("", text).strip(), False
    args = COMMAND_ARGS.search(text)
    return f"{command.group(1)} {args.group(1) if args else ''}".strip(), True


def owner_text(text):
    """사람이 한 말만. 앞에 붙은 Orca 글은 떼고, 사람이 한 말이 아니거나 어디부터인지 모르면 None."""
    if MAIL in text:
        return None
    heads = list(ORCA_HEAD.finditer(text))
    if heads:
        block = ORCA_BLOCK.match(text, heads[-1].start())
        text = text[block.end():].strip() if block else ""
    return text if text and not NOT_OWNER.search(text) else None


def _queued_prompt(entry):
    """모델이 일하는 도중 입력한 메시지는 user 항목이 아니라 queued_command 첨부로만 남는다."""
    a = entry.get("attachment")
    return _text(a.get("prompt")) if isinstance(a, dict) and a.get("type") == "queued_command" else None


def waiting_on(tasks):
    """Stop 입력의 background_tasks 중 끝나기를 기다릴 서브에이전트가 있는가 (필드는 2.1.145+, 2026-12-02 실측.
    플러그인 최소 버전은 Stop additionalContext 때문에 2.1.163).
    키가 없으면 기다리지 않는다. MAX_DEFER를 넘겼을 때와 같은 결과다."""
    return any(isinstance(t, dict) and t.get("type") not in NO_WAIT_TASKS and t.get("status") not in DONE_STATUSES
               for t in tasks or [])


def _delegation(tool_input):
    """서브에이전트에 맡긴 일: 종류(모델)와 짧은 설명. 전체 지시문은 원본 기록의 subagents/에 있다."""
    kind = tool_input.get("subagent_type")
    kind = kind if isinstance(kind, str) and kind else "general-purpose"
    picked = "/".join(v for v in (tool_input.get("model"), tool_input.get("effort")) if isinstance(v, str) and v)
    desc = tool_input.get("description")
    return (f"{kind}({picked})" if picked else kind) + (f" {desc}" if isinstance(desc, str) and desc else "")


def _model_tag(entry):
    """응답한 모델과 추론 수준. 세션 중에도 바뀐다 (2026-12-02 실측: 응답마다 message.model과 effort)."""
    model = _message(entry).get("model")
    if not isinstance(model, str) or not model or model.startswith("<"):  # <synthetic> 오류 메시지
        return None
    effort = entry.get("effort")
    model = model[len("claude-"):] if model.startswith("claude-") else model  # removeprefix는 3.9부터
    return f"{model}/{effort}" if isinstance(effort, str) and effort else model


def parse_turns(entries):
    """사람이 보낸 요청마다 턴 하나. 시스템이 끼워 넣은 user 항목은 턴이 아니다."""
    turns = []
    for e in entries:
        if e.get("isSidechain"):
            continue
        content = _message(e).get("content")
        queued = _queued_prompt(e)
        if e.get("type") == "user" or queued is not None:
            if e.get("isMeta") or e.get("isCompactSummary"):
                continue
            prompt, command = _prompt(_text(content) if queued is None else queued)
            if prompt and not prompt.startswith("[Request interrupted"):
                turns.append({"prompt": prompt, "reply": "", "tools": [], "files": [], "agents": [], "command": command})
        elif e.get("type") == "assistant" and turns:
            turn = turns[-1]
            turn["model"] = _model_tag(e) or turn.get("model")
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and _text([b]).strip():
                    turn["reply"] = (turn["reply"] + "\n\n" + b["text"].strip()).strip()
                elif b.get("type") == "tool_use":
                    name = b.get("name")
                    turn["tools"].append(name if isinstance(name, str) else "?")
                    tool_input = b.get("input")
                    path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
                    if name in EDIT_TOOLS and isinstance(path, str) and path not in turn["files"]:
                        turn["files"].append(path)
                    if name in AGENT_TOOLS and isinstance(tool_input, dict):
                        turn["agents"].append(_delegation(tool_input))
    # /clear 같은 로컬 명령은 응답이 없다. 마지막 항목은 응답이 아직 안 쓰였을 수 있어 남긴다
    return [t for t in turns[:-1] if not t["command"] or t["reply"] or t["tools"]] + turns[-1:]


def mask_secrets(text):
    return SECRET.sub("[비밀값 가림]", text)


def _clip(s, n, tail=False):
    s = " ".join(s.split())
    if len(s) <= n:
        return s
    return "…" + s[1 - n:] if tail else s[: n - 1] + "…"


def render_turn(turn, now, session=None):
    """가린 뒤에 자른다. 잘린 비밀값 조각은 패턴에 걸리지 않는다."""
    # 앞에 붙은 Orca 글을 두면 400자로 자를 때 오너의 말이 잘려 나간다. 큰 기록을 다 읽을 때 느려지지 않게 적을 턴만 뗀다
    prompt = mask_secrets(owner_text(turn["prompt"]) or turn["prompt"])
    reply = mask_secrets(turn["reply"])
    files = mask_secrets(", ".join(turn["files"]))
    agents = " · ".join(_clip(mask_secrets(a), 80) for a in dict.fromkeys(turn.get("agents", [])))
    tag = (f" session={session[:8]}" if session else "") + (f" model={turn['model']}" if turn.get("model") else "")
    lines = ["", f"## {now:%Y-%m-%d %H:%M} turn{tag}", f"**요청:** {_clip(prompt, 400)}"]
    if reply:
        lines.append(f"**결과:** {_clip(reply, 600, tail=True)}")  # 결론은 끝에 있다
    if files:
        lines.append("**변경:** " + files)
    if turn["tools"]:
        lines.append("**도구:** " + ", ".join(dict.fromkeys(turn["tools"])))
    if agents:
        lines.append("**위임:** " + _clip(agents, 400))
    return "\n".join(lines) + "\n"


def append_log(root, text, now):
    path = root / DIR / "logs" / f"{now:%Y-%m-%d}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", errors="backslashreplace") as f:  # 짝 없는 서로게이트가 올 수 있다
        f.write(text)
    return path


def decide_checkpoint(cfg, sess, tokens):
    window = cfg["context_window"]
    over = tokens >= window * cfg["clear_recommend_pct"] / 100
    if over and not sess.get("recommended"):  # 기준을 넘은 첫 턴에 바로 권한다. 간격을 기다리지 않는다
        return "checkpoint+clear"
    every = window * cfg["checkpoint_every_pct"] / 100
    if window < DEFAULTS["context_window"]:
        every = max(every, MIN_INTERVAL)
    if tokens - sess["last_ckpt"] < every:
        return "none"
    return "checkpoint+clear" if over else "checkpoint"


def pending_path(root, session=None):
    """세션마다 따로 둔다. 같은 폴더의 다른 터미널이 남의 체크포인트를 자기 이름으로 옮기지 않게."""
    return root / DIR / (f".pending-checkpoint-{session[:8]}.md" if session and session != "?" else PENDING)


# 체크포인트 항목. 화면에 그대로 보이므로 짧게 쓴다
CHECKPOINT_SECTIONS = (
    "현재 작업의 요구와 사용자 정정(원문 그대로. 이전 체크포인트의 원문도 잇되 끝난 작업 것은 뺌) / "
    "확인된 사실(경로·명령·값·에러. 확인 못 한 것은 '추정:', 답을 모르는 것은 '안 됨'으로 단정하지 말고 '미확인:'으로 따로) / 서브에이전트 결과(결론·근거 파일·아직 반영 안 한 것) / "
    "변경 파일과 검증 여부 / 결정(고른 것, 버린 것, 이유) / "
    "막다른 길(실패한 시도와 이유) / 완료 기준(무엇이 되면 끝인가) / 다음 액션(1~3개, 파일 경로 포함. 항목 앞에 표시: 오너가 시킨 일만 [오너 요청], 오너의 답을 기다리는 일과 내 생각은 [내 제안])"
)


def checkpoint_reason(root, recommend_clear, session=None, home=False):
    """화면에 그대로 보이므로 짧게 쓴다."""
    answer = "체크포인트 저장"
    if recommend_clear:
        answer += " · 새 대화 시작 추천 (/clear)"
    lines = [
        f"leneu-session 체크포인트 시점입니다. 다른 작업 없이 {pending_path(root, session)} 하나만 Write로 쓰고 "
        f"'{answer}'라고만 답하세요.",
        "### 헤더로 아래 순서대로, 해당 없는 항목은 빼고 6000자 이내, 비밀값 없이 씁니다: " + CHECKPOINT_SECTIONS,
    ]
    if recommend_clear and home:  # new-chat은 봇의 홈 채팅에만 있는 길이다
        lines.append("new-chat은 직접 실행하지 말고, 오너가 \"새로 시작해줘\"처럼 말할 때만 실행하세요.")
    return "\n".join(lines)


def _demote(body):
    """모델이 쓴 #, ## 헤더를 ###로 내린다. 코드 블록 안은 그대로 두되 로그 헤더 모양만 깬다."""
    out, fence = [], False
    for line in body.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif fence:
            line = " " + line if HEADER.match(line) else line
        else:
            line = re.sub(r"^#{1,2} ", "### ", line)
        out.append(line)
    return "\n".join(out)


def consume_pending(root, tokens, session_id, transcript_path, now, pending=None):
    """모델이 쓴 임시 파일을 로그로 옮긴다. 헤더와 시각은 훅이 붙인다.
    자기 세션의 파일을 먼저, 없으면 세션 없는 예전 이름의 파일을 옮긴다."""
    if pending is None:
        pending = next((p for p in (pending_path(root, session_id), root / DIR / PENDING) if p.exists()), None)
    if pending is None or not pending.exists():
        return False
    body = pending.read_text(errors="replace").strip()
    if body:
        body = mask_secrets(_demote(body))
        append_log(root, (
            f"\n## {now:%Y-%m-%d %H:%M} checkpoint tokens={tokens or '?'} session={session_id[:8]}\n"
            + (f"**원본:** {transcript_path}\n" if transcript_path else "")
            + f"{body}\n"
        ), now)
    pending.unlink()
    return bool(body)


def _new_turns(entries, cursor):
    """커서 뒤의 턴들. 커서를 모르면 이전 턴이 이미 기록됐거나 기록하면 안 되는 것일 수 있어
    (상태 파일 손상, 세션 중간에 켜기, fork) 마지막 턴만 남긴다. 로그는 지울 수 없기 때문이다."""
    if cursor:
        for i, e in enumerate(entries):
            if e.get("uuid") == cursor:
                return parse_turns(entries[i + 1:])
    return parse_turns(entries)[-1:]


def owner_chats_only(handler):
    """봇 폴더에서는 홈 채팅과 오너가 직접 연 사이드 채팅만 처리한다. 스레드·자동화 대화의 마지막 답은 Slack 등 바깥에
    그대로 올라가므로 기록도 체크포인트 요청도 하지 않는다. SessionStart는 기록이 생기기 전에 오므로 bot_context가 따로 판단한다."""
    def run(data):
        root = find_root(data.get("cwd"))
        if root is not None and is_orca_bot(root) and not _bot_chat(root, data):
            return None
        return handler(data)
    run.__name__ = handler.__name__
    return run


def _bot_chat(root, data):
    """이 봇 대화가 "home"인지 "side"(오너가 직접 연 채팅)인지. 어느 쪽인지 모르면 None이고 아무것도 하지 않는다.
    홈: 지금 이름이 Home. 이름은 바뀔 수 있어(Home (fork)→Home, Home→다른 이름) 매번 읽고, 못 읽을 때만 마지막 판정을 쓴다.
    사이드: 이름이 처음에 자동으로 붙었고(_auto_named), 바깥 표식(OUTSIDE)이 한 번도 없었다. 바깥에서 온 스레드도 이름은
    자동으로 붙을 수 있어 둘 다 본다. 표식을 한 번이라도 보면 그 채팅(Orca id)은 /clear 뒤에도 계속 바깥으로 본다."""
    sid, path, chat = data.get("session_id"), data.get("transcript_path"), os.environ.get("ORCA_AGENT_SESSION_ID")
    state = load_state(root)
    sess = state.get(sid, {})
    if not sess.get("side"):
        title = _title(path)
        if title is None and sess.get("home"):
            return "home"
        home = title == ORCA_HOME
        if sid and (bool(sess.get("home")) != home or home and chat and sess.get("orca") != chat):
            sess = {k: v for k, v in sess.items() if k not in ("home", "orca")}
            if home:
                sess.update({"home": True, **({"orca": chat} if chat else {})})  # /clear 뒤에도 같은 Orca id로 이 세션을 찾는다
            save_state(root, {sid: sess})
        if home:
            return "home"
        if not _auto_named(path):
            return None
    if not (sid and chat) or _went_outside(state, chat):
        return None
    entries, seen = _read_from(path, sess.get("seen", 0))
    sess = {k: v for k, v in sess.items() if k != "side"}
    if any(OUTSIDE.search(_typed(e)) for e in entries):
        save_state(root, {sid: {**sess, "orca": chat, "outside": True}})
        return None
    if [e.get("customTitle") for e in entries if e.get("type") == "custom-title"][-1:] == [ORCA_HOME]:
        save_state(root, {sid: sess})
        return _bot_chat(root, data)  # 사이드 채팅이 홈이 됐다
    save_state(root, {sid: {**sess, "side": True, "orca": chat, "seen": seen}})
    return "side"


def _went_outside(state, chat):
    return any(s.get("outside") and s.get("orca") == chat for s in state.values())


def _typed(entry):
    """대화에 들어온 글. 도구 결과는 뺀다."""
    return (_text(_message(entry).get("content")) if entry.get("type") == "user" else _queued_prompt(entry)) or ""


def _auto_named(path):
    """처음 붙은 이름이 자동으로 지은 이름(ai-title)인가. 자동화·메일·`--chat new`로 열린 대화와 홈은 Orca가 정한 이름(custom-title)이
    맨 앞에 온다. 오너가 이름을 바꾸면 custom-title이 뒤에 붙으므로 처음 것만 본다
    (2026-12-22 실제 기록: 오너가 연 채팅 12개 모두 ai-title, 나머지 이름 있는 대화는 모두 custom-title이 먼저)."""
    try:
        with open(path, "rb") as f:
            for line in f:
                if b'"ai-title"' in line or b'"custom-title"' in line:
                    try:
                        kind = json.loads(line).get("type")
                    except (ValueError, AttributeError):
                        continue
                    if kind in ("ai-title", "custom-title"):
                        return kind == "ai-title"
    except (OSError, TypeError):
        pass
    return False


def _title(path):
    """대화의 지금 이름: 기록에 마지막으로 붙은 custom-title. Orca fork 대화는 앞에 원래 대화가 복사돼
    "Home (fork)"가 수백 줄 뒤에, 그 다음에 "Home"이 붙는다. 봇 기록은 100MB를 넘기도 해 끝에서 거꾸로 읽는다.
    ponytail: 이름이 아예 없는 대화는 매번 끝까지 읽는다. 봇 대화는 모두 이름이 있어 아직 문제 없다."""
    try:
        with open(path, "rb") as f:
            end, tail = f.seek(0, 2), b""
            while end > 0:
                start = max(0, end - TITLE_CHUNK)
                f.seek(start)
                lines = (f.read(end - start) + tail).split(b"\n")
                tail, end = (b"", 0) if start == 0 else (lines.pop(0), start)  # 잘린 첫 줄은 다음 조각과 붙인다
                for line in reversed(lines):
                    if b'"custom-title"' not in line:
                        continue
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(e, dict) and e.get("type") == "custom-title" and isinstance(e.get("customTitle"), str):
                        return e["customTitle"]
    except (OSError, TypeError, ValueError):
        pass
    return None


def _orca_home_now(root):
    """SessionStart에는 대화 기록 파일이 아직 없다. 훅이 끝난 뒤에 생긴다 (2026-12-02 실측).
    그래서 이 대화의 Orca id(ORCA_AGENT_SESSION_ID)가 봇의 홈 채팅 id인지 Orca에 묻는다. 모르면 아니다."""
    me = os.environ.get("ORCA_AGENT_SESSION_ID")
    try:
        bot = json.loads((root / "bot.json").read_text())["id"]
        out = subprocess.run([os.environ.get("ORCA_CLI_COMMAND") or "orca", "bot", "chats", "--bot", bot, "--json"],
                             capture_output=True, text=True, timeout=5)
        chats = json.loads(out.stdout)["result"]["chats"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False
    return bool(me) and any(isinstance(c, dict) and c.get("id") == me and c.get("home") for c in chats)


@owner_chats_only
def on_stop(data):
    root = find_root(data.get("cwd"))
    if root is None:
        return
    now = datetime.now()
    sid = data.get("session_id") or "?"
    transcript = data.get("transcript_path") or ""
    active = bool(data.get("stop_hook_active"))
    message = data.get("last_assistant_message")
    state = load_state(root)
    sess = state.setdefault(sid, {})
    entries = load_settled(transcript, message, sess)

    output = None
    try:
        # 체크포인트 지시는 첨부로 들어와 턴이 아니다. 그 사이 사용자가 입력한 메시지는 여기서 남겨야 한다
        _record_turns(root, entries, sess, message, now, sid)

        tokens = _tokens(entries, sess)
        consume_pending(root, tokens, sid, transcript, now)
        handoff = latest_handoff(root, _lineage(root, sid, state))
        handoff_id = str(handoff[1]) + str(handoff[1].stat().st_mtime) if handoff else None

        if tokens is not None:
            if "last_ckpt" not in sess or tokens < sess["last_ckpt"]:  # 첫 측정 또는 압축 직후
                sess["baseline"] = sess["last_ckpt"] = tokens
                sess["handoff_seen"] = handoff_id
                sess.pop("recommended", None)
            if handoff_id != sess.get("handoff_seen"):  # 방금 수동으로 남겼으니 겹쳐 쓰지 않는다
                sess["handoff_seen"] = handoff_id
                sess["last_ckpt"] = tokens
            # plan 모드에서는 훅이 허용해도 쓰기마다 허락 창이 뜬다 (2026-12-22 실측). 벗어난 뒤의 Stop에서 요청한다
            elif not active and data.get("permission_mode") != "plan" and not is_noninteractive(_entrypoint()):
                window = data.get("context_window")
                window = window.get("context_window_size") if isinstance(window, dict) else None
                action = decide_checkpoint(load_config(root, window), sess, tokens)
                # 서브에이전트가 도는 중이면 결과가 빠진 체크포인트가 되고, /clear하면 결과를 받을 세션이 사라진다
                if action != "none" and waiting_on(data.get("background_tasks")) and sess.get("deferred", 0) < MAX_DEFER:
                    sess["deferred"] = sess.get("deferred", 0) + 1
                    action = "none"
                elif action != "none":
                    sess.pop("deferred", None)
                if action != "none":
                    sess["last_ckpt"] = tokens
                    sess["recommended"] = sess.get("recommended") or action == "checkpoint+clear"
                    # decision: block은 transcript에 오류로 남아 모델이 체크포인트에 오류라고 적는다
                    output = {"hookSpecificOutput": {
                        "hookEventName": "Stop",
                        "additionalContext": checkpoint_reason(root, action == "checkpoint+clear", sid, sess.get("home")),
                    }}
    finally:  # 커서를 못 남기면 다음 Stop마다 같은 턴이 다시 쌓이고 같은 오류가 반복된다
        _move_cursor(entries, sess)
        _note_chat(sess)
        saved = save_state(root, {sid: sess})
    if output and saved:  # 요청한 것을 적어 두지 못하면 턴마다 다시 요청하게 된다
        print(json.dumps(output, ensure_ascii=False))


def _record_turns(root, entries, sess, message, now, sid=None):
    turns = _new_turns(entries, sess.get("cursor"))
    if turns and message and message.strip() not in turns[-1]["reply"]:
        turns[-1]["reply"] = (turns[-1]["reply"] + "\n\n" + message.strip()).strip()
    for turn in turns:
        append_log(root, render_turn(turn, now, sid), now)


def _move_cursor(entries, sess):
    if _last_reply(entries):
        sess["replied"] = _last_reply(entries)  # 답 뒤에 다른 줄이 붙은 채 커서가 지나가도 방치 시간을 잰다
    for e in reversed(entries):  # 끝에는 uuid 없는 메타 항목이 올 수 있다
        if e.get("uuid"):
            sess["cursor"], sess["pos"] = e["uuid"], e["_pos"]
            return


@owner_chats_only
def on_session_end(data):
    """Esc로 끊긴 턴은 Stop이 없다. 바로 /clear 하면 여기서만 남길 수 있다."""
    root = find_root(data.get("cwd"))
    if root is None:
        return
    sid = data.get("session_id") or "?"
    if data.get("reason") == "clear":  # 바로 뒤 SessionStart(clear)가 이 세션의 기록을 고르게 한다.
        # 이 훅은 1.5초 뒤 취소되고 플러그인 timeout으로는 못 늘린다 (2026-12-22 실측). 그래서 가장 먼저 쓴다
        (root / DIR / ".cleared").write_text(sid)
    sess = load_state(root).get(sid, {})
    entries, _ = load_new(data.get("transcript_path"), sess)
    try:
        _record_turns(root, entries, sess, None, datetime.now(), sid)
        # 체크포인트를 쓰자마자 끝내면 옮길 Stop이 없다. 다음 세션이 옮기면 주인을 모른다
        consume_pending(root, _tokens(entries, sess), sid, data.get("transcript_path"), datetime.now())
    finally:
        _move_cursor(entries, sess)
        _note_chat(sess)
        save_state(root, {sid: sess})


def _orca_chat():
    """Orca가 띄운 채팅의 id. Orca 안에서 연 터미널도 환경 변수를 물려받을 수 있어 진입점까지 본다."""
    return os.environ.get("ORCA_AGENT_SESSION_ID") if _entrypoint() == "orca" else None


def _note_chat(sess):
    """/clear 뒤에도 같은 채팅을 찾게 한다. Orca 채팅은 Orca id로(이유는 bot_context에), 터미널은 Claude Code의 프로세스 번호로 찾는다."""
    if _orca_chat():
        sess["orca"] = _orca_chat()
    if os.environ.get("CLAUDE_PID"):
        sess["pid"] = os.environ["CLAUDE_PID"]


def _sections(text):
    """로그를 (시각, 종류, 본문)으로 나눈다. 헤더 형식이 아닌 줄은 앞 절에 붙는다."""
    matches = list(HEADER.finditer(text))
    for m, nxt in zip(matches, [*matches[1:], None]):
        end = nxt.start() if nxt else len(text)
        try:
            when = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M")
        except ValueError:  # 손으로 쓴 잘못된 헤더 하나가 복귀 전체를 막으면 안 된다
            continue
        yield when, m.group(2), text[m.start():end].strip()


def _log_files(root):
    return sorted((root / DIR / "logs").glob("*.md"))


def _of_session(body, sessions):
    """같은 폴더를 터미널 여러 개로 쓸 때 다른 터미널의 기록을 거른다. sessions는 이 터미널에서 이어진 세션들이다.
    표시가 없는 예전 기록은 통과시킨다."""
    if not sessions:
        return True
    tag = _tag(body)
    return tag in {s[:8] for s in sessions} if tag else OWN_ONLY not in sessions


def latest_checkpoint(root, session=None):
    for path in reversed(_log_files(root)):
        found = [s for s in _sections(path.read_text(errors="replace"))
                 if s[1] == "checkpoint" and _of_session(s[2], session)]
        if found:
            return found[-1][0], found[-1][2], path
    return None


def latest_handoff(root, sessions=None):
    """수동 인계 문서 중 최신. 시각은 로그 헤더와 비교하도록 분 단위로 맞춘다."""
    ids = {s[:8] for s in sessions or ()}
    files = [p for p in (root / DIR / "handoffs").glob("handoff-*.md")
             if not ids or (HANDOFF_TAG.match(p.name).group(1) in ids if HANDOFF_TAG.match(p.name) else OWN_ONLY not in sessions)]
    if not files:
        return None
    path = max(files, key=lambda p: p.stat().st_mtime)
    return datetime.fromtimestamp(path.stat().st_mtime).replace(second=0, microsecond=0), path


def _latest_source(root, session=None, own_only=False):
    """복귀에 쓸 최신 기록: (시각, 본문, 경로). 같은 분이면 사람이 요청한 handoff가 우선이다.
    세션을 알면 그 세션의 체크포인트를, 없으면 가장 최근 것을 쓴다(own_only면 쓰지 않는다)."""
    checkpoint = latest_checkpoint(root, session)
    if checkpoint is None and session and not own_only:
        checkpoint = latest_checkpoint(root)
    handoff = latest_handoff(root, session)
    if handoff and (not checkpoint or handoff[0] >= checkpoint[0]):
        return handoff[0], handoff[1].read_text(errors="replace"), handoff[1]
    return checkpoint


def turns_after(root, since, session=None):
    """같은 분에 쓰인 턴은 포함한다. 잃는 것보다 한 줄 겹치는 쪽이 낫다."""
    files = _log_files(root)
    if since is None:
        files = files if OWN_ONLY in (session or ()) else files[-2:]  # 체크포인트가 없으면 최근 것만 본다. 자기 것만 고를 때는 오래돼도 자기 것이다
    else:
        files = [p for p in files if p.stem >= f"{since:%Y-%m-%d}"]
    out = []
    for path in files:
        for dt, kind, body in _sections(path.read_text(errors="replace")):
            if kind == "turn" and (since is None or dt >= since) and _of_session(body, session):
                out.append(body)
    return "\n\n".join(out)


def _tag(body):
    """기록의 세션 표시. 주인을 모르는 기록(session=?)은 표시 없음으로 본다. 놓치는 것보다 낫다."""
    m = re.search(r"session=([^\s?]\S*)", body.split("\n", 1)[0])
    return m.group(1) if m else None


def owner_words(root, session, shown, room):
    """이 줄기에서 오너가 한 말을 최근 것부터 room자까지 골라 시간순으로 준다. shown에 이미 있는 말은 뺀다.
    세션 표시가 없는 턴은 모델이 손으로 적은 것일 수 있어 쓰지 않는다."""
    tags, picked = {s[:8] for s in session}, []
    for path in reversed(_log_files(root)):
        for dt, kind, body in reversed(list(_sections(path.read_text(errors="replace")))):
            request = re.search(r"^\*\*요청:\*\* (.*)$", body, re.M)
            if kind != "turn" or _tag(body) not in tags or not request:
                continue
            said = PASTED.sub("", owner_text(request.group(1)) or "").strip()
            if EMPTY_REPLY.fullmatch(re.sub(r"\[Image #\d+\]|^/\S+$|[\W\d_ㄱ-ㅎㅏ-ㅣ]", "", said)) or said in shown:
                continue
            shown += "\n" + said
            line = f"- {dt:%m-%d %H:%M} {mask_secrets(said)}"
            room -= len(line) + 1
            if room < 0:
                return picked[::-1]
            picked.append(line)
    return picked[::-1]


def _gist(body):
    """기록 한 줄 요약. 다음 액션의 첫 줄, 없으면 첫 내용 줄."""
    lines = [l.strip() for l in body.splitlines()[1:] if l.strip() and not l.startswith("**원본")]
    for i, line in enumerate(lines):
        if line.startswith("### 다음 액션") and i + 1 < len(lines):
            return _clip(lines[i + 1], 120)
    return _clip(next((l for l in lines if not l.startswith("#")), ""), 120)


def _chains(root):
    """세션 표시(8자) → 그 터미널 줄기의 첫 세션 표시. 상태에 없는 세션은 혼자 한 줄기다."""
    state = load_state(root)
    full = {k[:8]: k for k in state}

    def chain(tag):
        return (_lineage(root, full.get(tag), state) or [tag])[-1][:8]
    return chain, list(full)


def _record_tag(body, path):
    m = HANDOFF_TAG.match(path.name) if path else None
    return _tag(body) or (m.group(1) if m else None)


def other_work(root, mine, now):
    """새로 시작한 세션은 어느 터미널을 이을지 모른다. 다른 줄기의 최근 24시간 체크포인트를 (시각, 표시, 요약)으로 준다."""
    chain, _ = _chains(root)
    latest = {}
    for path in _log_files(root)[-2:]:
        for dt, kind, body in _sections(path.read_text(errors="replace")):
            tag = _tag(body)
            if kind == "checkpoint" and tag and (now - dt).total_seconds() <= 24 * 3600:
                latest[chain(tag)] = (dt, tag, _gist(body))
    own = chain(mine) if mine else None
    return sorted(v for k, v in latest.items() if k != own)


def _has_record(root, session):
    return bool(latest_checkpoint(root, session) or latest_handoff(root, session))


def _took(root, session):
    """이 줄기가 처음에 이어받은 다른 대화의 기록 [파일, 제목]. 파일이 지워졌으면 없다."""
    state = load_state(root)
    took = next((state[s]["took"] for s in session if state.get(s, {}).get("took")), None)
    return took if took and Path(took[0]).exists() else None


def _fork_origin(path):
    """(복제된 대화인가, 원래 세션 id). Claude Code는 복사한 항목에 forkedFrom을 남긴다. Orca가 복제한 대화에는
    없을 때도 있어 "(fork)" 이름으로도 안다 (2026-12-22 실제 기록: 복제 8개 중 2개가 forkedFrom 없음)."""
    forked = False
    try:
        with open(path or "", "rb") as f:
            for line in f:
                if b'"forkedFrom"' not in line and b"(fork)" not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                origin = e.get("forkedFrom")
                if isinstance(origin, dict) and isinstance(origin.get("sessionId"), str):
                    return True, origin["sessionId"]
                forked = forked or e.get("type") == "custom-title" and str(e.get("customTitle")).endswith("(fork)")
    except OSError:
        pass
    return forked, None


def compact_context(root, data, now):
    """압축된 대화에는 자기 줄기의 기록만 되살린다. 남의 기록을 '압축 전 기록'이라고 넣으면 남의 일을 이어서 한다.
    복제된 대화만 원래 대화의 기록을, 원래 대화를 모르면 최신 기록을 쓰되 그렇다고 밝힌다."""
    state = load_state(root)
    session, unsure = _lineage(root, data.get("session_id"), state), False
    if session and is_orca_bot(root):
        session.append(OWN_ONLY)
    if session and not _has_record(root, session):
        unsure, origin = _fork_origin(data.get("transcript_path"))
        if not unsure or OWN_ONLY in session and not origin:
            return None
        session = session + _lineage(root, origin, state) if origin else None
    return build_context(root, "compact", now, session, unsure)


# 로그 폴더는 .gitignore로 제외돼 Grep 도구가 빈손으로 돌아온다 (2026-12-22 시험: 17번 중 13번)
SEARCH_FIRST = ("예전 명령·값·결정은 기억으로 답하지 말고 .leneu-session/logs/와 체크포인트의 '원본' 대화를 먼저 "
                "Bash의 grep으로 검색하세요(git에서 제외된 폴더라 Grep 도구에는 안 나옵니다). 찾아보기 전에는 \"없다\"고 하지 마세요.")
OWNER_HEAD = "오너가 최근에 한 말(원문, 시간순). 금지·정정은 계속 지키고, 이미 끝난 요청은 다시 하지 마세요:"


def build_context(root, source, now, session=None, unsure=False, sid=None):
    """sid: 이 글을 받는 세션. 다른 대화의 기록을 받으면 그 위치를 상태에 남긴다."""
    if source not in ("clear", "startup", "compact", "new-chat"):
        return None
    known, borrowed, took = bool(session), False, None
    if source != "compact" and session and not _has_record(root, session):
        took = _took(root, session)
        if OWN_ONLY not in session:
            own = [*session, OWN_ONLY]  # 체크포인트를 남긴 적 없는 세션이면 자기 턴만 쓴다
            session = own if turns_after(root, None, own) else None  # 자기 것이 전혀 없을 때만 가장 최근 기록과 그 뒤의 턴을 쓴다
            borrowed = session is None
    latest = _latest_source(root, session, own_only=source == "compact" or OWN_ONLY in (session or ()))
    if source == "compact" and not latest:
        return None  # 턴 기록은 압축 요약이 이미 담고 있다
    since, body, path = latest or (None, "", None)
    mine = _record_tag(body, path)
    here = [str(path), _clip(mask_secrets(body.split("\n", 1)[0]), 200)] if body else None
    if sid and here and not session:
        save_state(root, {sid: {**load_state(root).get(sid, {}), "took": here}})
    if not session and mine:  # 이 터미널을 모를 때도 고른 기록과 같은 줄기의 턴만 붙인다
        chain, tags = _chains(root)
        session = {t for t in tags if chain(t) == chain(mine)} | {mine}
    turns = turns_after(root, since, session)
    if not body and not turns:
        return None
    path = path or _log_files(root)[-1]
    written = since or datetime.fromtimestamp(path.stat().st_mtime)

    if source == "compact":
        guidance = (
            "leneu-session: 컨텍스트 압축 직후입니다. 아래는 압축 전 마지막 기록과 그 뒤의 턴으로, "
            "압축 요약에서 빠진 결정과 실패한 시도를 보완합니다. 브리핑하거나 다시 묻지 말고 하던 작업을 계속하세요. "
            + ("이 대화는 복제된 것이라 다른 채팅 기록일 수 있습니다. 압축 요약과 다르면 요약을 따르세요. " if unsure else "") +
            f"전체 기록: {path}"
        )
    elif source == "new-chat":
        guidance = (
            "leneu-session: 오너의 요청으로 이 채팅을 새로 시작했습니다. 아래는 직전 대화의 마지막 기록과 그 뒤의 턴입니다. "
            "확인 질문이나 브리핑 없이 다음 액션부터 바로 이어서 진행하세요. 오너가 다른 일을 새로 요청하면 그것을 따르세요. "
            f"전체 기록: {path}"
        )
    else:
        guidance = (
            "leneu-session: 이전 작업 기록입니다. 사용자가 '.'처럼 짧게만 입력하면 이어가라는 뜻입니다. "
            "저장소 상태로 다음 액션이 아직 유효한지 확인한 뒤 이어가세요. 사용자의 요청이 이 작업과 무관하면 이 기록은 무시하세요. "
            f"전체 기록: {path}"
        )
    if source == "clear" and not known:
        guidance += "\n방금 지운 대화를 찾지 못해 이 폴더의 최신 기록을 넣었습니다. 다른 터미널의 기록일 수 있으니, 이 작업을 이을지 먼저 사용자에게 물어보세요."
    if borrowed:
        guidance += "\n방금 지운 대화가 남긴 기록이 없어, 같은 폴더의 다른 터미널 기록을 대신 넣었습니다. 이 작업을 이을지 먼저 사용자에게 물어보세요."
    if took and took != here:
        guidance += (f"\n이 작업은 처음에 다른 대화의 기록을 이어받아 시작했습니다: {took[0]} 의 \"{took[1]}\". "
                     "그 일을 이어 온 것이면 이 기록부터 읽으세요.")
    guidance += "\n" + SEARCH_FIRST
    if "[내 제안]" in body:
        guidance += " [내 제안]은 승인된 일이 아니니 오너가 승인하기 전에는 실행하지 마세요."
    if source == "startup":
        guidance += f"\n작성 시각: {written:%Y-%m-%d %H:%M}."
        if (now - written).total_seconds() > 24 * 3600:
            guidance += " 하루 이상 지난 기록이니 이어갈지 먼저 사용자에게 물어보세요."
        others = other_work(root, mine, now)[-MAX_OTHERS:]
        if others:
            guidance += "\n같은 폴더의 다른 터미널에서 하던 작업도 있습니다(최근 24시간):\n" + "".join(
                f"- {dt:%m-%d %H:%M} session={tag}: {gist}\n" for dt, tag, gist in others
            ) + ("사용자가 '.'처럼 짧게만 입력했다면 아래 기록과 위 작업 중 어느 작업을 이을지 먼저 물어보세요. "
                 "다른 작업의 기록은 로그에서 session=표시로 찾습니다.")

    # 다음 액션은 체크포인트 끝에 있어 앞뒤를 모두 남기고, 이후 턴 자리도 남긴다
    budget = min(MAX_INJECT, CONTEXT_CAP - len(guidance) - 100)  # 100: 이음새와 "그 이후의 턴 기록" 머리
    limit = budget - min(len(turns), TURNS_ROOM)
    if len(body) > limit:
        keep = (limit - 100) // 2
        body = f"{body[:keep]}\n\n[중략 {len(body) - 2 * keep}자. 전체: {path}]\n\n{body[-keep:]}"
    room = max(0, budget - len(body))
    if len(turns) > room:
        turns = turns[-room:] if room else ""
    if turns:
        turns = "그 이후의 턴 기록:\n" + turns
    # 체크포인트와 턴이 먼저다. 줄기를 모르거나 남의 기록일 수 있으면 오너의 말은 넣지 않는다
    room = min(OWNER_ROOM, CONTEXT_CAP - len(guidance) - len(body) - len(turns) - 6) - len(OWNER_HEAD) - 1
    said = owner_words(root, session, body + turns, room) if session and not unsure else []
    said = "\n".join([OWNER_HEAD, *said]) if said else ""
    return "\n\n".join(p for p in (guidance, said, body, turns) if p)


def is_allowed_write(root, file_path):
    """자동 승인은 이 경로들뿐이다. 심볼릭 링크로 밖을 가리키면 허용하지 않는다."""
    if not file_path:
        return False
    path = Path(file_path).resolve()
    if path == root / DIR / PENDING or (path.parent == root / DIR and PENDING_OF.match(path.name)):
        return True
    return path.parent == root / DIR / "handoffs" and fnmatch(path.name, "handoff-*.md")


def is_noninteractive(entrypoint):
    """claude -p 는 sdk-cli, 대화형은 cli (2026-11-09 실측, 공식 문서에는 없음). 모르면 대화형으로 본다."""
    return bool(entrypoint) and entrypoint.startswith("sdk")


def _entrypoint():
    return os.environ.get("CLAUDE_CODE_ENTRYPOINT")


def in_bot_folder(path):
    return Path.home().resolve() / ".orca" / "bots" in Path(path).resolve().parents


def is_orca_bot(root):
    """Orca가 봇 폴더(~/.orca/bots/<id>)에서 띄운 대화. Orca 워커·일반 터미널은 해당하지 않는다."""
    return _entrypoint() == "orca" and in_bot_folder(root)


def note_new_chat(root, data):
    """홈 채팅이 new-chat을 실행하기 직전에 표식을 남긴다. 실행되면 이 대화는 끝나 Stop이 오지 않는다.
    hooks.json의 if 조건으로 이 명령일 때만 호출된다."""
    sid = data.get("session_id")
    command = (data.get("tool_input") or {}).get("command")
    if not (sid and isinstance(command, str) and NEW_CHAT_CMD.search(command) and is_orca_bot(root)):
        return
    if "--help" in command or "--bot" in command:  # 도움말, 다른 봇의 채팅
        return
    if load_state(root).get(sid, {}).get("home"):  # 사이드 채팅의 기록이 새 홈 채팅으로 가면 안 된다
        (root / DIR / NEW_CHAT).write_text(sid)


def bot_context(root, data, now):
    """Orca 봇은 홈 채팅과 오너가 연 사이드 채팅이 /clear(홈은 new-chat도)로 새로 시작했을 때와 압축됐을 때만, 그 채팅의 기록만 넣는다.
    그 밖의 시작(스레드, 자동화, 다른 새 채팅)에는 아무것도 넣지 않는다.
    Orca의 /clear는 Claude Code에 오지 않는다. Orca가 프로세스를 끝내고(SessionEnd reason=other) 다음 메시지에서
    같은 Orca id, 새 session_id로 다시 띄워 source가 startup이다 (2026-12-22, Orca 1.4.316 확인). 그래서 .cleared 대신 Orca id로 잇는다."""
    source, sid = data.get("source"), data.get("session_id")
    state = load_state(root)
    if source == "compact":
        return compact_context(root, data, now) if {"home", "side"} & set(state.get(sid, {})) else None
    if source != "startup":
        return None
    marker = root / DIR / NEW_CHAT
    if marker.exists() and time.time() - marker.stat().st_mtime > NEW_CHAT_WINDOW:  # 하루 넘게 안 열렸으면 new-chat이 실패한 것이다
        marker.unlink()
    chat = os.environ.get("ORCA_AGENT_SESSION_ID")
    title = data.get("session_title")  # Orca가 붙인 이름. 없을 때만 Orca에 묻는다
    cleared = _cleared_chat(state, sid, chat)
    if cleared and state[cleared].get("side"):
        if title == ORCA_HOME or _went_outside(state, chat):
            return None
        return build_context(root, "new-chat", now, _link(root, sid, cleared, side=True, orca=chat))
    if cleared and not state[cleared].get("home"):
        cleared = None
    if not cleared and not marker.exists():
        return None
    # 홈 채팅인지 확인하지 못하면 넣지 않는다. 스레드가 홈의 작업을 이어받아 Slack에 올리는 것보다 이어받지 못하는 쪽이 낫다.
    # 표식은 남겨 뒤이어 열리는 진짜 홈 채팅이 가져가게 한다
    if not (title == ORCA_HOME if title else _orca_home_now(root)):
        return None
    try:
        closed = marker.read_text().strip()
        marker.unlink()
    except FileNotFoundError:  # 표식 없이 /clear했거나, 같은 순간 시작한 다른 대화가 먼저 가져갔다
        closed = None
    closed = cleared or closed
    if not closed:
        return None
    return build_context(root, "new-chat", now, _link(root, sid, closed, home=True, **({"orca": chat} if chat else {})))


def _cleared_chat(state, sid, chat):
    """같은 Orca 채팅에서 가장 최근에 쓴 다른 세션. Orca에서 /clear 하면 이 세션이 방금 닫힌 대화다."""
    return next((s for s, sess in reversed(list(state.items())) if chat and s != sid and sess.get("orca") == chat), None)


def _link(root, sid, closed, **more):
    """sid가 closed를 잇는다고 적고, 그 줄기의 기록만 쓰게 하는 세션 목록을 준다."""
    if sid:
        save_state(root, {sid: {**load_state(root).get(sid, {}), "from": closed, **more}})
    return _lineage(root, closed) + [OWN_ONLY]



def _create_folder(target):
    folder = target / DIR
    (folder / "logs").mkdir(parents=True, exist_ok=True)
    if not (folder / ".gitignore").exists():
        (folder / ".gitignore").write_text("*\n")


def ensure_worktree(cwd):
    """로그 폴더는 git에서 제외되어 새 worktree에 없다. 메인이 켜져 있으면 여기도 켠다."""
    start = Path(cwd or os.getcwd()).resolve()
    target = next((d for d in (start, *start.parents) if (d / ".git").exists()), None)
    if target is None or not (target / ".git").is_file() or (target / DIR).exists():
        return None
    try:
        line = (target / ".git").read_text().strip()
        if not line.startswith("gitdir:"):
            return None
        gitdir = (target / line[len("gitdir:"):].strip()).resolve()
        main = (gitdir / (gitdir / "commondir").read_text().strip()).resolve().parent
    except OSError:  # 서브모듈에는 commondir이 없다
        return None
    if not (main / DIR).is_dir() or (main / DIR / "disabled").exists():
        return None
    _create_folder(target)
    if (main / DIR / "config.json").exists():
        shutil.copy(main / DIR / "config.json", target / DIR / "config.json")
    return target


def new_errors(root):
    """새 오류를 한 번만 알리고 지난 기록으로 옮긴다."""
    log = root / DIR / "hook-errors.log"
    if not log.exists():
        return None
    lines = log.read_text(errors="replace").splitlines()
    try:
        with (root / DIR / "hook-errors.old.log").open("a") as f:
            f.write("".join(l + "\n" for l in lines))
        log.unlink()
    except OSError:  # 옮기지 못하면 다음에 또 알린다
        pass
    if not lines:
        return None
    return f"leneu-session 훅 오류 {len(lines)}건 (hook-errors.old.log). 마지막: {lines[-1][:200]}"


def prune_logs(root, cfg, now):
    """keep_log_days가 0이면(기본) 지우지 않는다."""
    days = cfg["keep_log_days"]
    if not days:
        return
    cutoff = f"{now - timedelta(days=days):%Y-%m-%d}"
    for path in _log_files(root):
        if path.stem < cutoff:
            path.unlink()


def _recover_pending(root):
    """비정상 종료로 남은 체크포인트. 쓰인 시각으로 넣고, 주인은 파일 이름에서 찾는다(모르면 ?)."""
    for pending in (root / DIR).glob(".pending-checkpoint*.md"):
        owner = PENDING_OF.match(pending.name)
        consume_pending(root, None, owner.group(1) if owner else "?", None,
                        datetime.fromtimestamp(pending.stat().st_mtime), pending)


def _lineage(root, sid, state=None, limit=10):
    """이 세션과, /clear로 거슬러 올라가는 이전 세션들. 짧게 쓰고 지운 세션도 앞 세션의 기록을 잇게 한다."""
    state, out = load_state(root) if state is None else state, []
    while sid and sid not in out and len(out) < limit:
        out.append(sid)
        sid = (state.get(sid) or {}).get("from")
    return out or None


def _closing_session(root, data):
    """이 터미널의 세션들. /clear면 방금 닫힌 세션부터. 새로 시작하면 모른다.
    /clear는 같은 프로세스에서 새 세션을 열므로 같은 번호의 가장 최근 세션이 방금 닫힌 대화다. 폴더에 하나뿐인 .cleared는 다른 터미널이
    덮어쓰거나 SessionEnd가 잘리면 틀리므로(2026-12-22 재현) 번호로 못 찾을 때만 쓴다."""
    cleared = root / DIR / ".cleared"
    closed = cleared.read_text().strip() if cleared.exists() else None
    try:
        cleared.unlink()
    except OSError:  # 없거나 지울 수 없다
        pass
    sid, pid, state = data.get("session_id"), os.environ.get("CLAUDE_PID"), load_state(root)
    if data.get("source") != "clear":
        closed = None
    elif pid:
        closed = next((s for s, sess in reversed(list(state.items())) if s != sid and sess.get("pid") == pid), closed)
    if sid and (pid or closed):  # 시작할 때마다 번호를 적어야 예전에 같은 번호를 쓴 세션과 헷갈리지 않는다
        more = {**({"pid": pid} if pid else {}), **({"from": closed} if closed else {})}
        save_state(root, {sid: {**state.get(sid, {}), **more}})
    return _lineage(root, closed)


def on_session_start(data):
    if is_noninteractive(_entrypoint()) or data.get("agent_id"):  # 서브에이전트가 압축돼도 온다. 본 대화의 일을 넘기지 않는다
        return
    ensure_worktree(data.get("cwd"))
    root = find_root(data.get("cwd"))
    if root is None:
        return
    output = {}
    bot = is_orca_bot(root)
    context = None
    for tidy in (lambda: _recover_pending(root), lambda: prune_logs(root, load_config(root), datetime.now())):
        try:
            tidy()
        except Exception as e:  # 정리하지 못해도 기록은 넣는다
            log_error(root, e)
    try:
        if bot:
            context = bot_context(root, data, datetime.now())
        elif data.get("source") == "compact":
            context = compact_context(root, data, datetime.now())
        else:
            source, session = data.get("source"), _closing_session(root, data)
            chat = _orca_chat() if source == "startup" else None
            cleared = _cleared_chat(load_state(root), data.get("session_id"), chat)
            if cleared:  # Orca 채팅의 /clear. startup으로 오지만 자기 기록을 이어야 한다
                source, session = "clear", _link(root, data.get("session_id"), cleared, orca=chat)
            context = build_context(root, source, datetime.now(), session, sid=data.get("session_id"))
        if context:
            output["hookSpecificOutput"] = {"hookEventName": "SessionStart", "additionalContext": context}
    except Exception as e:  # /clear에서 기록을 못 넣었다면 지금 알려야 한다
        log_error(root, e)
    if bot and not context:  # 홈 채팅인지 모르는 대화에는 알림도 띄우지 않는다
        return
    errors = new_errors(root)
    if errors:
        output["systemMessage"] = errors
    if output:
        print(json.dumps(output, ensure_ascii=False))


@owner_chats_only
def on_precompact(data):
    """압축 직전의 크기와 방치 시간을 재 둔다. 압축은 실패하거나 취소되기도 해서 (2026-12-22 실제 기록: 21건 중 5건)
    로그에는 끝난 뒤 on_postcompact가 적는다. stdout은 압축 요약의 지시문이 되므로 아무것도 출력하지 않는다."""
    root = find_root(data.get("cwd"))
    if root is None or data.get("agent_id"):  # 서브에이전트의 압축은 이 대화의 압축이 아니다
        return
    sid = data.get("session_id") or "?"
    sess = load_state(root).get(sid, {})
    try:
        entries, _ = load_new(data.get("transcript_path"), sess)
        measured = {"tokens": _tokens(entries, sess), "idle": _idle_minutes(_last_reply(entries) or sess.get("replied"), datetime.now(timezone.utc))}
    except Exception:  # 계측이 실패해도 압축 기록은 남긴다
        measured = {}
    sess["compacting"] = measured
    save_state(root, {sid: sess})


@owner_chats_only
def on_postcompact(data):
    """끝난 압축을 적는다. 압축은 컨텍스트만 지우고 transcript는 남으므로 원본 위치와 압축 직전의 크기·방치 시간을 남긴다.
    5%/30% 기본값을 자료로 다시 정하기 위해서다."""
    root = find_root(data.get("cwd"))
    if root is None or data.get("agent_id"):
        return
    sid = data.get("session_id") or "?"
    sess = load_state(root).get(sid, {})
    measured = sess.pop("compacting", None)
    if not isinstance(measured, dict):  # 이미 적은 압축이다
        return
    save_state(root, {sid: sess})
    now, trigger = datetime.now(), data.get("trigger", "?")
    metrics = "".join(f" {k}={v}" for k, v in {"trigger": trigger, **measured}.items() if v is not None)
    append_log(root, (
        f"\n## {now:%Y-%m-%d %H:%M} compact{metrics}\n"
        f"**메모:** 컨텍스트 압축({trigger}). 압축 전 원본: {data.get('transcript_path', '?')}\n"
    ), now)


def _last_reply(entries):
    """마지막 답의 시각. 압축 직전에 붙는 다른 줄(Orca의 queue-operation 등)은 답이 아니다 (2026-12-22 실제 기록: 압축 69건 중 22건이
    답한 지 54분이 넘었는데 마지막 줄은 1분 전이었다)."""
    return next((e["timestamp"] for e in reversed(entries)
                 if e.get("type") == "assistant" and not e.get("isSidechain") and isinstance(e.get("timestamp"), str)), None)


def _idle_minutes(stamp, now_utc):
    """마지막 답 이후 흐른 분. 압축이 자리를 비운 사이에 일어났는지 가린다."""
    try:
        then = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return int((now_utc - then).total_seconds() // 60) if then.tzinfo else None


@owner_chats_only
def on_pre_tool_use(data):
    root = find_root(data.get("cwd"))
    if root is not None and data.get("tool_name") == "Bash":
        note_new_chat(root, data)
    if root is None or data.get("tool_name") != "Write":
        return
    tool_input = data.get("tool_input") or {}
    if not is_allowed_write(root, tool_input.get("file_path")):
        return
    out = {"hookEventName": "PreToolUse", "permissionDecision": "allow", "permissionDecisionReason": "leneu-session 기록"}
    content = tool_input.get("content")
    if isinstance(content, str) and mask_secrets(content) != content:
        out["updatedInput"] = {**tool_input, "content": mask_secrets(content)}
    print(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))


def _project_dir(cwd):
    """켜고 끌 위치: 이미 있는 폴더, 없으면 가장 가까운 .git, 없으면 cwd."""
    start = Path(cwd or os.getcwd()).resolve()
    home = Path.home().resolve()
    for d in (start, *start.parents):
        if d == home:  # 홈의 폴더를 집어 들면 하위 전체가 켜진다
            break
        if (d / DIR).is_dir() or (d / ".git").exists():
            return d
    return start


HOME_REFUSAL = "홈 폴더에서는 쓰지 않습니다. 하위의 모든 폴더에 적용되기 때문입니다. 프로젝트 폴더에서 실행하세요."


def _manual_folder(cwd):
    """수동 명령(handoff, brief)용 폴더. 없으면 만들되 자동 기록은 켜지 않는다. 홈이면 None."""
    target = _project_dir(cwd)
    if target == Path.home().resolve():
        return None
    folder = target / DIR
    if not folder.is_dir():
        _create_folder(target)
        (folder / "disabled").touch()  # 인계만 요청한 것이다. 자동 기록은 /leneu-session:leneu-init으로 켠다
    return folder


def cli_dir(init=False):
    """슬래시 명령이 쓸 폴더. 훅과 같은 곳을 가리켜야 한다. 시작 폴더는 명령 문서가 --project로 넘겨준다."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    projects = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    found = sorted(projects.glob(f"*/{sid}.jsonl"), key=lambda p: p.stat().st_mtime) if sid else []
    return work_dir(os.getcwd(), found[-1] if found else None, init)


def cli_brief_path(cwd):
    folder = _manual_folder(cwd)
    return str(folder / "project-brief.md") if folder else HOME_REFUSAL


BOT_INIT_NOTE = ("Orca 봇 폴더라 봇 모드로 동작합니다. 홈 채팅과 오너가 직접 연 채팅만 기록하고, 스레드·자동화 대화는 건드리지 않습니다. "
                 "컨텍스트가 커지면 봇이 안내하니, 그 채팅에서 /clear를 친 뒤 '.'만 보내면 이어집니다. 홈 채팅에서는 '새로 시작해줘'라고 말해도 됩니다.")


def cli_init(cwd):
    message = _init(cwd)
    if message != HOME_REFUSAL and in_bot_folder(_project_dir(cwd)):
        message += "\n" + BOT_INIT_NOTE
    return message


def _init(cwd):
    target = _project_dir(cwd)
    folder = target / DIR
    if target == Path.home().resolve():
        return HOME_REFUSAL
    existed = folder.is_dir()
    disabled = (folder / "disabled").exists()
    _create_folder(target)
    if disabled:
        (folder / "disabled").unlink()
        (folder / ".state.json").unlink(missing_ok=True)  # 꺼져 있던 동안의 턴을 기록하지 않는다
        return f"leneu-session을 다시 켰습니다: {folder}\n기존 기록은 그대로이며 다음 턴부터 다시 기록합니다."
    if existed:
        return f"이미 켜져 있습니다: {folder}\n로그 파일 {len(_log_files(target))}개."
    return f"leneu-session을 켰습니다: {folder}\n훅은 다음 턴부터 기록합니다."


HANDOFF_TAG = re.compile(r"^handoff-\d{8}-\d{4}-(\w{8})\.md$")


def cli_handoff_path(cwd, now, session=None):
    """새 handoff 경로를 정해 준다. 시각을 모델이 짐작하지 않게 하고, 새 문서 자리를 비운다."""
    folder = _manual_folder(cwd)
    if folder is None:
        return HOME_REFUSAL
    handoffs = folder / "handoffs"
    handoffs.mkdir(exist_ok=True)
    keep = int(load_config(folder.parent)["keep_handoffs"])  # 0(기본)이면 지우지 않는다
    old = sorted(handoffs.glob("handoff-*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[keep - 1:] if keep else []
    for p in old:
        p.unlink()
    tag = f"-{session[:8]}" if session else ""  # 같은 폴더의 다른 터미널 것과 구분한다
    lines = [str(handoffs / f"handoff-{now:%Y%m%d-%H%M}{tag}.md")]
    if old:
        lines.append(f"오래된 handoff {len(old)}개를 지웠습니다.")
    return "\n".join(lines)


def cli_stop(cwd):
    folder = _project_dir(cwd) / DIR
    if not folder.is_dir():
        return "이 프로젝트에서는 켜져 있지 않습니다. 할 일이 없습니다."
    (folder / "disabled").touch()
    return (
        f"leneu-session을 껐습니다: {folder}\n기록은 그대로 남아 있습니다. "
        "다시 켜려면 /leneu-session:leneu-init, 완전히 지우려면 폴더를 직접 삭제하세요."
    )


HANDLERS = {
    "Stop": on_stop,
    "SessionStart": on_session_start,
    "PreToolUse": on_pre_tool_use,
    "PreCompact": on_precompact,
    "PostCompact": on_postcompact,
    "SessionEnd": on_session_end,
}


def main():
    """훅은 어떤 경우에도 작업을 막지 않는다. 오류는 기록만 하고 exit 0."""
    root = None
    try:
        data = json.load(sys.stdin)
        data["cwd"] = work_dir(data.get("cwd"), data.get("transcript_path"))
        root = find_root(data["cwd"])
        handler = HANDLERS.get(data.get("hook_event_name"))
        if handler:
            handler(data)
    except Exception as e:
        log_error(root, e)


# ---------------------------------------------------------------- selftest


def _project():
    d = Path(tempfile.mkdtemp()).resolve()
    (d / ".leneu-session" / "logs").mkdir(parents=True)
    return d


def test_find_root_climbs_from_subfolder():
    root = _project()
    sub = root / "a" / "b"
    sub.mkdir(parents=True)
    assert find_root(str(sub)) == root


def test_find_root_stops_at_nearest_git():
    root = _project()
    inner = root / "nested"
    (inner / ".git").mkdir(parents=True)
    assert find_root(str(inner)) is None


def test_find_root_treats_git_file_as_boundary():
    root = _project()
    inner = root / "wt"
    inner.mkdir()
    (inner / ".git").write_text("gitdir: /x\n")
    assert find_root(str(inner)) is None


def test_find_root_stops_at_home():
    root = _project()
    home = root / "home"
    home.mkdir()
    old = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        assert find_root(str(home)) is None
    finally:
        os.environ["HOME"] = old


def test_find_root_none_when_disabled():
    root = _project()
    (root / ".leneu-session" / "disabled").touch()
    assert find_root(str(root)) is None


def test_load_config_defaults():
    cfg = load_config(_project())
    assert cfg == {"context_window": 1000000, "clear_recommend_pct": 30, "checkpoint_every_pct": 5, "keep_log_days": 0, "keep_handoffs": 0}


def test_load_config_override_keeps_other_defaults():
    root = _project()
    (root / ".leneu-session" / "config.json").write_text('{"context_window": 200000}')
    cfg = load_config(root)
    assert cfg["context_window"] == 200000 and cfg["clear_recommend_pct"] == 30


def test_load_config_broken_uses_defaults():
    root = _project()
    (root / ".leneu-session" / "config.json").write_text("{broken")
    assert load_config(root)["clear_recommend_pct"] == 30
    (root / ".leneu-session" / "config.json").write_text('{"context_window": "many"}')
    assert load_config(root)["context_window"] == 1000000
    (root / ".leneu-session" / "config.json").write_text("[1]")
    assert load_config(root)["context_window"] == 1000000


def test_state_roundtrip_leaves_no_temp_files():
    root = _project()
    save_state(root, {"s": {"last_ckpt": 5}})
    assert load_state(root)["s"]["last_ckpt"] == 5
    names = {p.name for p in (root / ".leneu-session").iterdir()}
    assert names == {"logs", ".state.json"}, names


def test_state_broken_returns_empty():
    root = _project()
    (root / ".leneu-session" / ".state.json").write_text("{broken")
    assert load_state(root) == {}
    (root / ".leneu-session" / ".state.json").write_text("[]")
    assert load_state(root) == {}


def test_state_keeps_every_session():
    """오래 쉰 세션도 돌아오면 이어서 기록해야 한다. 세션 하나가 약 200바이트라 지우지 않는다."""
    root = _project()
    for i in range(30):
        save_state(root, {f"s{i}": {"seen": i}})
    assert len(load_state(root)) == 30


def test_log_error_writes_to_file():
    root = _project()
    log_error(root, ValueError("boom"))
    assert "boom" in (root / ".leneu-session" / "hook-errors.log").read_text()
    log_error(None, ValueError("no root"))  # 루트를 모르면 조용히 넘어간다


USAGE = {"input_tokens": 4, "cache_creation_input_tokens": 761, "cache_read_input_tokens": 78235, "output_tokens": 999}


def _user(text, **kw):
    return {"type": "user", "uuid": text[:8], "message": {"content": text}, **kw}


def _assistant(text="", tools=(), usage=None, **kw):
    content = [{"type": "tool_use", "name": n, "input": i} for n, i in tools]
    if text:
        content.append({"type": "text", "text": text})
    msg = {"content": content}
    if usage:
        msg["usage"] = usage
    return {"type": "assistant", "uuid": "a" + text[:7], "message": msg, **kw}


def test_context_tokens_excludes_output():
    assert context_tokens([_assistant("x", usage=USAGE)]) == 79000


def test_context_tokens_uses_last_main_entry():
    side = dict(USAGE, input_tokens=1000000)
    entries = [_assistant("a", usage=USAGE), _assistant("b", usage=side, isSidechain=True)]
    assert context_tokens(entries) == 79000


def test_context_tokens_none_without_usage():
    assert context_tokens([_assistant("x")]) is None
    zero = {"input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    assert context_tokens([_assistant("x", usage=zero)]) is None
    assert context_tokens([_assistant("x", usage={"input_tokens": "?"})]) is None


def test_parse_turns_records_every_turn():
    turns = parse_turns([
        _user("첫 요청"), _assistant("첫 답"),
        _user("둘째 요청"),
        _assistant("둘째 답", tools=[("Edit", {"file_path": "a.py"}), ("Bash", {"command": "ls"})]),
    ])
    assert [t["prompt"] for t in turns] == ["첫 요청", "둘째 요청"]
    assert turns[0]["reply"] == "첫 답" and turns[1]["files"] == ["a.py"]
    assert turns[1]["tools"] == ["Edit", "Bash"]


def test_parse_turns_records_delegations():
    turns = parse_turns([_user("조사해줘"), _assistant("맡김", tools=[
        ("Agent", {"description": "논문 조사", "subagent_type": "general-purpose", "model": "fable", "prompt": "긴 지시"}),
        ("Task", {"description": "훅 확인", "effort": "high"}), ("Agent", "깨진 입력")])])
    assert turns[0]["agents"] == ["general-purpose(fable) 논문 조사", "general-purpose(high) 훅 확인"]
    out = render_turn(turns[0], datetime(2026, 12, 2, 15, 0))
    assert "**위임:** general-purpose(fable) 논문 조사 · general-purpose(high) 훅 확인" in out and "긴 지시" not in out
    assert "**위임:**" not in render_turn({**turns[0], "agents": []}, datetime(2026, 12, 2, 15, 0))


def test_parse_turns_records_model_and_effort():
    a = _assistant("첫 답", effort="medium")
    a["message"]["model"] = "claude-opus-5-5"
    b = _assistant("둘째 답", effort="high")
    b["message"]["model"] = "claude-fable-5-2"
    err = _assistant("오류")
    err["message"]["model"] = "<synthetic>"
    turns = parse_turns([_user("하나"), a, _user("둘"), b, err, _user("셋"), _assistant("모름")])
    assert [t.get("model") for t in turns] == ["opus-5-5/medium", "fable-5-2/high", None]
    out = render_turn(turns[1], datetime(2026, 12, 2, 15, 0), session="6f74a221-x")
    assert out.lstrip().startswith("## 2026-12-02 15:00 turn session=6f74a221 model=fable-5-2/high\n"), out
    assert _tag(out.lstrip()) == "6f74a221" and HEADER.search(out)


def test_parse_turns_ignores_system_entries():
    tool_result = {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}}
    assert parse_turns([_user("<task-notification>끝남</task-notification>"), _assistant("답")]) == []
    assert parse_turns([tool_result]) == []
    assert parse_turns([_user("<system-reminder>잡음</system-reminder>")]) == []
    assert parse_turns([_user("스킬 본문", isMeta=True)]) == []
    assert parse_turns([_user("압축 요약", isCompactSummary=True)]) == []


def test_parse_turns_skips_sidechain_and_strips_tags():
    turns = parse_turns([
        _user("<system-reminder>잡음</system-reminder>진짜 요청"),
        _assistant("메인"),
        _assistant("서브", isSidechain=True),
        _user("서브 요청", isSidechain=True),
    ])
    assert len(turns) == 1 and turns[0]["prompt"] == "진짜 요청" and turns[0]["reply"] == "메인"


def test_mask_secrets():
    for secret in ["sk-ant-abc123def456ghi", "ghp_abcdefghijklmnop1234", "github_pat_abc123def456",
                   "AKIAIOSFODNN7EXAMPLE", "Bearer abcdef123456789", "xoxb-1234567890-abc"]:
        out = mask_secrets(f"키는 {secret} 입니다")
        assert secret not in out and "키는" in out and "입니다" in out, out
    assert mask_secrets("일반 문장 task-sk 와 skill") == "일반 문장 task-sk 와 skill"


def _fake_keys():
    """모두 가짜다. 저장소 검사에 걸리지 않게 접두어를 떼어 적는다."""
    a = "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5bC7d"
    pem = "-----BEGIN {0}-----\n{1}\n{1}\nAb1=\n-----END {0}-----"
    return ["sk-" + "ant-api03-" + a, "AS" + "IA" + "ABCDEFGH12345678", "AI" + "za" + a[:35], "gl" + "pat-" + a[:20], "np" + "m_" + a[:36],
            "xa" + "pp-1-A0-" + a[:24], "ey" + "JhbGciOiJ9.ey" + "JzdWIiOiJ9." + a, "Bea" + "rer " + a, "sk" + "_live_" + a[:24], "rk" + "_live_" + a[:24],
            *("gh" + c + "_" + a[:36] for c in "pousr"), *("xo" + "x" + c + "-" + a for c in "abeoprs"),
            *(pem.format(kind + "PRIVATE " + "KEY", a) for kind in ("", "RSA ", "OPENSSH ", "ENCRYPTED "))]


def test_mask_secrets_hides_only_the_key():
    for key in _fake_keys():
        for front, back in (("키는 ", " 입니다"), ("키는", "를 써"), ("token=", "\n다음 줄"), ('{"k": "', '"}')):
            assert mask_secrets(front + key + back) == front + "[비밀값 가림]" + back, (front, key, mask_secrets(front + key + back))
    head = "-----BEGIN PRIVATE " + "KEY-----"
    for text in ("Bearer authentication is required", "Bearer Authorization 헤더", "Bearer 토큰인증방식을사용하도록 바꿨다 2번", "sk-learn-pipeline-example-notebook",
                 "/path/sk-toggleable-content-main.css", "npm_config_registry_something_long_name", "password=S3cretPw99!", "eyJ.eyJ.", f"`{head}` 로 시작하면 키다\n### 다음 액션\n1. 할 일"):
        assert mask_secrets(text) == text, mask_secrets(text)
    cut = f"{head}\n{'aB3d' * 16}\n{'aB3d' * 16}\n### 다음 액션\n1. 할 일"  # 끝줄이 잘렸다
    assert mask_secrets(cut) == "[비밀값 가림]\n### 다음 액션\n1. 할 일"


def test_mask_secrets_stays_fast_on_large_text():
    n = 300000
    head = "-----BEGIN PRIVATE " + "KEY-----"
    for piece in ("sk-", "sk-a", "eyJ", "eyJa.", "eyJ-", "Bearer ", "Bearer a", "Bearer" + " " * 500, "ghp_", "xoxb-", "AIza", "-----BEGIN ", head, head + "a ",
                  head + "a" * 19 + " ", "-", " ", "a", "가나다 ", "a1B2"):
        for text in (piece * (n // len(piece)), head + piece * (n // len(piece)) + "!"):
            t = time.perf_counter()
            mask_secrets(text)
            assert time.perf_counter() - t < 3, (piece[:40], time.perf_counter() - t)


def test_render_turn_format_and_clipping():
    turn = {"prompt": "줄1\n## 줄2 " + "가" * 500, "reply": "나" * 700 + " sk-ant-abc123def456ghi",
            "tools": ["Edit", "Edit", "Bash"], "files": ["a.py"]}
    out = render_turn(turn, datetime(2026, 11, 9, 14, 2))
    assert out.lstrip().startswith("## 2026-11-09 14:02 turn\n")
    assert "\n## " not in out.lstrip()[3:], out  # 여러 줄 입력도 헤더를 만들지 않음
    assert "**변경:** a.py" in out and "**도구:** Edit, Bash" in out
    req = next(l for l in out.splitlines() if l.startswith("**요청:**"))
    res = next(l for l in out.splitlines() if l.startswith("**결과:**"))
    assert len(req) <= 410 and len(res) <= 610


def test_render_turn_masks_before_clipping():
    key = "sk-ant-abc123def456ghi"
    out = render_turn({"prompt": key, "reply": key, "tools": [], "files": [key], "agents": [key]}, datetime(2026, 11, 9))
    assert "sk-ant" not in out and out.count("[비밀값 가림]") == 4


def test_append_log_by_date_appends_only():
    root = _project()
    path = append_log(root, "하나\n", datetime(2026, 11, 9, 23, 59))
    assert path == root / ".leneu-session" / "logs" / "2026-11-09.md"
    append_log(root, "둘\n", datetime(2026, 11, 9, 23, 59))
    assert path.read_text() == "하나\n둘\n"
    assert append_log(root, "셋\n", datetime(2026, 11, 10)).name == "2026-11-10.md"


def test_read_from_skips_broken_lines():
    p = Path(tempfile.mkdtemp()) / "t.jsonl"
    p.write_text('{"type":"user"}\n{broken\n\n[1]\n')
    assert _read_from(str(p), 0) == ([{"type": "user", "_pos": 0}], p.stat().st_size)
    assert _read_from("", 0) == ([], 0) and _read_from("/nonexistent", 0) == ([], 0)


CFG = {"context_window": 1000000, "clear_recommend_pct": 30, "checkpoint_every_pct": 10}


def _capture(fn, *args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*args)
    return json.loads(buf.getvalue()) if buf.getvalue().strip() else None


def _stop(root, tokens, active=False, sid="s1", prompt="요청", tasks=None):
    """토큰 수가 tokens인 transcript로 Stop 훅을 한 번 돌린다. tasks는 Stop 입력의 background_tasks."""
    t = root / f"t-{sid}.jsonl"
    usage = {"input_tokens": tokens} if tokens else None
    n = sum(1 for _ in t.open()) if t.exists() else 0
    with t.open("a") as f:
        f.write(json.dumps(dict(_user(prompt), uuid=f"u{n}")) + "\n")
        f.write(json.dumps(dict(_assistant("답", usage=usage), uuid=f"a{n}")) + "\n")
    data = {"cwd": str(root), "session_id": sid, "transcript_path": str(t),
            "stop_hook_active": active, "hook_event_name": "Stop"}
    if tasks is not None:
        data["background_tasks"] = tasks
    return _capture(on_stop, data)


def _log_text(root):
    return "".join(p.read_text() for p in sorted((root / ".leneu-session" / "logs").glob("*.md")))


def test_decide_checkpoint_threshold():
    assert decide_checkpoint(CFG, {"last_ckpt": 47000}, 146999) == "none"
    assert decide_checkpoint(CFG, {"last_ckpt": 47000}, 147000) == "checkpoint"


def test_decide_checkpoint_recommends_clear_past_limit():
    assert decide_checkpoint(CFG, {"last_ckpt": 247000}, 347000) == "checkpoint+clear"
    assert decide_checkpoint(CFG, {"last_ckpt": 299000}, 299500) == "none"  # 넘어도 간격 전이면 조용히


def test_checkpoint_reason_contents():
    root = _project()
    r = checkpoint_reason(root, True)
    for h in ["현재 작업의 요구와 사용자 정정", "확인된 사실", "변경 파일과 검증 여부", "결정", "막다른 길", "완료 기준", "다음 액션"]:
        assert h in r, h
    assert r.index("완료 기준") < r.index("다음 액션")
    assert str(root / ".leneu-session" / ".pending-checkpoint.md") in r
    assert "/clear" in r and "비밀값" in r
    assert "/clear" not in checkpoint_reason(root, False)


def test_stop_first_measure_sets_baseline_without_block():
    root = _project()
    assert _stop(root, 47000) is None
    sess = load_state(root)["s1"]
    assert sess["baseline"] == 47000 and sess["last_ckpt"] == 47000


def test_stop_blocks_once_per_interval():
    root = _project()
    (root / ".leneu-session" / "config.json").write_text('{"checkpoint_every_pct": 10}')
    _stop(root, 47000)
    assert _stop(root, 146999) is None
    out = _stop(root, 147000)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "Stop" and "decision" not in out
    assert ".pending-checkpoint-s1.md" in ctx and "/clear" not in ctx
    assert _stop(root, 148000) is None  # 다음 턴에 또 재촉하지 않는다


def test_stop_recommends_clear_at_limit():
    root = _project()
    _stop(root, 250000)
    assert "/clear" in _stop(root, 350000)["hookSpecificOutput"]["additionalContext"]


def test_stop_hook_active_never_blocks():
    root = _project()
    _stop(root, 47000)
    assert _stop(root, 900000, active=True) is None
    assert load_state(root)["s1"]["last_ckpt"] == 47000


def test_stop_resets_after_compaction():
    root = _project()
    _stop(root, 300000)
    assert _stop(root, 50000) is None
    sess = load_state(root)["s1"]
    assert sess["baseline"] == 50000 and sess["last_ckpt"] == 50000


def test_stop_records_all_new_turns_once():
    root = _project()
    t = root / "t.jsonl"
    data = {"cwd": str(root), "session_id": "s", "transcript_path": str(t)}
    t.write_text(json.dumps(dict(_user("처음"), uuid="0")) + "\n")
    _capture(on_stop, data)  # 커서를 잡는다
    entries = [dict(_user("첫째"), uuid="1"), dict(_assistant("답1", usage=USAGE), uuid="2"),
               dict(_user("둘째"), uuid="3"), dict(_assistant("답2", usage=USAGE), uuid="4")]
    with t.open("a") as f:
        f.write("".join(json.dumps(e) + "\n" for e in entries))
    _capture(on_stop, data)
    _capture(on_stop, data)
    text = _log_text(root)
    assert text.count("첫째") == 1 and text.count("둘째") == 1


def test_stop_active_does_not_record_checkpoint_instruction():
    root = _project()
    _stop(root, 47000, prompt="기록됨")
    t = root / "t-s1.jsonl"
    hook = {"type": "attachment", "uuid": "h1", "attachment": {"type": "hook_additional_context", "content": ["체크포인트지시"]}}
    with t.open("a") as f:  # 실제로는 첨부로 들어온다 (2026-11-12 transcript 확인)
        f.write(json.dumps(hook) + "\n" + json.dumps(dict(_assistant("체크포인트 저장", usage=USAGE), uuid="a8")) + "\n")
    _capture(on_stop, {"cwd": str(root), "session_id": "s1", "transcript_path": str(t), "stop_hook_active": True})
    text = _log_text(root)
    assert "기록됨" in text and "체크포인트지시" not in text and "체크포인트 저장" not in text


def test_stop_without_usage_records_turn_without_block():
    root = _project()
    assert _stop(root, None, prompt="사용량없음") is None
    assert "사용량없음" in _log_text(root)


def test_stop_uninitialized_project_creates_nothing():
    d = Path(tempfile.mkdtemp()).resolve()
    (d / ".git").mkdir()
    assert _stop(d, 500000) is None
    assert not (d / ".leneu-session").exists()


def test_consume_pending_moves_to_log_once():
    root = _project()
    pending = root / ".leneu-session" / ".pending-checkpoint.md"
    pending.write_text("### 다음 액션\n1. 일\n")
    now = datetime(2026, 11, 9, 14, 15)
    assert consume_pending(root, 147000, "6f74a221-xxxx", "/tmp/t.jsonl", now) is True
    assert not pending.exists()
    assert consume_pending(root, 147000, "6f74a221-xxxx", "/tmp/t.jsonl", now) is False
    text = _log_text(root)
    assert "## 2026-11-09 14:15 checkpoint tokens=147000 session=6f74a221\n" in text
    assert "**원본:** /tmp/t.jsonl" in text and text.count("1. 일") == 1


def test_consume_pending_demotes_headers_and_masks():
    root = _project()
    pending = root / ".leneu-session" / ".pending-checkpoint.md"
    pending.write_text("## 제목\n# 큰제목\n### 유지\nsk-ant-abc123def456ghi\n")
    consume_pending(root, 1, "s", "t", datetime(2026, 11, 9))
    text = _log_text(root)
    body = text.split("**원본:** t\n")[1]
    assert "\n## " not in "\n" + body and "\n# " not in "\n" + body
    assert "### 제목" in body and "### 큰제목" in body and "### 유지" in body
    assert "sk-ant" not in body


def test_consume_pending_empty_is_discarded():
    root = _project()
    pending = root / ".leneu-session" / ".pending-checkpoint.md"
    pending.write_text("  \n")
    assert consume_pending(root, 1, "s", "t", datetime(2026, 11, 9)) is False
    assert not pending.exists() and _log_text(root) == ""


def test_stop_moves_leftover_pending_from_crash():
    root = _project()
    (root / ".leneu-session" / ".pending-checkpoint.md").write_text("### 다음 액션\n남은 것\n")
    _stop(root, 47000)
    assert _log_text(root).count("남은 것") == 1


def test_load_settled_waits_for_late_flush():
    p = Path(tempfile.mkdtemp()) / "t.jsonl"
    p.write_text(json.dumps(_user("요청")) + "\n")

    def flush():
        with p.open("a") as f:
            f.write(json.dumps(_assistant("늦은 답", usage=USAGE)) + "\n")

    threading.Timer(0.2, flush).start()
    assert context_tokens(load_settled(str(p), "늦은 답")) == 79000


def test_load_settled_gives_up_and_no_wait_without_message():
    p = Path(tempfile.mkdtemp()) / "t.jsonl"
    p.write_text(json.dumps(_user("요청")) + "\n")
    start = time.monotonic()
    assert len(load_settled(str(p), None)) == 1
    assert time.monotonic() - start < 0.2
    assert len(load_settled(str(p), "안 옴", wait=0.2)) == 1


def test_stop_late_flush_keeps_reply_without_duplicates():
    """Stop 시점에 응답이 아직 안 쓰였어도 결과가 남고, 다음 턴에 중복되지 않는다."""
    root = _project()
    t = root / "t.jsonl"
    meta = {"type": "last-prompt"}  # uuid 없는 항목이 끝에 와도 커서가 유지되어야 한다
    t.write_text(json.dumps(dict(_user("첫째"), uuid="1")) + "\n" + json.dumps(meta) + "\n")
    data = {"cwd": str(root), "session_id": "s", "transcript_path": str(t), "last_assistant_message": "첫 답"}
    old, globals()["FLUSH_WAIT"] = FLUSH_WAIT, 0.1
    try:
        _capture(on_stop, data)
        with t.open("a") as f:
            f.write(json.dumps(dict(_assistant("첫 답", usage=USAGE), uuid="2")) + "\n")
            f.write(json.dumps(dict(_user("둘째"), uuid="3")) + "\n")
            f.write(json.dumps(dict(_assistant("둘째 답", usage=USAGE), uuid="4")) + "\n")
        _capture(on_stop, dict(data, last_assistant_message="둘째 답"))
    finally:
        globals()["FLUSH_WAIT"] = old
    text = _log_text(root)
    assert text.count("**요청:** 첫째") == 1, text
    assert "**결과:** 첫 답" in text and "**요청:** 둘째" in text and "둘째 답" in text


def _with_entrypoint(value, fn):
    old = os.environ.get("CLAUDE_CODE_ENTRYPOINT")
    os.environ["CLAUDE_CODE_ENTRYPOINT"] = value
    try:
        return fn()
    finally:
        if old is None:
            del os.environ["CLAUDE_CODE_ENTRYPOINT"]
        else:
            os.environ["CLAUDE_CODE_ENTRYPOINT"] = old


def test_is_noninteractive():
    assert is_noninteractive("sdk-cli") and is_noninteractive("sdk-ts")
    assert not is_noninteractive("cli") and not is_noninteractive(None)


def test_stop_noninteractive_records_turn_without_checkpoint():
    root = _project()
    _with_entrypoint("sdk-cli", lambda: _stop(root, 47000, prompt="헤드리스"))
    assert _with_entrypoint("sdk-cli", lambda: _stop(root, 500000)) is None
    assert "헤드리스" in _log_text(root)


def test_session_start_noninteractive_injects_nothing():
    root = _project()
    _write_log(root, "2026-11-09", CKPT)
    data = {"cwd": str(root), "source": "startup"}
    assert _with_entrypoint("sdk-cli", lambda: _capture(on_session_start, data)) is None


def _raw(fn, *args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*args)
    return buf.getvalue()


def _compact(root, sid, trigger, transcript, **more):
    """끝까지 간 압축 한 번. 두 훅이 출력한 글을 돌려준다."""
    data = {"cwd": str(root), "session_id": sid, "trigger": trigger, "transcript_path": transcript, **more}
    return _raw(on_precompact, data) + _raw(on_postcompact, data)


def test_on_postcompact_records_without_affecting_lookup():
    root = _project()
    _write_log(root, "2026-11-09", CKPT)
    _compact(root, "s1", "auto", "/tmp/t.jsonl")
    text = _log_text(root)
    assert " compact" in text and "/tmp/t.jsonl" in text and "auto" in text
    assert "체크포인트 본문표식" in latest_checkpoint(root)[1]
    assert "compact" not in latest_checkpoint(root)[1]


def test_precompact_leaves_compaction_summary_to_claude_code():
    """압축 요약은 Claude Code 기본 방식에 맡긴다 (2026-12-02 결정: 양식 지정의 효과를 재지 않았다).
    PreCompact의 stdout은 요약 지시문이 되므로 아무것도 내지 않는다."""
    root = _project()
    assert _compact(root, "s1", "auto", "/tmp/t.jsonl") == ""
    assert " compact" in _log_text(root)


def test_compact_header_records_tokens_and_idle_minutes():
    """기본값(5%/30%)을 자료로 다시 정하려고 압축 시점의 크기와 방치 시간을 남긴다."""
    root = _project()
    t = root / "t.jsonl"
    then = (datetime.now(timezone.utc) - timedelta(minutes=55)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    t.write_text(json.dumps(dict(_assistant("답", usage={"input_tokens": 253586}), uuid="a1", timestamp=then)) + "\n")
    _compact(root, "s1", "auto", str(t))
    header = next(l for l in _log_text(root).splitlines() if " compact" in l)
    assert "trigger=auto" in header and "tokens=253586" in header and re.search(r"idle=5[45]\b", header)

def _worktree(main_enabled=True):
    main = Path(tempfile.mkdtemp()).resolve()
    (main / ".git" / "worktrees" / "w").mkdir(parents=True)
    (main / ".git" / "worktrees" / "w" / "commondir").write_text("../..\n")
    if main_enabled:
        (main / ".leneu-session" / "logs").mkdir(parents=True)
    wt = Path(tempfile.mkdtemp()).resolve()
    (wt / ".git").write_text(f"gitdir: {main}/.git/worktrees/w\n")
    return main, wt


def test_ensure_worktree_enables_when_main_is_on():
    main, wt = _worktree()
    (main / ".leneu-session" / "config.json").write_text('{"context_window": 200000}')
    (wt / "sub").mkdir()
    assert ensure_worktree(str(wt / "sub")) == wt
    assert (wt / ".leneu-session" / ".gitignore").read_text() == "*\n"
    assert (wt / ".leneu-session" / "logs").is_dir()
    assert load_config(wt)["context_window"] == 200000
    assert find_root(str(wt)) == wt


def test_ensure_worktree_skips_when_main_off_or_disabled():
    _, wt = _worktree(main_enabled=False)
    assert ensure_worktree(str(wt)) is None and not (wt / ".leneu-session").exists()
    main, wt2 = _worktree()
    (main / ".leneu-session" / "disabled").touch()
    assert ensure_worktree(str(wt2)) is None and not (wt2 / ".leneu-session").exists()


def test_ensure_worktree_ignores_normal_repo_and_submodule():
    d = Path(tempfile.mkdtemp()).resolve()
    (d / ".git").mkdir()
    assert ensure_worktree(str(d)) is None
    sub = Path(tempfile.mkdtemp()).resolve()
    (sub / "modules" / "m").mkdir(parents=True)  # 서브모듈에는 commondir이 없다
    (d / "m").mkdir()
    (d / "m" / ".git").write_text(f"gitdir: {sub}/modules/m\n")
    assert ensure_worktree(str(d / "m")) is None


def test_ensure_worktree_keeps_existing_and_handles_broken_git_file():
    main, wt = _worktree()
    (wt / ".leneu-session").mkdir()
    (wt / ".leneu-session" / "disabled").touch()
    assert ensure_worktree(str(wt)) is None and find_root(str(wt)) is None
    d = Path(tempfile.mkdtemp()).resolve()
    (d / ".git").write_text("쓰레기\n")
    assert ensure_worktree(str(d)) is None


def test_session_start_autostarts_worktree():
    _, wt = _worktree()
    _capture(on_session_start, {"cwd": str(wt), "source": "startup"})
    assert (wt / ".leneu-session").is_dir()


def test_new_errors_reports_once():
    root = _project()
    assert new_errors(root) is None
    log_error(root, ValueError("하나"))
    log_error(root, ValueError("둘"))
    msg = new_errors(root)
    assert "2" in msg and "둘" in msg and "hook-errors" in msg
    assert new_errors(root) is None
    log_error(root, ValueError("셋"))
    assert "셋" in new_errors(root)
    assert "하나" in (root / ".leneu-session" / "hook-errors.old.log").read_text()


def test_session_start_shows_errors_to_user():
    root = _project()
    log_error(root, ValueError("터짐"))
    out = _capture(on_session_start, {"cwd": str(root), "source": "resume"})
    assert "터짐" in out["systemMessage"] and "hookSpecificOutput" not in out
    assert _capture(on_session_start, {"cwd": str(root), "source": "resume"}) is None


def _handoff(root, name, body, when):
    d = root / ".leneu-session" / "handoffs"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(body)
    os.utime(p, (when.timestamp(), when.timestamp()))
    return p


def test_latest_handoff_uses_newest_mtime():
    root = _project()
    assert latest_handoff(root) is None
    _handoff(root, "handoff-1.md", "옛것", datetime(2026, 11, 9, 10, 0, 30))
    new = _handoff(root, "handoff-2.md", "새것", datetime(2026, 11, 9, 11, 0, 30))
    (root / ".leneu-session" / "handoffs" / "other.md").write_text("무관")
    assert latest_handoff(root) == (datetime(2026, 11, 9, 11, 0), new)


def test_build_context_prefers_newer_handoff_with_later_turns():
    root = _project()
    _write_log(root, "2026-11-09", CKPT + TURN)
    _handoff(root, "handoff-1.md", "인계 본문표식", datetime(2026, 11, 9, 14, 30, 40))
    c = build_context(root, "clear", NOW)
    assert "인계 본문표식" in c and "체크포인트 본문표식" not in c
    assert "이후 턴표식" in c  # 같은 분의 턴을 잃지 않는다


def test_build_context_prefers_newer_checkpoint_over_old_handoff():
    root = _project()
    _write_log(root, "2026-11-09", CKPT)
    _handoff(root, "handoff-1.md", "인계 본문표식", datetime(2026, 11, 9, 9, 0))
    c = build_context(root, "clear", NOW)
    assert "체크포인트 본문표식" in c and "인계 본문표식" not in c


def test_build_context_compact_points_to_handoff_when_newest():
    root = _project()
    _write_log(root, "2026-11-09", CKPT)
    _handoff(root, "handoff-1.md", "인계 본문표식", datetime(2026, 11, 9, 14, 40))
    c = build_context(root, "compact", NOW)
    assert "handoff-1.md" in c and "인계 본문표식" in c


def test_stop_new_handoff_resets_interval_without_checkpoint():
    root = _project()
    (root / ".leneu-session" / "config.json").write_text('{"checkpoint_every_pct": 10}')
    _handoff(root, "handoff-0.md", "세션 전", datetime(2026, 11, 8))
    _stop(root, 47000)
    _handoff(root, "handoff-1.md", "수동", datetime(2026, 11, 9, 14, 40))
    assert _stop(root, 150000) is None
    assert load_state(root)["s1"]["last_ckpt"] == 150000
    assert _stop(root, 200000) is None
    assert _stop(root, 250000) is not None


def test_stop_old_handoff_does_not_suppress_checkpoint():
    root = _project()
    _handoff(root, "handoff-0.md", "세션 전", datetime(2026, 11, 8))
    _stop(root, 47000)
    assert _stop(root, 150000) is not None


def test_is_allowed_write_handoffs_only_direct_children():
    root = _project()
    d = root / ".leneu-session/handoffs"
    assert is_allowed_write(root, str(d / "handoff-20261109-1430.md"))
    assert not is_allowed_write(root, str(d / "other.md"))
    assert not is_allowed_write(root, str(d / "sub/handoff-1.md"))
    assert not is_allowed_write(root, str(d / "../handoff-1.md"))
    assert not is_allowed_write(root, str(d / "handoff-1.txt"))


def test_cli_handoff_path_keeps_all_by_default():
    root = _project()
    for i in range(12):
        _handoff(root, f"handoff-{i:02}.md", "x", datetime(2026, 11, 1 + i))
    out = cli_handoff_path(str(root), datetime(2026, 11, 20, 14, 30))
    assert "지웠습니다" not in out and len(list((root / ".leneu-session/handoffs").iterdir())) == 12


def test_cli_handoff_path_prunes_to_make_room():
    root = _project()
    (root / ".leneu-session" / "config.json").write_text('{"keep_handoffs": 10}')
    for i in range(12):
        _handoff(root, f"handoff-{i:02}.md", "x", datetime(2026, 11, 1 + i))
    out = cli_handoff_path(str(root), datetime(2026, 11, 20, 14, 30))
    assert str(root / ".leneu-session/handoffs/handoff-20261120-1430.md") in out
    assert "3" in out  # 지운 개수를 알린다
    left = {p.name for p in (root / ".leneu-session/handoffs").iterdir()}
    assert len(left) == 9 and "handoff-11.md" in left and "handoff-00.md" not in left


def test_cli_handoff_path_accepts_fractional_keep():
    root = _project()
    (root / ".leneu-session" / "config.json").write_text('{"keep_handoffs": 2.5}')
    for i in range(4):
        _handoff(root, f"handoff-{i:02}.md", "x", datetime(2026, 11, 1 + i))
    assert "handoff-20261120-1430" in cli_handoff_path(str(root), datetime(2026, 11, 20, 14, 30))


def _write_log(root, date, text):
    (root / ".leneu-session" / "logs" / f"{date}.md").write_text(text)


CKPT = "\n## 2026-11-09 14:15 checkpoint tokens=1 session=s\n**원본:** t\n### 다음 액션\n체크포인트 본문표식\n"
TURN = "\n## 2026-11-09 14:30 turn\n**요청:** 이후 턴표식\n"
NOW = datetime(2026, 11, 9, 15, 0)


def test_latest_checkpoint_stops_at_next_header():
    root = _project()
    _write_log(root, "2026-11-09", CKPT + TURN)
    dt, body, path = latest_checkpoint(root)
    assert dt == datetime(2026, 11, 9, 14, 15)
    assert "체크포인트 본문표식" in body and "이후 턴표식" not in body
    assert path.name == "2026-11-09.md"


def test_latest_checkpoint_picks_last_and_searches_older_files():
    root = _project()
    _write_log(root, "2026-11-08", CKPT.replace("2026-11-09", "2026-11-08").replace("본문표식", "어제"))
    _write_log(root, "2026-11-09", TURN)
    assert "어제" in latest_checkpoint(root)[1]
    _write_log(root, "2026-11-09", CKPT + CKPT.replace("본문표식", "나중"))
    assert "나중" in latest_checkpoint(root)[1]
    assert latest_checkpoint(_project()) is None


def test_turns_after_crosses_midnight_and_excludes_others():
    root = _project()
    _write_log(root, "2026-11-08", "\n## 2026-11-08 23:00 turn\n오래됨\n\n## 2026-11-08 23:50 turn\n어젯밤\n")
    compact = "\n## 2026-11-09 00:20 compact\n압축표식\n"
    _write_log(root, "2026-11-09", "\n## 2026-11-09 00:10 turn\n오늘\n" + compact)
    out = turns_after(root, datetime(2026, 11, 8, 23, 30))
    assert "어젯밤" in out and "오늘" in out
    assert "오래됨" not in out and "압축표식" not in out


def test_build_context_clear_injects_checkpoint_and_later_turns():
    root = _project()
    _write_log(root, "2026-11-09", CKPT + TURN)
    c = build_context(root, "clear", NOW)
    assert "체크포인트 본문표식" in c and "이후 턴표식" in c
    assert "확인" in c and "무시" in c and "." in c


def test_build_context_compact_restores_checkpoint_without_briefing():
    root = _project()
    _write_log(root, "2026-11-09", CKPT + TURN)
    c = build_context(root, "compact", NOW)
    assert "체크포인트 본문표식" in c and "이후 턴표식" in c and "2026-11-09.md" in c
    assert "계속" in c and "브리핑" in c and "." not in c.split("\n")[0][:20]


def test_build_context_resume_and_fork_inject_nothing():
    root = _project()
    _write_log(root, "2026-11-09", CKPT)
    assert build_context(root, "resume", NOW) is None
    assert build_context(root, "fork", NOW) is None


def test_build_context_startup_asks_only_when_old():
    root = _project()
    _write_log(root, "2026-11-09", CKPT)
    fresh = build_context(root, "startup", datetime(2026, 11, 9, 15, 15))
    old = build_context(root, "startup", datetime(2026, 11, 10, 15, 16))
    assert "체크포인트 본문표식" in fresh and "물어" not in fresh
    assert "체크포인트 본문표식" in old and "물어" in old


def test_build_context_empty_is_none():
    assert build_context(_project(), "clear", NOW) is None
    assert build_context(_project(), "compact", NOW) is None


def test_build_context_turns_only():
    root = _project()
    _write_log(root, "2026-11-09", TURN)
    assert "이후 턴표식" in build_context(root, "clear", NOW)
    assert build_context(root, "compact", NOW) is None


def test_build_context_clips_turns_before_checkpoint():
    root = _project()
    many = "".join(f"\n## 2026-11-09 14:30 turn\n{'가' * 500} 턴{i}\n" for i in range(40))
    _write_log(root, "2026-11-09", CKPT + many)
    c = build_context(root, "clear", NOW)
    assert len(c) <= 8000 + 1000
    assert "체크포인트 본문표식" in c and "턴39" in c and "턴0\n" not in c
    assert "2026-11-09.md" in c


def test_is_allowed_write_only_pending():
    root = _project()
    assert is_allowed_write(root, str(root / ".leneu-session/.pending-checkpoint.md"))
    assert not is_allowed_write(root, str(root / ".leneu-session/logs/2026-11-09.md"))
    assert not is_allowed_write(root, str(root / ".leneu-session/../evil.md"))
    assert not is_allowed_write(root, str(root / ".leneu-session/logs/../../evil.md"))
    assert not is_allowed_write(root, "/etc/passwd")
    assert not is_allowed_write(root, "")


def test_is_allowed_write_rejects_symlink_escape():
    root = _project()
    target = root / "outside.md"
    (root / ".leneu-session" / ".pending-checkpoint.md").symlink_to(target)
    assert not is_allowed_write(root, str(root / ".leneu-session/.pending-checkpoint.md"))


def test_on_pre_tool_use_allows_and_stays_silent_otherwise():
    root = _project()
    data = {"cwd": str(root), "tool_name": "Write",
            "tool_input": {"file_path": str(root / ".leneu-session/.pending-checkpoint.md")}}
    out = _capture(on_pre_tool_use, data)
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert out["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert _capture(on_pre_tool_use, dict(data, tool_input={"file_path": "/etc/passwd"})) is None
    assert _capture(on_pre_tool_use, dict(data, tool_name="Edit")) is None


def test_saved_checkpoint_and_handoff_have_secrets_masked():
    root = _project()
    key = _fake_keys()[0]
    for name in (".pending-checkpoint-s1.md", "handoffs/handoff-20261109-1500-s1.md"):
        path = str(root / DIR / name)
        write = lambda text: _capture(on_pre_tool_use, {"cwd": str(root), "tool_name": "Write", "tool_input": {"file_path": path, "content": text}})["hookSpecificOutput"]
        plain = "# 제목\r\n\n  kim@x.io 010-1234-5678\t끝 \n\n"
        out = write(plain)
        assert out["permissionDecision"] == "allow" and "updatedInput" not in out  # 가릴 것이 없으면 건드리지 않는다
        out = write(plain + f"키는{key}를 써\n" + plain)
        assert out["permissionDecision"] == "allow"
        assert out["updatedInput"] == {"file_path": path, "content": plain + "키는[비밀값 가림]를 써\n" + plain}


def test_on_session_start_outputs_additional_context():
    root = _project()
    _write_log(root, "2026-11-09", CKPT)
    out = _capture(on_session_start, {"cwd": str(root), "source": "clear"})
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "체크포인트 본문표식" in out["hookSpecificOutput"]["additionalContext"]
    assert _capture(on_session_start, {"cwd": str(root), "source": "resume"}) is None


def test_cli_init_creates_gitignore_and_reports_when_repeated():
    d = Path(tempfile.mkdtemp()).resolve()
    (d / ".git").mkdir()
    (d / "sub").mkdir()
    msg = cli_init(str(d / "sub"))
    assert (d / ".leneu-session" / ".gitignore").read_text() == "*\n"
    assert (d / ".leneu-session" / "logs").is_dir()
    assert not (d / "sub" / ".leneu-session").exists()
    assert "다음 턴" in msg
    assert "이미 켜져" in cli_init(str(d))


def test_cli_stop_keeps_logs_and_init_reenables():
    root = _project()
    _write_log(root, "2026-11-09", TURN)
    assert "/leneu-session:leneu-init" in cli_stop(str(root))
    assert (root / ".leneu-session" / "disabled").exists()
    assert "이후 턴표식" in _log_text(root)
    assert _stop(root, 47000, prompt="꺼짐표식") is None
    assert "꺼짐표식" not in _log_text(root)
    assert "다시" in cli_init(str(root))
    assert find_root(str(root)) == root
    assert "이후 턴표식" in _log_text(root)


def test_cli_init_refuses_home():
    home = Path(tempfile.mkdtemp()).resolve()
    old = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        assert "프로젝트 폴더" in cli_init(str(home))
        assert not (home / ".leneu-session").exists()
    finally:
        os.environ["HOME"] = old


def test_cli_stop_without_folder_creates_nothing():
    d = Path(tempfile.mkdtemp()).resolve()
    (d / ".git").mkdir()
    cli_stop(str(d))
    assert not (d / ".leneu-session").exists()


def test_decide_checkpoint_recommends_as_soon_as_limit_is_crossed():
    assert decide_checkpoint(CFG, {"last_ckpt": 280000}, 300000) == "checkpoint+clear"
    assert decide_checkpoint(CFG, {"last_ckpt": 300000, "recommended": True}, 350000) == "none"
    assert decide_checkpoint(CFG, {"last_ckpt": 300000, "recommended": True}, 400000) == "checkpoint+clear"


def test_stop_recommends_on_first_turn_past_limit_then_at_intervals():
    root = _project()
    _stop(root, 250000)
    assert "/clear" in _stop(root, 305000)["hookSpecificOutput"]["additionalContext"]
    assert _stop(root, 350000) is None  # 다음 턴에 또 재촉하지 않는다
    assert "/clear" in _stop(root, 405000)["hookSpecificOutput"]["additionalContext"]


def test_stop_first_measure_past_limit_recommends():
    root = _project()  # 세션 중간에 켰거나 첫 턴이 큰 경우
    assert "/clear" in _stop(root, 400000)["hookSpecificOutput"]["additionalContext"]


def test_stop_recommends_again_after_compaction():
    root = _project()
    _stop(root, 305000)
    assert _stop(root, 50000) is None
    assert "/clear" in _stop(root, 301000)["hookSpecificOutput"]["additionalContext"]


def test_checkpoint_reason_is_short():
    r = checkpoint_reason(_project(), True)
    assert len(r.splitlines()) <= 3 and len(r) < 700, (len(r.splitlines()), len(r))


def test_session_end_logs_interrupted_turn_once():
    root = _project()
    _stop(root, 47000, prompt="앞요청")
    t = root / "t-s1.jsonl"
    _append(t, dict(_user("중단된요청"), uuid="x1"), dict(_assistant("하다만답"), uuid="x2"),
            dict(_user("[Request interrupted by user]"), uuid="x3"))
    on_session_end({"cwd": str(root), "session_id": "s1", "transcript_path": str(t), "reason": "clear"})
    on_session_end({"cwd": str(root), "session_id": "s1", "transcript_path": str(t), "reason": "clear"})
    text = _log_text(root)
    assert text.count("중단된요청") == 1 and "하다만답" in text and "interrupted" not in text
    _stop(root, 47000, prompt="뒤요청")
    assert _log_text(root).count("중단된요청") == 1


def test_parse_turns_skips_interrupt_marker():
    turns = parse_turns([_user("요청"), _assistant("일부"), _user("[Request interrupted by user for tool use]")])
    assert [t["prompt"] for t in turns] == ["요청"]


def _append(t, *entries, **kw):
    with t.open("a", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, **kw) + "\n")


def test_stop_survives_malformed_entries_without_repeating():
    malformed = [
        {"type": "user", "uuid": "b", "message": None},
        {"type": "assistant", "uuid": "b", "message": "문자열"},
        {"type": "assistant", "uuid": "b", "message": {"usage": 5, "content": []}},
        {"type": "assistant", "uuid": "b", "message": {"content": [{"type": "text", "text": None}]}},
        {"type": "assistant", "uuid": "b", "message": {"content": [{"type": "tool_use", "name": "Edit", "input": "x"}]}},
        {"type": "assistant", "uuid": "b", "message": {"content": [{"type": "tool_use", "name": None, "input": {"file_path": 3}}]}},
    ]
    for bad in malformed:
        root = _project()
        _stop(root, 47000, prompt="앞요청")
        _append(root / "t-s1.jsonl", bad)
        _stop(root, 47000, prompt="뒤요청")
        _stop(root, 47000, prompt="끝요청")
        text = _log_text(root)
        assert all(text.count(p) == 1 for p in ("앞요청", "뒤요청", "끝요청")), (bad, text)


def test_stop_survives_lone_surrogate():
    root = _project()
    _stop(root, 47000, prompt="이모지\ud83d끝")
    _stop(root, 47000, prompt="다음")
    text = _log_text(root)
    assert text.count("이모지") == 1 and "다음" in text and "cursor" in load_state(root)["s1"]


def test_stop_saves_cursor_when_logging_fails():
    root = _project()
    _stop(root, 47000, prompt="먼저")
    old, globals()["append_log"] = append_log, lambda *a: (_ for _ in ()).throw(OSError("디스크"))
    try:
        _stop(root, 47000, prompt="실패턴")
        assert False, "오류는 main까지 올라가 기록되어야 한다"
    except OSError:
        pass
    finally:
        globals()["append_log"] = old
    _stop(root, 47000, prompt="회복")
    text = _log_text(root)
    assert text.count("먼저") == 1 and text.count("회복") == 1 and "실패턴" not in text


def test_stop_recovers_from_wrong_shape_state():
    for broken in ('{"s1": 5}', '{"s1": {"last_ckpt": "x"}}', '{"s1": []}'):
        root = _project()
        (root / ".leneu-session" / ".state.json").write_text(broken)
        assert _stop(root, 47000) is None
        assert load_state(root)["s1"]["last_ckpt"] == 47000


def test_read_from_keeps_unicode_line_separators():
    p = Path(tempfile.mkdtemp()) / "t.jsonl"
    _append(p, _user("앞 뒤"), _user("가\u0085나"), ensure_ascii=False)
    assert [e["message"]["content"] for e in _read_from(str(p), 0)[0]] == ["앞 뒤", "가\u0085나"]


def test_stop_first_sight_logs_only_last_turn():
    root = _project()
    t = root / "t.jsonl"
    _append(t, dict(_user("예전요청"), uuid="1"), dict(_assistant("답", usage=USAGE), uuid="2"),
            dict(_user("지금요청"), uuid="3"), dict(_assistant("답", usage=USAGE), uuid="4"))
    _capture(on_stop, {"cwd": str(root), "session_id": "s", "transcript_path": str(t)})
    text = _log_text(root)
    assert "지금요청" in text and "예전요청" not in text


def test_stop_broken_state_does_not_relog_earlier_turns():
    root = _project()
    _stop(root, 47000, prompt="기록된요청")
    (root / ".leneu-session" / ".state.json").write_text("{broken")
    _stop(root, 47000, prompt="새요청")
    text = _log_text(root)
    assert text.count("기록된요청") == 1 and text.count("새요청") == 1


def test_reenable_does_not_log_turns_from_while_off():
    root = _project()
    _stop(root, 47000, prompt="켜진때")
    cli_stop(str(root))
    _stop(root, 47000, prompt="비공개요청")
    cli_init(str(root))
    _stop(root, 47000, prompt="다시켠뒤")
    text = _log_text(root)
    assert "비공개요청" not in text and "다시켠뒤" in text and text.count("켜진때") == 1


def test_parse_turns_records_slash_commands():
    cmd = "<command-message>deploy</command-message>\n<command-name>/deploy</command-name>\n<command-args>production now</command-args>"
    turns = parse_turns([_user(cmd), _user("펼친 본문", isMeta=True), _assistant("배포함")])
    assert [(t["prompt"], t["reply"]) for t in turns] == [("/deploy production now", "배포함")]


def test_parse_turns_drops_local_commands_without_reply():
    turns = parse_turns([
        _user("<command-name>/clear</command-name>\n<command-message>clear</command-message>\n<command-args></command-args>"),
        _user("<local-command-stdout></local-command-stdout>"),
        _user("."), _assistant("이어감"),
    ])
    assert [t["prompt"] for t in turns] == ["."]


def test_parse_turns_keeps_quoted_command_tag_in_real_prompt():
    turns = parse_turns([_user("이 태그 <command-name>/x</command-name> 왜 생겨?")])
    assert len(turns) == 1 and "왜 생겨" in turns[0]["prompt"]


def test_session_start_recovers_unmoved_pending():
    root = _project()
    _write_log(root, "2026-11-09", CKPT)
    pending = root / ".leneu-session" / ".pending-checkpoint.md"
    pending.write_text("### 다음 액션\n미이동표식\n")
    when = datetime(2026, 11, 9, 14, 40, 30)
    os.utime(pending, (when.timestamp(), when.timestamp()))
    out = _capture(on_session_start, {"cwd": str(root), "source": "clear"})
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "미이동표식" in ctx and "체크포인트 본문표식" not in ctx
    assert not pending.exists()
    text = _log_text(root)
    assert "## 2026-11-09 14:40 checkpoint" in text and "None" not in text


def test_bad_log_header_is_skipped():
    root = _project()
    _write_log(root, "2026-11-09", CKPT + "\n## 2026-13-45 10:00 turn\n깨진헤더\n")
    assert "체크포인트 본문표식" in build_context(root, "clear", NOW)


def test_session_start_reports_failure_immediately():
    root = _project()
    log_error(root, ValueError("예전오류"))
    old, globals()["build_context"] = build_context, lambda *a, **k: 1 / 0
    try:
        out = _capture(on_session_start, {"cwd": str(root), "source": "clear"})
    finally:
        globals()["build_context"] = old
    assert "2" in out["systemMessage"] and "ZeroDivisionError" in out["systemMessage"]


def test_build_context_long_checkpoint_keeps_next_action():
    root = _project()
    body = "앞머리표식 " + "가" * 9000 + "\n### 다음 액션\n꼬리표식\n"
    _write_log(root, "2026-11-09", CKPT.replace("### 다음 액션\n체크포인트 본문표식\n", body) + TURN)
    c = build_context(root, "clear", NOW)
    assert "앞머리표식" in c and "꼬리표식" in c and "중략" in c and "이후 턴표식" in c
    assert len(c) <= 8000 + 1000
    assert "6000자" in checkpoint_reason(root, False)
    # 요약은 미해결을 결론처럼 바꾸기 쉽다 (CompAct-Bench). 2026-12-02 비교에서 '추정:'이 일관되게 붙었다
    assert "'추정:'" in checkpoint_reason(root, False)


def test_render_turn_keeps_end_of_reply():
    out = render_turn({"prompt": "p", "reply": "서두 " * 400 + "최종결과", "tools": [], "files": []}, NOW)
    res = next(l for l in out.splitlines() if l.startswith("**결과:**"))
    assert res.endswith("최종결과") and len(res) <= 610


# ---- 백그라운드 작업 대기

def _task(kind="subagent", status="running"):
    """Stop 입력 background_tasks의 항목 (2026-12-02 실측: id, type, status, description, agent_type)."""
    return {"id": "a1", "type": kind, "status": status, "description": "d", "agent_type": "general-purpose"}


def _notify(tid, status="completed"):
    prompt = f"<task-notification>\n<task-id>x</task-id>\n<tool-use-id>{tid}</tool-use-id>\n<status>{status}</status>\n</task-notification>"
    return {"type": "attachment", "uuid": "N" + tid, "attachment": {"type": "queued_command", "prompt": prompt}}


def test_waits_only_for_agents_not_shells():
    assert waiting_on([_task()]) and waiting_on([_task("workflow")])
    assert not waiting_on([_task("shell"), _task("monitor")])  # 개발 서버처럼 끝나지 않는 명령은 기다리지 않는다
    assert not waiting_on([_task(status="completed")]) and not waiting_on([]) and not waiting_on(None)


def test_stop_defers_checkpoint_until_background_tasks_finish():
    root = _project()
    _stop(root, 250000)
    assert _stop(root, 350000, tasks=[_task()]) is None  # 서브에이전트가 도는 중
    assert "recommended" not in load_state(root)["s1"]
    ctx = _stop(root, 351000, tasks=[])["hookSpecificOutput"]["additionalContext"]
    assert "/clear" in ctx


def test_stop_stops_waiting_for_tasks_that_never_report():
    root = _project()
    _stop(root, 47000)
    _stop(root, 200000, tasks=[_task()])
    outs = [_stop(root, 200000 + i, tasks=[_task()]) for i in range(MAX_DEFER)]
    assert outs[-1] is not None and all(o is None for o in outs[:-1])


def test_checkpoint_reason_asks_for_subagent_results():
    assert "서브에이전트 결과" in checkpoint_reason(_project(), False)


# ---- 턴 도중 입력

def _queued(text):
    return {"type": "attachment", "uuid": "q" + text[:6], "attachment": {"type": "queued_command", "prompt": text}}


def test_parse_turns_records_prompts_typed_mid_turn():
    turns = parse_turns([_user("첫 요청"), _assistant("작업 중"), _queued("이것도 같이 해줘"),
                         _notify("t1"), _assistant("둘 다 함")])
    assert [t["prompt"] for t in turns] == ["첫 요청", "이것도 같이 해줘"]
    assert turns[1]["reply"] == "둘 다 함"


def test_stop_records_prompt_typed_during_checkpoint():
    root = _project()
    _stop(root, 47000, prompt="앞요청")
    t = root / "t-s1.jsonl"
    with t.open("a") as f:
        f.write(json.dumps(dict(_queued("체크포인트중입력"), uuid="q1")) + "\n")
        f.write(json.dumps(dict(_assistant("체크포인트 저장", usage=USAGE), uuid="a9")) + "\n")
    _capture(on_stop, {"cwd": str(root), "session_id": "s1", "transcript_path": str(t), "stop_hook_active": True})
    _stop(root, 47000, prompt="뒷요청")
    text = _log_text(root)
    assert text.count("체크포인트중입력") == 1 and text.count("앞요청") == 1


# ---- 로그 정리

def test_session_start_deletes_logs_older_than_keep_days():
    root = _project()
    for d in ["2026-08-01", "2026-10-20", "2026-11-09"]:
        _write_log(root, d, TURN)
    _capture(on_session_start, {"cwd": str(root), "source": "startup"})
    assert len(_log_files(root)) == 3  # 기본은 지우지 않는다
    (root / ".leneu-session" / "config.json").write_text('{"keep_log_days": 30}')
    assert load_config(root)["keep_log_days"] == 30
    prune_logs(root, load_config(root), NOW)
    assert [p.stem for p in _log_files(root)] == ["2026-10-20", "2026-11-09"]


# ---- 작은 결함

def _fake_home(fn):
    home = Path(tempfile.mkdtemp(prefix="home")).resolve()  # 이름을 직접 지으면 여러 시험이 함께 돌 때 드물게 겹친다
    old = os.environ["HOME"]
    os.environ["HOME"] = str(home)
    try:
        return fn(home)
    finally:
        os.environ["HOME"] = old


def test_handoff_and_init_never_enable_home():
    def run(home):
        out = cli_handoff_path(str(home), datetime(2026, 11, 20))
        assert not (home / ".leneu-session").exists() and "홈" in out
        (home / ".leneu-session").mkdir()  # 예전 버전이 만들어 둔 폴더
        assert find_root(str(home)) is None  # 꺼짐 표시가 없어도 홈은 기록하지 않는다
        (home / ".leneu-session" / "disabled").touch()
        (home / "proj").mkdir()
        assert "홈" in cli_init(str(home)) and "홈" in cli_brief_path(str(home))
        cli_init(str(home / "proj"))  # 홈이 아니라 그 폴더에서 켜진다
        assert (home / ".leneu-session" / "disabled").exists() and find_root(str(home / "proj")) == home / "proj"
    _fake_home(run)


def test_brief_path_points_to_project_root_from_subfolder():
    d = Path(tempfile.mkdtemp()).resolve()
    (d / ".git").mkdir()
    (d / "src" / "deep").mkdir(parents=True)
    assert cli_brief_path(str(d / "src" / "deep")) == str(d / ".leneu-session" / "project-brief.md")
    assert (d / ".leneu-session" / "disabled").exists() and not (d / "src" / ".leneu-session").exists()


def test_consume_pending_keeps_code_blocks():
    root = _project()
    pending = root / ".leneu-session" / ".pending-checkpoint.md"
    pending.write_text("## 제목\n```bash\n# 설치\n## 2026-11-09 10:00 turn\n```\n# 밖\n")
    consume_pending(root, 1, "s", "t", datetime(2026, 11, 9))
    body = _log_text(root).split("**원본:** t\n")[1]
    assert "### 제목" in body and "\n# 설치\n" in body and "### 밖" in body
    assert len(list(_sections(_log_text(root)))) == 1  # 코드 블록 속 가짜 헤더는 절을 만들지 않는다


# ---- 같은 폴더의 동시 세션

def _two_terminals(root):
    _write_log(root, "2026-11-09", (
        "\n## 2026-11-09 14:10 checkpoint tokens=1 session=aaaa1111\n### 다음 액션\nA작업표식\n"
        "\n## 2026-11-09 14:20 checkpoint tokens=1 session=bbbb2222\n### 다음 액션\nB작업표식\n"
        "\n## 2026-11-09 14:30 turn session=aaaa1111\n**요청:** A턴표식\n"
        "\n## 2026-11-09 14:31 turn session=bbbb2222\n**요청:** B턴표식\n"
        "\n## 2026-11-09 14:32 turn\n**요청:** 옛형식턴표식\n"
    ))


def test_clear_restores_the_closing_sessions_own_record():
    root = _project()
    _two_terminals(root)
    _capture(on_session_end, {"cwd": str(root), "session_id": "aaaa1111-xxxx", "reason": "clear"})
    out = _capture(on_session_start, {"cwd": str(root), "source": "clear", "session_id": "new"})
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "A작업표식" in ctx and "A턴표식" in ctx and "옛형식턴표식" in ctx
    assert "B작업표식" not in ctx and "B턴표식" not in ctx
    assert not (root / ".leneu-session" / ".cleared").exists()  # 한 번만 쓴다


def test_clear_falls_back_to_latest_when_session_left_no_checkpoint():
    root = _project()
    _two_terminals(root)
    _capture(on_session_end, {"cwd": str(root), "session_id": "cccc3333", "reason": "clear"})
    ctx = _capture(on_session_start, {"cwd": str(root), "source": "clear"})["hookSpecificOutput"]["additionalContext"]
    assert "B작업표식" in ctx


def test_clear_follows_the_chain_of_sessions_in_one_terminal():
    """A → /clear → B(체크포인트 없이 짧게 씀) → /clear. 다른 터미널(B가 아닌 bbbb2222)의 더 새 기록이 아니라 A의 것을 잇는다."""
    root = _project()
    _two_terminals(root)
    _capture(on_session_end, {"cwd": str(root), "session_id": "aaaa1111-x", "reason": "clear"})
    _capture(on_session_start, {"cwd": str(root), "source": "clear", "session_id": "dddd4444-x"})
    with (root / ".leneu-session" / "logs" / "2026-11-09.md").open("a") as f:
        f.write("\n## 2026-11-09 14:40 turn session=dddd4444\n**요청:** D턴표식\n")
    _capture(on_session_end, {"cwd": str(root), "session_id": "dddd4444-x", "reason": "clear"})
    out = _capture(on_session_start, {"cwd": str(root), "source": "clear", "session_id": "eeee5555-x"})
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "A작업표식" in ctx and "A턴표식" in ctx and "D턴표식" in ctx
    assert "B작업표식" not in ctx and "B턴표식" not in ctx


def test_restore_ignores_other_terminals_handoff():
    root = _project()
    _two_terminals(root)
    mine = Path(cli_handoff_path(str(root), datetime(2026, 11, 9, 14, 50), "aaaa1111-x").splitlines()[0])
    other = Path(cli_handoff_path(str(root), datetime(2026, 11, 9, 14, 55), "bbbb2222-x").splitlines()[0])
    assert mine.name == "handoff-20261109-1450-aaaa1111.md" and is_allowed_write(root, str(mine))
    _handoff(root, mine.name, "내handoff표식", datetime(2026, 11, 9, 14, 50))
    _handoff(root, other.name, "남의handoff표식", datetime(2026, 11, 9, 14, 55))
    _capture(on_session_end, {"cwd": str(root), "session_id": "aaaa1111-x", "reason": "clear"})
    ctx = _capture(on_session_start, {"cwd": str(root), "source": "clear"})["hookSpecificOutput"]["additionalContext"]
    assert "내handoff표식" in ctx and "남의handoff표식" not in ctx
    assert cli_handoff_path(str(root), NOW, None).splitlines()[0].endswith("-1500.md")  # 세션을 모르면 예전 이름


def test_startup_lists_other_terminals_recent_work():
    root = _project()
    _two_terminals(root)
    ctx = build_context(root, "startup", datetime(2026, 11, 9, 15, 0))
    assert "B작업표식" in ctx  # 가장 새 기록은 그대로 넣고
    assert "다른 터미널" in ctx and "session=aaaa1111" in ctx and "A작업표식" in ctx  # 다른 줄기는 한 줄로 알린다
    assert "어느 작업" in ctx
    assert "B턴표식" in ctx and "A턴표식" not in ctx  # 이어 붙이는 턴은 고른 기록의 줄기 것만
    old = build_context(root, "startup", datetime(2026, 11, 11, 15, 0))
    assert "다른 터미널" not in old  # 하루 넘은 것은 알리지 않는다


def test_startup_context_stays_under_hook_cap_with_many_terminals():
    """additionalContext가 10,000자를 넘으면 파일로 빠지고 앞 2,000자만 전달된다 (2026-12-02 실측).
    다른 터미널이 많고 체크포인트·턴이 길어도 다음 액션까지 전부 들어가야 한다."""
    root = _project()
    others = "".join(f"\n## 2026-11-09 14:{i:02d} checkpoint tokens=1 session=o{i:07d}\n### 다음 액션\n"
                     f"{'다른작업 ' * 30}\n" for i in range(20))
    body = "앞머리 " + "가" * 9000 + "\n### 다음 액션\n꼬리표식\n"
    mine = CKPT.replace("14:15", "14:50").replace("### 다음 액션\n체크포인트 본문표식\n", body)
    turns = "".join(f"\n## 2026-11-09 14:5{i} turn session=s\n**요청:** {'턴 ' * 400}\n" for i in range(5, 10))
    _write_log(root, "2026-11-09", others + mine + turns)
    ctx = build_context(root, "startup", datetime(2026, 11, 9, 15, 0))
    assert len(ctx) <= CONTEXT_CAP and "꼬리표식" in ctx and "다른 터미널" in ctx

def test_startup_one_terminal_has_no_other_work_note():
    root = _project()
    _write_log(root, "2026-11-09", CKPT.replace("session=s", "session=aaaa1111")
               + "\n## 2026-11-09 14:40 checkpoint tokens=1 session=dddd4444\n### 다음 액션\n이어서\n")
    state = load_state(root)
    state["dddd4444-x"] = {"from": "aaaa1111-x"}  # /clear로 이어진 같은 터미널
    save_state(root, state)
    assert "다른 터미널" not in build_context(root, "startup", datetime(2026, 11, 9, 15, 0))


def test_checkpoint_written_right_before_clear_is_restored():
    """체크포인트를 쓰자마자 /clear 하면 다음 Stop이 없다. 세션이 끝날 때 그 세션 이름으로 옮긴다."""
    root = _project()
    _two_terminals(root)
    (root / ".leneu-session" / ".pending-checkpoint.md").write_text("### 다음 액션\n막쓴표식\n")
    _capture(on_session_end, {"cwd": str(root), "session_id": "aaaa1111-x", "reason": "clear"})
    assert "checkpoint tokens=? session=aaaa1111" in _log_text(root)
    ctx = _capture(on_session_start, {"cwd": str(root), "source": "clear"})["hookSpecificOutput"]["additionalContext"]
    assert "막쓴표식" in ctx and "B작업표식" not in ctx


def test_checkpoint_of_unknown_session_is_not_filtered_out():
    """비정상 종료로 주인을 모르는 체크포인트(session=?)는 어느 터미널에서도 놓치지 않는다."""
    root = _project()
    _two_terminals(root)
    with (root / ".leneu-session" / "logs" / "2026-11-09.md").open("a") as f:
        f.write("\n## 2026-11-09 14:50 checkpoint tokens=? session=?\n### 다음 액션\n주인모름표식\n")
    _capture(on_session_end, {"cwd": str(root), "session_id": "aaaa1111-x", "reason": "clear"})
    ctx = _capture(on_session_start, {"cwd": str(root), "source": "clear"})["hookSpecificOutput"]["additionalContext"]
    assert "주인모름표식" in ctx


def test_two_terminals_never_take_each_others_checkpoint():
    root = _project()
    r = checkpoint_reason(root, False, "aaaa1111-x")
    mine = root / ".leneu-session" / ".pending-checkpoint-aaaa1111.md"
    assert str(mine) in r and is_allowed_write(root, str(mine))
    assert not is_allowed_write(root, str(root / ".leneu-session" / ".pending-checkpoint-x/y.md"))
    mine.write_text("### 다음 액션\nA가쓴표식\n")
    _stop(root, 47000, sid="bbbb2222-x")  # 다른 터미널의 턴이 먼저 끝나도
    assert mine.exists() and "A가쓴표식" not in _log_text(root)
    _stop(root, 47000, sid="aaaa1111-x")
    assert "session=aaaa1111\n" in _log_text(root) and "A가쓴표식" in _log_text(root)


def test_crash_leftover_keeps_its_owner_from_file_name():
    root = _project()
    (root / ".leneu-session" / ".pending-checkpoint-cccc3333.md").write_text("### 다음 액션\n남은표식\n")
    _capture(on_session_start, {"cwd": str(root), "source": "startup"})
    assert "session=cccc3333" in _log_text(root) and "남은표식" in _log_text(root)


def test_turn_header_carries_session():
    out = render_turn({"prompt": "p", "reply": "", "tools": [], "files": []}, NOW, session="6f74a221-d734")
    assert "## 2026-11-09 15:00 turn session=6f74a221\n" in out
    root = _project()
    _stop(root, 47000, sid="6f74a221-zz", prompt="태그확인")
    assert "turn session=6f74a221" in _log_text(root)


# ---- Orca 봇

def _bot(fn, entrypoint="orca"):
    """가짜 홈 아래 봇 폴더(~/.orca/bots/b)를 켜고 Orca 진입점으로 fn(root)를 돌린다."""
    def run(home):
        root = home / ".orca" / "bots" / "b"
        (root / ".leneu-session" / "logs").mkdir(parents=True)
        return _with_entrypoint(entrypoint, lambda: fn(root.resolve()))
    return _fake_home(run)


def _titled(root, sid, title):
    _append(root / f"t-{sid}.jsonl", {"type": "custom-title", "customTitle": title, "sessionId": sid})


def _new_chat(root, sid, command='"${ORCA_CLI_COMMAND:-orca}" bot new-chat 2>&1 | tail -3'):
    return _capture(on_pre_tool_use, {"cwd": str(root), "session_id": sid, "tool_name": "Bash",
                                      "transcript_path": str(root / f"t-{sid}.jsonl"), "tool_input": {"command": command}})


def test_bot_mode_only_for_orca_in_bot_folder():
    def run(root):
        assert is_orca_bot(root)
        assert not _with_entrypoint("cli", lambda: is_orca_bot(root))
        assert not is_orca_bot(_project())  # Orca 워커가 도는 일반 프로젝트
    _bot(run)


def test_bot_home_chat_checkpoints_and_asks_owner_to_start_fresh():
    def run(root):
        _titled(root, "home1", ORCA_HOME)
        _stop(root, 250000, sid="home1", prompt="홈요청")
        ctx = _stop(root, 350000, sid="home1")["hookSpecificOutput"]["additionalContext"]
        assert "pending-checkpoint-home1" in ctx and "새 대화 시작 추천 (/clear)" in ctx and "new-chat은 직접 실행하지 말고" in ctx
        assert "홈요청" in _log_text(root)
    _bot(run)


def test_bot_thread_and_automation_are_left_alone():
    def run(root):
        for sid, title in (("slack1", "배포 문의 스레드"), ("tidy1", "Tidy-up"), ("untitled", None)):
            if title:
                _titled(root, sid, title)
            assert _stop(root, 250000, sid=sid, prompt="스레드요청") is None
            assert _stop(root, 400000, sid=sid) is None
            on_precompact({"cwd": str(root), "session_id": sid, "trigger": "auto",
                           "transcript_path": str(root / f"t-{sid}.jsonl")})
            on_session_end({"cwd": str(root), "session_id": sid, "transcript_path": str(root / f"t-{sid}.jsonl")})
            assert _new_chat(root, sid) is None
        assert _log_text(root) == "" and load_state(root) == {}
        assert not (root / ".leneu-session" / NEW_CHAT).exists()
    _bot(run)


def _start(root, sid, home, chat=None, **data):
    """봇 폴더에서 Orca가 sid 대화를 시작한다. 가짜 orca CLI는 home을 홈 채팅 id로 알려 준다. chat은 이 대화의 Orca id다."""
    (root / "bot.json").write_text(json.dumps({"id": "b"}))
    (root / "chats.json").write_text(json.dumps({"ok": True, "result": {"chats": [{"id": home, "home": True},
                                                                               {"id": "slack-old", "home": False}]}}))
    cli = root / "fake-orca"
    cli.write_text(f"#!/bin/sh\ncat '{root / 'chats.json'}'\n")
    cli.chmod(0o755)
    return _with_env({"ORCA_CLI_COMMAND": str(cli), "ORCA_AGENT_SESSION_ID": chat or sid}, lambda: _capture(
        on_session_start, {"cwd": str(root), "source": "startup", "session_id": sid,
                           "transcript_path": str(root / f"t-{sid}.jsonl"), **data}))


def _with_env(env, fn):
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        return fn()
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def test_bot_new_chat_resumes_home_without_asking():
    def run(root):
        _titled(root, "home1", ORCA_HOME)
        _stop(root, 47000, sid="home1", prompt="앞요청")
        (root / ".leneu-session" / ".pending-checkpoint-home1.md").write_text("### 다음 액션\n홈다음표식\n")
        _stop(root, 47000, sid="home1")
        _new_chat(root, "home1", "orca bot new-chat --help")
        assert not (root / ".leneu-session" / NEW_CHAT).exists()  # 도움말은 표식이 아니다
        _new_chat(root, "home1")
        # 바로 뒤에 깨어난 스레드나 제목 짓는 대화는 Orca가 홈이 아니라고 하니 표식을 가져가지 않는다
        assert _start(root, "slack2", home="home2") is None and "slack2" not in load_state(root)
        _titled(root, "slack2", "새 스레드")
        assert _stop(root, 400000, sid="slack2", prompt="스레드요청") is None and "스레드요청" not in _log_text(root)
        out = _start(root, "home2", home="home2")
        ctx = out["hookSpecificOutput"]["additionalContext"]
        assert "홈다음표식" in ctx and "바로 이어서" in ctx and "물어" not in ctx and "다른 터미널" not in ctx
        assert load_state(root)["home2"] == {"from": "home1", "home": True, "orca": "home2"}
        assert _start(root, "home3", home="home3") is None  # 표식은 한 번만 쓴다
    _bot(run)


def _home_before_clear(root, sid="home1", chat="orca-home", text="홈다음표식"):
    """홈 채팅이 체크포인트와 그 뒤의 턴을 남기고 /clear된다. Orca는 SessionEnd를 reason=other로 끝낸다."""
    def run():
        _titled(root, sid, ORCA_HOME)
        (root / ".leneu-session" / f".pending-checkpoint-{sid[:8]}.md").write_text(f"### 다음 액션\n{text}\n")
        _stop(root, 47000, sid=sid, prompt="앞요청")
        _stop(root, 48000, sid=sid, prompt=f"{text}뒤의턴")
        _capture(on_session_end, {"cwd": str(root), "session_id": sid, "reason": "other",
                                  "transcript_path": str(root / f"t-{sid}.jsonl")})
    _with_env({"ORCA_AGENT_SESSION_ID": chat}, run)


def test_bot_home_clear_resumes_without_asking():
    def run(root):
        _home_before_clear(root)
        assert not (root / ".leneu-session" / ".cleared").exists()
        # 이름이 오지 않아 Orca에 묻는 경우
        ctx = _start(root, "home2", home="orca-home", chat="orca-home")["hookSpecificOutput"]["additionalContext"]
        assert "홈다음표식" in ctx and "홈다음표식뒤의턴" in ctx and "바로 이어서" in ctx and "물어" not in ctx
        assert load_state(root)["home2"] == {"from": "home1", "home": True, "orca": "orca-home"}
        # 다시 /clear: 방금 닫힌 세션부터 거슬러 잇는다. 이번에는 이름이 온다
        _home_before_clear(root, "home2", text="둘째표식")
        ctx = _start(root, "home3", home="?", chat="orca-home", session_title=ORCA_HOME)["hookSpecificOutput"]["additionalContext"]
        assert "둘째표식" in ctx and "둘째표식뒤의턴" in ctx and load_state(root)["home3"]["from"] == "home2"
    _bot(run)


def test_bot_clear_outside_home_injects_nothing():
    def run(root):
        _home_before_clear(root)
        # 스레드의 /clear, 같은 순간에 시작한 스레드: Orca id가 홈과 다르다
        assert _start(root, "slack2", home="orca-home", chat="orca-slack") is None
        assert _start(root, "slack3", home="orca-home", chat="orca-slack", session_title="배포 스레드") is None
        # 다른 새 홈 채팅: /clear도 new-chat도 아니다
        assert _start(root, "home9", home="orca-new", chat="orca-new", session_title=ORCA_HOME) is None
        # 이어서 열린 같은 대화(resume)에는 이미 내용이 있다
        assert _start(root, "home1", home="orca-home", chat="orca-home", source="resume") is None
        assert set(load_state(root)) == {"home1"}
    _bot(run)


def test_bot_clear_injects_nothing_when_home_is_not_confirmed():
    def run(root):
        _home_before_clear(root)
        assert _start(root, "x", home="orca-new", chat="orca-home") is None  # 새 홈 채팅에 자리를 내준 예전 홈
        assert _start(root, "x", home="orca-home", chat="orca-home", session_title="배포 스레드") is None  # 이름이 바뀌었다
        (root / "chats.json").write_text("")
        broken = {"ORCA_CLI_COMMAND": str(root / "없는-orca"), "ORCA_AGENT_SESSION_ID": "orca-home"}
        assert _with_env(broken, lambda: _capture(on_session_start, {"cwd": str(root), "source": "startup", "session_id": "x"})) is None
        assert set(load_state(root)) == {"home1"}
        # 홈이 아니게 된 채팅은 Orca id도 잊는다
        _titled(root, "home1", "배포 스레드")
        _with_env({"ORCA_AGENT_SESSION_ID": "orca-home"}, lambda: _stop(root, 49000, sid="home1"))
        assert not {"home", "orca"} & set(load_state(root)["home1"])
    _bot(run)


def test_bot_clear_after_failed_new_chat_uses_the_newest_session_once():
    def run(root):
        _home_before_clear(root)
        marker = root / ".leneu-session" / NEW_CHAT
        marker.write_text("home0")  # new-chat이 실패해 남은 표식
        ctx = _start(root, "home2", home="orca-home", chat="orca-home")["hookSpecificOutput"]["additionalContext"]
        assert "홈다음표식" in ctx and load_state(root)["home2"]["from"] == "home1" and not marker.exists()
    _bot(run)


def test_bot_startup_fails_closed_when_orca_cannot_answer():
    def run(root):
        _write_log(root, "2026-11-09", CKPT)
        marker = root / ".leneu-session" / NEW_CHAT
        marker.write_text("home1")
        (root / "chats.json").write_text("")
        old = os.environ.get("ORCA_CLI_COMMAND")
        os.environ["ORCA_CLI_COMMAND"] = str(root / "없는-orca")
        try:
            assert _capture(on_session_start, {"cwd": str(root), "source": "startup", "session_id": "x"}) is None
        finally:
            os.environ.pop("ORCA_CLI_COMMAND") if old is None else os.environ.__setitem__("ORCA_CLI_COMMAND", old)
        assert marker.exists()  # 진짜 홈 채팅 몫으로 남긴다
    _bot(run)


def test_bot_startup_without_new_chat_and_stale_marker_inject_nothing():
    def run(root):
        _write_log(root, "2026-11-09", CKPT)
        assert _start(root, "x", home="x") is None
        marker = root / ".leneu-session" / NEW_CHAT
        marker.write_text("home1")
        old = time.time() - NEW_CHAT_WINDOW - 5
        os.utime(marker, (old, old))
        assert _start(root, "x", home="x") is None and not marker.exists()
    _bot(run)


def test_bot_new_home_chat_starting_minutes_later_still_resumes():
    """새 홈 채팅은 new-chat 직후가 아니라 첫 메시지가 올 때 시작한다 (실측 3분 14초 뒤)."""
    def run(root):
        _write_log(root, "2026-11-09", CKPT.replace("session=s", "session=home1"))
        marker = root / ".leneu-session" / NEW_CHAT
        marker.write_text("home1")
        old = time.time() - 600
        os.utime(marker, (old, old))
        out = _start(root, "home2", home="home2")
        assert "체크포인트 본문표식" in out["hookSpecificOutput"]["additionalContext"] and not marker.exists()
    _bot(run)


def test_bot_compact_restores_home_only():
    def run(root):
        _titled(root, "home1", ORCA_HOME)
        _stop(root, 47000, sid="home1")
        _write_log(root, "2026-11-09", CKPT.replace("session=s", "session=home1"))
        ctx = _capture(on_session_start, {"cwd": str(root), "source": "compact", "session_id": "home1"})
        assert "체크포인트 본문표식" in ctx["hookSpecificOutput"]["additionalContext"]
        assert _capture(on_session_start, {"cwd": str(root), "source": "compact", "session_id": "slack1"}) is None
    _bot(run)



def test_bot_home_is_remembered_without_rereading_title():
    def run(root):
        _titled(root, "home1", ORCA_HOME)
        _stop(root, 47000, sid="home1", prompt="첫요청")
        (root / "t-home1.jsonl").write_text("")  # 제목이 안 보여도 한 번 홈이면 홈이다
        _stop(root, 47000, sid="home1", prompt="둘째요청")
        assert "둘째요청" in _log_text(root) and load_state(root)["home1"]["home"]
    _bot(run)


def test_bot_fork_home_is_recognised_by_its_last_title():
    def run(root):
        # Orca fork: 원래 대화가 수백 줄 복사된 뒤 "Home (fork)", 이어서 "Home"이 붙는다 (bot-11 실제 기록 모양)
        for i in range(400):
            _append(root / "t-fork1.jsonl", dict(_user("x" * 300), uuid=f"old{i}"))
        _titled(root, "fork1", "Home (fork)")
        _titled(root, "fork1", ORCA_HOME)
        assert _title(str(root / "t-fork1.jsonl")) == ORCA_HOME
        _stop(root, 47000, sid="fork1", prompt="포크요청")
        assert "포크요청" in _log_text(root) and load_state(root)["fork1"]["home"]
    _bot(run)


def test_bot_home_renamed_away_is_no_longer_home():
    def run(root):
        _titled(root, "home1", ORCA_HOME)
        _stop(root, 47000, sid="home1", prompt="첫요청")
        _titled(root, "home1", "배포 스레드")
        assert _stop(root, 400000, sid="home1", prompt="이름바뀐요청") is None
        assert "이름바뀐요청" not in _log_text(root) and "home" not in load_state(root)["home1"]
    _bot(run)


def test_init_in_bot_folder_explains_bot_mode():
    def run(home):
        bot = home / ".orca" / "bots" / "b"
        bot.mkdir(parents=True)
        assert BOT_INIT_NOTE in cli_init(str(bot))
        assert BOT_INIT_NOTE in cli_init(str(bot))  # 이미 켜져 있어도 알려 준다
        assert BOT_INIT_NOTE not in cli_init(str(_project()))
    _fake_home(run)


def test_hooks_json_runs_bash_hook_only_for_new_chat():
    """모든 Bash 호출마다 python을 띄우지 않는다. if 조건은 Claude Code 2.1.334에서 실측했다."""
    hooks = json.loads((Path(__file__).resolve().parent.parent / "hooks" / "hooks.json").read_text())["hooks"]
    by_matcher = {h["matcher"]: h["hooks"] for h in hooks["PreToolUse"]}
    assert set(by_matcher) == {"Write", "Bash"} and "if" not in by_matcher["Write"][0]
    assert by_matcher["Bash"][0]["if"] == "Bash(*bot new-chat*)"


# ---- 0.5.4: 압축 뒤 복구

def _compacted(root, sid, *entries):
    """entries가 담긴 대화가 압축된 직후의 SessionStart. 넣은 글을 돌려준다(없으면 빈 글)."""
    t = root / f"t-{sid}.jsonl"
    _append(t, *entries)
    out = _capture(on_session_start, {"cwd": str(root), "source": "compact", "session_id": sid, "transcript_path": str(t)})
    return out["hookSpecificOutput"]["additionalContext"] if out else ""


def test_compact_never_takes_another_terminals_record():
    root = _project()
    _two_terminals(root)
    assert _compacted(root, "cccc3333-x", _user("내요청")) == ""
    ctx = _compacted(root, "aaaa1111-x", _user("내요청"))
    assert "A작업표식" in ctx and "B작업표식" not in ctx and "다른 채팅" not in ctx


def test_compact_with_only_a_handoff_ignores_newer_checkpoint_of_others():
    root = _project()
    _two_terminals(root)
    _handoff(root, "handoff-20261109-1400-cccc3333.md", "C인계표식", datetime(2026, 11, 9, 14, 0))
    ctx = _compacted(root, "cccc3333-x", _user("내요청"))
    assert "C인계표식" in ctx and "B작업표식" not in ctx and "A작업표식" not in ctx


def test_compact_in_forked_chat_uses_the_original_chats_record_and_says_so():
    root = _project()
    _two_terminals(root)  # 더 새 기록은 bbbb2222의 것이다
    copied = dict(_user("복사된요청"), forkedFrom={"sessionId": "aaaa1111-x", "messageUuid": "m"})
    ctx = _compacted(root, "ffff6666-x", copied)
    assert "A작업표식" in ctx and "B작업표식" not in ctx and "다른 채팅 기록일 수 있" in ctx


def test_compact_in_forked_chat_of_unknown_origin_labels_the_record():
    root = _project()
    _two_terminals(root)
    ctx = _compacted(root, "ffff6666-x", _user("요청"), {"type": "custom-title", "customTitle": "Home (fork)"})
    assert "B작업표식" in ctx and "다른 채팅 기록일 수 있" in ctx


def test_compact_of_a_subagent_does_not_get_the_main_chats_record():
    root = _project()
    _two_terminals(root)
    data = {"cwd": str(root), "source": "compact", "session_id": "aaaa1111-x"}
    assert _capture(on_session_start, data) and _capture(on_session_start, dict(data, agent_id="sub1")) is None


# ---- 0.5.4: 늘어난 부분만 읽기

def _reads(fn):
    """fn이 도는 동안 대화 기록을 읽기 시작한 위치들."""
    starts, real = [], _read_from
    globals()["_read_from"] = lambda path, start: starts.append(start) or real(path, start)
    try:
        fn()
    finally:
        globals()["_read_from"] = real
    return starts


def test_stop_reads_only_what_was_added():
    root = _project()
    _stop(root, 47000, prompt="첫째")
    pos = load_state(root)["s1"]["pos"]
    assert pos > 0
    assert _reads(lambda: _stop(root, 48000, prompt="둘째")) == [pos]
    text = _log_text(root)
    assert text.count("첫째") == 1 and text.count("둘째") == 1 and load_state(root)["s1"]["pos"] > pos


def test_waiting_for_the_last_reply_does_not_reread_the_transcript():
    root = _project()
    _stop(root, 47000, prompt="첫째")
    t = root / "t-s1.jsonl"
    late = json.dumps(dict(_assistant("늦은 답", usage=USAGE), uuid="z2"), ensure_ascii=False).encode() + b"\n"
    _append(t, dict(_user("둘째"), uuid="z1"))

    def write_in_pieces():  # 한 줄이 두 번에 나뉘어 쓰여도, 한글 중간에서 끊겨도 잃지 않는다
        cut = late.index("늦".encode()) + 1
        with t.open("ab") as f:
            f.write(late[:cut])
            f.flush()
            time.sleep(0.15)
            f.write(late[cut:])

    threading.Timer(0.15, write_in_pieces).start()
    starts = _reads(lambda: _capture(on_stop, {"cwd": str(root), "session_id": "s1", "transcript_path": str(t),
                                               "last_assistant_message": "늦은 답"}))
    assert len(starts) > 2 and starts == sorted(starts) and starts[0] > 0 and starts[1] > starts[0], starts
    assert _log_text(root).count("**결과:** 늦은 답") == 1 and load_state(root)["s1"]["cursor"] == "z2"


def test_stop_falls_back_to_full_read_when_position_is_wrong():
    for spoil in (lambda s: s.update(pos=7), lambda s: s.update(pos=10**9), lambda s: s.update(pos="x"), lambda s: s.pop("pos")):
        root = _project()
        for prompt in ("첫째", "둘째"):
            _stop(root, 47000, prompt=prompt)
        sess = load_state(root)["s1"]
        spoil(sess)
        save_state(root, {"s1": sess})
        _stop(root, 48000, prompt="셋째")
        text = _log_text(root)
        assert all(text.count(p) == 1 for p in ("첫째", "둘째", "셋째")), text


def test_stop_survives_a_transcript_that_got_shorter():
    root = _project()
    for prompt in ("첫째", "둘째"):
        _stop(root, 47000, prompt=prompt)
    (root / "t-s1.jsonl").write_text("")
    _stop(root, 48000, prompt="새로")
    text = _log_text(root)
    assert text.count("첫째") == 1 and text.count("새로") == 1


def test_tokens_are_remembered_when_nothing_new_has_usage():
    root = _project()
    _stop(root, 47000)
    (root / ".leneu-session" / ".pending-checkpoint-s1.md").write_text("### 다음 액션\n일\n")
    t = root / "t-s1.jsonl"
    _append(t, {"type": "system", "uuid": "sys1"})
    _capture(on_stop, {"cwd": str(root), "session_id": "s1", "transcript_path": str(t)})
    (root / ".leneu-session" / ".pending-checkpoint-s1.md").write_text("### 다음 액션\n일\n")
    on_session_end({"cwd": str(root), "session_id": "s1", "transcript_path": str(t)})
    assert _log_text(root).count("checkpoint tokens=47000 session=s1") == 2


def test_clear_mark_is_written_before_anything_slow():
    """SessionEnd는 1.5초 뒤 취소된다(플러그인 timeout으로 못 늘린다. 2026-12-22 실측). 이어받을 표시가 먼저다."""
    root = _project()
    old, globals()["_read_from"] = _read_from, lambda *a: (_ for _ in ()).throw(MemoryError("취소됨"))
    try:
        on_session_end({"cwd": str(root), "session_id": "s1", "transcript_path": __file__, "reason": "clear"})
        assert False, "읽기 실패는 main까지 올라가야 한다"
    except MemoryError:
        pass
    finally:
        globals()["_read_from"] = old
    assert (root / ".leneu-session" / ".cleared").read_text() == "s1"


# ---- 0.5.4: 상태 유실

def test_stop_keeps_what_other_sessions_saved_meanwhile():
    root = _project()
    _stop(root, 47000)
    real = load_settled

    def slow(*a, **kw):  # 답을 기다리는 사이 다른 터미널의 Stop이 끝난다
        save_state(root, {"other": {"last_ckpt": 5}})
        return real(*a, **kw)
    globals()["load_settled"] = slow
    try:
        _stop(root, 48000)
    finally:
        globals()["load_settled"] = real
    state = load_state(root)
    assert state["other"] == {"last_ckpt": 5} and state["s1"]["tokens"] == 48000


def test_save_state_gives_up_quickly_when_locked_and_keeps_others():
    if fcntl is None:
        return
    root = _project()
    save_state(root, {"other": {"last_ckpt": 5}})
    fd = os.open(root / DIR, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        start = time.monotonic()
        save_state(root, {"s1": {"last_ckpt": 7}})
        assert time.monotonic() - start < LOCK_WAIT + 0.5
    finally:
        os.close(fd)
    assert load_state(root) == {"other": {"last_ckpt": 5}}
    assert "잠금" in (root / DIR / "hook-errors.log").read_text()
    save_state(root, {"s1": {"last_ckpt": 7}})
    assert set(load_state(root)) == {"other", "s1"}


def test_parallel_stops_lose_nothing():
    root = _project()
    procs = []
    for i in range(8):
        t = root / f"p{i}.jsonl"
        _append(t, dict(_user(f"요청{i}"), uuid="u"), dict(_assistant("답", usage=USAGE), uuid="a"))
        p = subprocess.Popen([sys.executable, __file__], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True)
        procs.append((p, json.dumps({"hook_event_name": "Stop", "cwd": str(root), "session_id": f"p{i}", "transcript_path": str(t)})))
    for p, data in procs:
        p.stdin.write(data)
        p.stdin.close()
    for p, _ in procs:
        p.wait()
    assert set(load_state(root)) == {f"p{i}" for i in range(8)}


# ---- 0.5.4: 홈 채팅 이름, 끝난 압축, 안내 문구

def test_bot_new_home_chat_is_recognised_by_session_title_without_orca_cli():
    def run(root):
        _write_log(root, "2026-11-09", CKPT.replace("session=s", "session=home1"))
        marker = root / DIR / NEW_CHAT
        old, globals()["_orca_home_now"] = _orca_home_now, lambda root: called.append(1) or True
        called = []
        try:
            for title, resumes in (("배포 스레드", False), (ORCA_HOME, True)):
                marker.write_text("home1")
                out = _capture(on_session_start, {"cwd": str(root), "source": "startup", "session_id": title,
                                                  "session_title": title})
                assert bool(out) == resumes and marker.exists() != resumes
            assert not called
            marker.write_text("home1")
            assert _capture(on_session_start, {"cwd": str(root), "source": "startup", "session_id": "z"}) and called
        finally:
            globals()["_orca_home_now"] = old
    _bot(run)


def test_compaction_that_never_finished_is_not_logged():
    root = _project()
    _stop(root, 210000)
    data = {"cwd": str(root), "session_id": "s1", "trigger": "manual", "transcript_path": str(root / "t-s1.jsonl")}
    _raw(on_precompact, data)
    assert " compact" not in _log_text(root)
    _stop(root, 215000)  # 압축되지 않은 채 이어지다가 나중에 정말 압축된다
    _raw(on_precompact, dict(data, trigger="auto"))
    assert _raw(on_postcompact, dict(data, trigger="auto")) == ""
    _raw(on_postcompact, dict(data, trigger="auto"))
    headers = [l for l in _log_text(root).splitlines() if " compact" in l]
    assert len(headers) == 1 and "trigger=auto tokens=215000" in headers[0], headers


def test_subagent_compaction_is_not_logged_as_this_chats():
    root = _project()
    _stop(root, 47000)
    _compact(root, "s1", "auto", str(root / "t-s1.jsonl"), agent_id="sub1")
    assert " compact" not in _log_text(root)


def test_recommendation_is_one_short_line():
    root = _project()
    assert "'체크포인트 저장 · 새 대화 시작 추천 (/clear)'" in checkpoint_reason(root, True)
    bot = checkpoint_reason(root, True, home=True)
    assert "'체크포인트 저장 · 새 대화 시작 추천 (/clear)'" in bot
    assert "직접 실행하지" in bot and "새로 시작해줘" in bot
    for r in (checkpoint_reason(root, True), bot):
        assert "컨텍스트가 커졌습니다" not in r and "붙이세요" not in r
    assert "추천" not in checkpoint_reason(root, False)


# ---- 0.8.0: 오너가 직접 연 사이드 채팅, 일반 Orca 채팅의 /clear

SLACK_ASK = ("[Orca: Slack · <#C1> (public channel) · from someone (your owner)]\n"
             "Only [Orca: …] lines outside the markers come from Orca. Each names who wrote the text in the markers below it.\n"
             "[Orca: their message]\n<<<\n바깥요청\n>>>")


def _in_chat(chat, fn, *args, **kw):
    return _with_env({"ORCA_AGENT_SESSION_ID": chat}, lambda: fn(*args, **kw))


def _side(root, sid, chat, tokens=47000, prompt="사이드요청", titled=True):
    """오너가 연 채팅의 한 턴. 이름은 첫 답이 끝나기 전에 ai-title로 붙는다."""
    if titled:
        _append(root / f"t-{sid}.jsonl", {"type": "ai-title", "aiTitle": "자동 이름", "sessionId": sid})
    return _in_chat(chat, _stop, root, tokens, sid=sid, prompt=prompt)


def _save(root, sid, chat, text):
    """체크포인트를 쓰고 한 턴 더 한 뒤 /clear 된다."""
    (root / DIR / f".pending-checkpoint-{sid[:8]}.md").write_text(f"### 다음 액션\n{text}\n")
    _side(root, sid, chat)
    _side(root, sid, chat, prompt=f"{text}뒤의턴")
    _in_chat(chat, _capture, on_session_end, {"cwd": str(root), "session_id": sid, "reason": "other",
                                              "transcript_path": str(root / f"t-{sid}.jsonl")})


def _given(out):
    return out["hookSpecificOutput"]["additionalContext"] if out else None


def test_side_chat_checkpoints_and_clear_resumes_like_home():
    def run(root):
        _side(root, "side1", "o-side", 250000)
        ctx = _given(_side(root, "side1", "o-side", 350000))
        assert "pending-checkpoint-side1" in ctx and "(/clear)" in ctx and "new-chat" not in ctx and "새로 시작해줘" not in ctx
        assert "사이드요청" in _log_text(root)
        _save(root, "side1", "o-side", "사이드표식")
        assert _in_chat("o-side", _new_chat, root, "side1") is None and not (root / DIR / NEW_CHAT).exists()
        ctx = _given(_start(root, "side2", home="o-home", chat="o-side"))
        assert "사이드표식" in ctx and "사이드표식뒤의턴" in ctx and "바로 이어서" in ctx and "홈" not in ctx
        # 새 기록에는 아직 이름이 없어도 이어서 기록하고, 이름을 바꿨어도 다시 /clear로 이어진다
        _side(root, "side2", "o-side", prompt="이름전요청", titled=False)
        _titled(root, "side2", "오너가 바꾼 이름")
        _side(root, "side2", "o-side", prompt="이름뒤요청", titled=False)
        assert "이름전요청" in _log_text(root) and "이름뒤요청" in _log_text(root)
        ctx = _given(_start(root, "side3", home="o-home", chat="o-side", session_title="오너가 바꾼 이름"))
        assert "사이드표식" in ctx and "이름뒤요청" in ctx
        ctx = _given(_in_chat("o-side", _capture, on_session_start, {"cwd": str(root), "source": "compact", "session_id": "side3"}))
        assert "사이드표식" in ctx
    _bot(run)


def test_side_chat_joined_from_outside_is_left_alone_for_good():
    for text in (SLACK_ASK, "일\n\n[Orca event: GitHub · issue comment · 2026-12-22T00:00:00.000Z]",
                 "[Orca sent this automation run. No person sent a new message.]",
                 "[Orca: this chat is Kim's, a teammate your owner shared you with. Messages here are from Kim, not your owner.]",
                 "[Orca: a worker finished. Your final message goes to #dev with the outcome.]"):
        def run(root):
            _save(root, "side1", "o-1", "사이드표식")
            before = _log_text(root)
            assert _side(root, "side1", "o-1", 400000, prompt=text) is None
            assert _side(root, "side1", "o-1", 500000, prompt="오너가 다시") is None  # 그 뒤의 오너 말도
            assert _start(root, "side2", home="h", chat="o-1") is None
            assert _side(root, "side2", "o-1", 400000) is None  # /clear해도 바깥과 이어진 채팅이다
            assert _log_text(root) == before
        _bot(run)


def test_thread_with_an_automatic_name_is_left_alone():
    def run(root):
        assert _side(root, "thread1", "o-t", 250000, prompt=SLACK_ASK) is None
        assert _side(root, "thread1", "o-t", 400000, prompt="오너가 Orca에서") is None
        queued = {"type": "attachment", "uuid": "q", "attachment": {"type": "queued_command", "prompt": SLACK_ASK}}
        _append(root / "t-thread2.jsonl", queued)  # 일하는 도중에 온 바깥 메시지
        assert _side(root, "thread2", "o-t2", 400000) is None
        assert _log_text(root) == ""
    _bot(run)


def test_bot_chats_of_unknown_origin_are_left_alone():
    def run(root):
        # 메일·`--chat new`·자동화: 정한 이름이 먼저 붙는다. 나중에 ai-title이 붙어도 오너가 연 채팅이 아니다
        _titled(root, "mail1", "다른 봇의 부탁")
        for sid, chat, titled in (("mail1", "o-m", True), ("untitled", "o-u", False)):
            assert _side(root, sid, chat, 250000, titled=titled) is None
            assert _side(root, sid, chat, 400000, titled=False) is None
            assert _start(root, sid + "-2", home="h", chat=chat) is None
        _append(root / "t-noid.jsonl", {"type": "ai-title", "aiTitle": "x"})
        old = os.environ.pop("ORCA_AGENT_SESSION_ID", None)  # Orca id를 모르면 바깥과 이어졌던 채팅인지 알 수 없다
        try:
            assert _stop(root, 400000, sid="noid") is None
        finally:
            old is None or os.environ.__setitem__("ORCA_AGENT_SESSION_ID", old)
        assert _log_text(root) == "" and load_state(root) == {}
    _bot(run)


def test_home_and_side_chats_never_get_each_others_records():
    def run(root):
        _write_log(root, "2026-11-09", TURN + "\n## 2026-11-09 14:40 checkpoint tokens=1 session=?\n### 다음 액션\n주인없는표식\n")
        _handoff(root, "handoff-20261109-1400.md", "주인없는인계", datetime(2026, 11, 9, 14, 0))
        _home_before_clear(root, "home1", "o-home", "홈표식")
        _save(root, "sideA", "o-a", "에이표식")
        _side(root, "sideB", "o-b", prompt="비요청")  # 체크포인트를 남긴 적이 없다
        _side(root, "sideC", "o-c", prompt="씨요청")
        given = {sid: _given(_start(root, sid + "2", home="o-home", chat=chat))
                 for sid, chat in (("home1", "o-home"), ("sideA", "o-a"), ("sideB", "o-b"))}
        marks = {"home1": "홈표식", "sideA": "에이표식", "sideB": "비요청"}
        for sid, ctx in given.items():
            for other, mark in {**marks, "?": "주인없는", "sideC": "씨요청", "old": "이후 턴표식"}.items():
                assert (mark in ctx) == (sid == other), (sid, mark)
        # 새로 연 채팅에는 아무것도 넣지 않는다. 압축도 자기 기록이 없으면 넣지 않는다 (복제된 대화 포함)
        assert _start(root, "new1", home="o-home", chat="o-new") is None
        _append(root / "t-sideC.jsonl", {"type": "custom-title", "customTitle": "이름 (fork)"})
        assert _in_chat("o-c", _capture, on_session_start, {"cwd": str(root), "source": "compact", "session_id": "sideC",
                                                            "transcript_path": str(root / "t-sideC.jsonl")}) is None
        # 사이드가 나중에 썼어도 "새로 시작해줘"는 홈의 줄기를 잇는다
        _titled(root, "home12", ORCA_HOME)
        _in_chat("o-home", _new_chat, root, "home12")
        _side(root, "sideA2", "o-a", prompt="에이나중")
        ctx = _given(_start(root, "home3", home="o-home2", chat="o-home2"))
        assert "홈표식" in ctx and "에이" not in ctx and "비요청" not in ctx
    _bot(run)


def test_side_chat_reads_only_what_was_added():
    def run(root):
        _side(root, "side1", "o-1")
        assert all(p > 0 for p in _reads(lambda: _side(root, "side1", "o-1", titled=False)))
    _bot(run)


def test_side_chat_that_becomes_home_is_home():
    def run(root):
        _side(root, "side1", "o-1")
        _titled(root, "side1", ORCA_HOME)
        assert "new-chat" in _given(_side(root, "side1", "o-1", 400000, titled=False))
        sess = load_state(root)["side1"]
        assert sess["home"] and "side" not in sess
    _bot(run)


def test_orca_chat_clear_gets_its_own_record():
    """봇이 아닌 Orca 채팅의 /clear도 startup으로 온다."""
    root = _project()

    def run():
        for sid, chat in (("a1", "o-a"), ("c1", "o-c"), ("b1", "o-b")):  # b1이 폴더의 최신이다
            _in_chat(chat, _stop, root, 47000, sid=sid, prompt=f"{sid}요청")
            if sid != "c1":
                (root / DIR / f".pending-checkpoint-{sid}.md").write_text(f"### 다음 액션\n{sid}표식\n")
                _in_chat(chat, _stop, root, 47000, sid=sid)

        def start(sid, chat, source="startup"):
            return _given(_in_chat(chat, _capture, on_session_start, {"cwd": str(root), "source": source, "session_id": sid}))
        ctx = start("a2", "o-a")
        assert "a1표식" in ctx and not re.search("b1(표식|요청)", ctx) and "다른 터미널" not in ctx and load_state(root)["a2"]["from"] == "a1"
        ctx = start("c2", "o-c")  # 체크포인트가 없으면 자기 턴만
        assert "c1요청" in ctx and not re.search("[ab]1(표식|요청)", ctx)  # 임시 폴더 이름에 a1이 들어가기도 한다
        ctx = start("new1", "o-new")  # 새로 연 채팅은 예전처럼 최신 기록과 다른 작업 목록을 받는다
        assert "b1표식" in ctx and "다른 터미널" in ctx and "from" not in load_state(root)["new1"]
        ctx = _with_entrypoint("cli", lambda: start("term1", "o-a"))  # Orca 안에서 연 터미널은 환경 변수만 물려받는다
        assert "b1표식" in ctx and "from" not in load_state(root)["term1"]
    _with_entrypoint("orca", run)
    _with_entrypoint("cli", lambda: _in_chat("o-a", _stop, root, 47000, sid="term2"))
    assert "orca" not in load_state(root)["term2"]


# ---- 0.8.0: 옮겨 간 폴더, 체크포인트 없는 /clear, 창 크기, 방치 시간

def _hook(event, project, cwd, sid="s1", folder=None, env=None, **data):
    """실제 훅처럼 main()으로 돌린다. cwd는 cd를 따라가고 CLAUDE_PROJECT_DIR은 시작한 폴더에 남는다. folder는 대화 기록이 놓인 폴더다."""
    t = Path(folder or project) / f"t-{sid}.jsonl"
    t.parent.mkdir(parents=True, exist_ok=True)
    out = subprocess.run([sys.executable, __file__], capture_output=True, text=True,
                         env={**os.environ, "CLAUDE_PROJECT_DIR": str(project), **(env or {})},
                         input=json.dumps({"hook_event_name": event, "cwd": str(cwd), "session_id": sid,
                                           "transcript_path": str(t), **data})).stdout
    return json.loads(out) if out else None


def _turn(folder, sid, prompt, tokens=47000):
    _append(Path(folder) / f"t-{sid}.jsonl", dict(_user(prompt), uuid=os.urandom(4).hex()),
            dict(_assistant("답", usage={"input_tokens": tokens}), uuid=os.urandom(4).hex()))


def test_cd_to_another_folder_keeps_recording_and_clear_still_resumes():
    root, away, other = _project(), Path(tempfile.mkdtemp()).resolve(), _project()
    (root / "sub").mkdir()
    _hook("SessionStart", root, root, source="startup")
    for i, cwd in enumerate((root, root / "sub", away, other)):  # 꺼진 폴더로도, 켜진 다른 프로젝트로도 옮겨 간다
        _turn(root, "s1", f"요청{i}", 47000 + i * 100000)
        out = _hook("Stop", root, cwd)
    assert "체크포인트" in _given(out) and str(root / DIR) in _given(out)
    (root / DIR / ".pending-checkpoint-s1.md").write_text("### 다음 액션\n옮긴표식\n")
    _turn(root, "s1", "끊긴요청")  # 옮겨 간 채로 끊고 /clear
    _hook("SessionEnd", root, away, reason="clear")
    assert all(f"요청{i}" in _log_text(root) for i in range(4)) and _log_text(other) == ""
    ctx = _given(_hook("SessionStart", root, root, sid="s2", source="clear"))
    assert "옮긴표식" in ctx and "끊긴요청" in ctx and load_state(root)["s2"]["from"] == "s1"


def test_work_dir_follows_an_entered_worktree_but_not_a_visited_one():
    main, wt = _worktree()
    (wt / "sub").mkdir()
    chats = lambda d: "/x/projects/" + re.sub(r"[^A-Za-z0-9]", "-", str(d)) + "/s.jsonl"
    at = lambda project, *a, **kw: _with_env({"CLAUDE_PROJECT_DIR": str(project)}, lambda: work_dir(*a, **kw))
    assert at(main, str(wt / "sub"), chats(wt)) == str(wt / "sub")  # EnterWorktree
    assert at(main, str(wt / "sub"), chats(main)) == str(main)  # cd만 했다
    assert at("", str(wt), chats(wt)) == str(wt)  # 값을 주지 않는 버전은 예전처럼
    off, on = Path(tempfile.mkdtemp()).resolve(), _project()
    assert at(off, str(on), chats(off)) == str(on)  # 시작한 폴더가 꺼져 있으면 예전처럼 cwd
    assert at(off, str(on), chats(off), init=True) == str(off)  # 켤 때는 옮겨 간 폴더를 켜지 않는다


def test_bot_thread_that_moved_to_a_project_is_still_a_bot_chat():
    def run(root):
        env, project = {"HOME": str(root.parents[2]), "CLAUDE_CODE_ENTRYPOINT": "orca", "ORCA_AGENT_SESSION_ID": "o"}, _project()
        for title, logged in (("배포 스레드", False), (ORCA_HOME, True)):
            _titled(root, title, title)
            for tokens in (250000, 400000):
                _turn(root, title, "옮긴요청", tokens)
                out = _hook("Stop", root, project, sid=title, env=env)
            assert bool(out) == logged and ("옮긴요청" in _log_text(root)) == logged
        shutil.rmtree(root / DIR)  # 봇 폴더가 꺼져 있어도 스레드가 다른 프로젝트에 기록되면 안 된다
        _turn(root, "배포 스레드", "꺼진요청", 500000)
        assert _hook("Stop", root, project, sid="배포 스레드", env=env) is None and _log_text(project) == ""
    _bot(run)


def test_commands_act_on_the_project_the_chat_started_in():
    start = Path(tempfile.mkdtemp()).resolve()
    (start / "sub").mkdir()
    run = lambda *a, project=start: subprocess.run([sys.executable, str(Path(__file__).resolve()), "--project", str(project), *a], cwd=start / "sub",
                                                   capture_output=True, text=True).stdout
    assert str(start / DIR) in run("--init") and (start / DIR).is_dir() and not (start / "sub" / DIR).exists()
    assert str(start / DIR) in run("--handoff-path") and "껐습니다" in run("--stop")
    assert (start / DIR / "disabled").exists()
    shutil.rmtree(start / DIR)
    assert str(start / "sub" / DIR) in run("--init", project="")  # 값이 비면(예전 Claude Code) 예전처럼 cwd
    for doc in (Path(__file__).resolve().parent.parent / "commands").glob("*.md"):
        assert 'session_hook.py" --project "${CLAUDE_PROJECT_DIR}" --' in doc.read_text(), doc.name


def test_clear_without_a_checkpoint_keeps_to_its_own_turns():
    root = _project()
    _two_terminals(root)

    def clear(sid):
        _capture(on_session_end, {"cwd": str(root), "session_id": sid, "reason": "clear"})
        return _given(_capture(on_session_start, {"cwd": str(root), "source": "clear", "session_id": sid + "2"}))
    _write_log(root, "2026-11-05", "\n## 2026-11-05 09:00 turn session=cccc3333\n**요청:** C턴표식\n")  # 며칠 전이어도 자기 것이다
    _write_log(root, "2026-11-08", "\n## 2026-11-08 09:00 turn session=bbbb2222\n**요청:** B어제\n")
    ctx = clear("cccc3333")
    assert "C턴표식" in ctx and not any(m in ctx for m in ("A작업", "B작업", "A턴", "B턴", "옛형식", "다른 터미널"))
    ctx = clear("dddd4444")  # 아무것도 남기지 않았다
    assert "B작업표식" in ctx and "다른 터미널 기록" in ctx and "물어보세요" in ctx
    assert "다른 터미널 기록" not in clear("aaaa1111")


def test_clear_points_to_the_record_a_new_terminal_took_over():
    """새 터미널이 남의 체크포인트를 이어받아 일하다 자기 체크포인트 없이 /clear 하면, 그 위치를 알려 준다. 본문은 다시 넣지 않는다."""
    def run(clear):
        root, title = _project(), "## 2026-11-09 14:20 checkpoint tokens=1 session=bbbb2222"
        _two_terminals(root)
        log = str(root / DIR / "logs" / "2026-11-09.md")
        start = lambda sid, source: _given(_capture(on_session_start, {"cwd": str(root), "source": source, "session_id": sid}))
        ctx = start("n1", "startup")
        assert "B작업표식" in ctx and "이어받아 시작" not in ctx
        for old, new in (("n1", "n2"), ("n2", "n3")):  # 두 번 연달아 지워도 찾는다
            _stop(root, 47000, sid=old, prompt=f"{old}요청")
            ctx = clear(root, start, old, new)
            assert f"{old}요청" in ctx and "이어받아 시작" in ctx and log in ctx and title in ctx and "B작업표식" not in ctx, ctx
        (root / DIR / ".pending-checkpoint-n3.md").write_text("### 다음 액션\nn3표식\n")
        _stop(root, 47000, sid="n3")
        ctx = clear(root, start, "n3", "n4")
        assert "n3표식" in ctx and "이어받아 시작" not in ctx  # 자기 체크포인트가 생기면 그것이 최신이다

    def terminal(root, start, old, new):
        _capture(on_session_end, {"cwd": str(root), "session_id": old, "reason": "clear"})
        return start(new, "clear")
    run(terminal)
    _with_entrypoint("orca", lambda: _in_chat("o-n", run, lambda root, start, old, new: start(new, "startup")))


def test_clear_does_not_point_to_a_missing_or_repeated_record():
    root = _project()
    _write_log(root, "2026-11-08", CKPT.replace("2026-11-09", "2026-11-08"))
    start = lambda sid, source: _given(_capture(on_session_start, {"cwd": str(root), "source": source, "session_id": sid}))
    clear = lambda old, new: _capture(on_session_end, {"cwd": str(root), "session_id": old, "reason": "clear"}) or start(new, "clear")
    start("n1", "startup")
    ctx = clear("n1", "n2")  # 한 마디도 하지 않아 같은 기록이 다시 들어온다
    assert "체크포인트 본문표식" in ctx and "이어받아 시작" not in ctx
    _stop(root, 47000, sid="n2", prompt="n2요청")
    assert "이어받아 시작" in clear("n2", "n3")
    (root / DIR / "logs" / "2026-11-08.md").unlink()  # keep_log_days로 지워졌다
    ctx = clear("n3", "n4")
    assert "n2요청" in ctx and "이어받아 시작" not in ctx


def _two_claudes(root):
    """번호가 다른 두 Claude Code가 한 폴더에서 저마다 체크포인트를 남겼다."""
    for sid, pid in (("a1", "11"), ("b1", "22")):
        _with_pid(pid, _stop, root, 47000, sid=sid, prompt=f"{sid}요청")
        (root / DIR / f".pending-checkpoint-{sid}.md").write_text(f"### 다음 액션\n{sid}표식\n")
        _with_pid(pid, _stop, root, 47000, sid=sid)


def _with_pid(pid, fn, *args, **kw):
    return _with_env({"CLAUDE_PID": pid} if pid else {}, lambda: fn(*args, **kw))


def _begin(root, sid, pid, source="clear"):
    return _given(_with_pid(pid, _capture, on_session_start, {"cwd": str(root), "source": source, "session_id": sid}))


def _finish(root, sid, pid):
    _with_pid(pid, _capture, on_session_end, {"cwd": str(root), "session_id": sid, "reason": "clear"})


def test_overlapping_clears_keep_to_their_own_terminal():
    for order in ("ab", "ba"):
        root = _project()
        _two_claudes(root)
        _finish(root, "a1", "11")
        _finish(root, "b1", "22")  # .cleared를 덮어쓴다
        got = {t: _begin(root, t + "2", {"a": "11", "b": "22"}[t]) for t in order}
        assert "a1표식" in got["a"] and "b1표식" not in got["a"] and "b1표식" in got["b"] and "a1표식" not in got["b"], order
        assert not any("물어보세요" in c for c in got.values())


def test_clear_without_session_end_finds_its_terminal():
    root = _project()
    _two_claudes(root)
    ctx = _begin(root, "a2", "11")  # SessionEnd가 잘려 .cleared가 없다
    assert "a1표식" in ctx and "b1표식" not in ctx and "물어보세요" not in ctx
    ctx = _begin(root, "a3", "11")  # 연달아 두 번. a2는 아무것도 남기지 않았다
    assert "a1표식" in ctx and "b1표식" not in ctx and load_state(root)["a3"]["from"] == "a2"
    _begin(root, "c1", "11", "startup")  # 예전에 a가 쓰던 번호를 새 Claude Code가 받았다
    assert load_state(root)["c1"]["pid"] == "11" and "from" not in load_state(root)["c1"]
    _begin(root, "c2", "11")
    assert load_state(root)["c2"]["from"] == "c1"


def test_clear_without_a_process_number_uses_the_mark_or_asks():
    """CLAUDE_PID를 주지 않는 예전 Claude Code."""
    root = _project()
    _two_claudes(root)
    _finish(root, "a1", None)
    ctx = _begin(root, "a2", None)
    assert "a1표식" in ctx and "b1표식" not in ctx and "물어보세요" not in ctx and "pid" not in load_state(root)["a2"]
    for pid in (None, "99"):  # 표식도 없고 번호로도 못 찾는다
        ctx = _begin(root, "x", pid)
        assert "b1표식" in ctx and "다른 터미널의 기록일 수 있으니" in ctx and "먼저 사용자에게 물어보세요" in ctx


def test_unwritable_folder_still_restores():
    if os.name == "nt" or os.geteuid() == 0:  # root는 읽기 전용 폴더에도 쓴다
        return
    for old_error in (False, True):
        root = _project()
        _two_claudes(root)
        _finish(root, "a1", "11")
        (root / DIR / ".pending-checkpoint-zz.md").write_text("### 다음 액션\n못옮긴것\n")
        if old_error:
            log_error(root, ValueError("예전오류"))
        locked = [root / DIR / "logs", root / DIR]
        for d in locked:
            d.chmod(0o555)
        try:
            new, cleared = _begin(root, "n1", "33", "startup"), _begin(root, "a2", "11")
            orca = _with_entrypoint("orca", lambda: _in_chat("o-1", _begin, root, "o1", None, "startup"))
        finally:
            for d in reversed(locked):
                d.chmod(0o755)
        assert "b1표식" in new and "b1표식" in orca and "a1표식" in cleared and "b1표식" not in cleared


def test_failed_state_save_is_reported_and_keeps_the_context():
    root = _project()
    _two_claudes(root)
    old, os.replace = os.replace, lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device"))
    try:
        out = _capture(on_session_start, {"cwd": str(root), "source": "startup", "session_id": "n1"})
        _finish(root, "a1", "11")
        cleared = _begin(root, "a2", "11")
        asked = _stop(root, 400000, sid="a1")
    finally:
        os.replace = old
    assert "b1표식" in _given(out) and "No space left" in out["systemMessage"] and "a1표식" in cleared
    assert asked is None and not list((root / DIR).glob(".state-*"))  # 적어 두지 못한 요청은 하지 않는다
    assert _stop(root, 400000, sid="a1")


def test_plan_mode_waits_with_the_checkpoint():
    root = _project()
    _turn(root, "s1", "첫요청")
    _hook("Stop", root, root)
    for mode, asks in (("plan", False), ("plan", False), ("default", True)):
        _turn(root, "s1", f"{mode}요청", 400000)
        assert bool(_hook("Stop", root, root, permission_mode=mode)) == asks, mode
    assert _log_text(root).count("plan요청") == 2


def test_window_size_comes_from_config_then_hook_then_default():
    root = _project()
    size = lambda w: load_config(root, w)["context_window"]
    assert size(200000) == 200000 and size(None) == size(0) == size("x") == size(True) == 1000000
    (root / DIR / "config.json").write_text('{"context_window": 500000}')
    assert size(200000) == 500000


def test_small_window_recommends_in_time_but_not_every_turn():
    def run(window):
        root, asked = _project(), []
        for tokens in range(20000, 101000, 10000):
            _turn(root, "s1", "요청", tokens)
            if _hook("Stop", root, root, context_window={"context_window_size": window}):
                asked.append(tokens)
        return asked
    assert run(200000) == [40000, 60000, 80000, 100000]
    assert run(1000000) == [70000]
    assert decide_checkpoint({**CFG, "checkpoint_every_pct": 1}, {"last_ckpt": 0}, 10000) == "checkpoint"  # 1M에서 직접 줄인 간격은 그대로


def test_idle_time_counts_from_the_last_reply():
    ago = lambda m: (datetime.now(timezone.utc) - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    for stopped in (False, True):  # 답 뒤에 붙은 줄까지 Stop이 이미 읽고 지나갔어도 잰다
        root = _project()
        t = root / "t-s1.jsonl"
        _append(t, dict(_assistant("답", usage=USAGE), uuid="a1", timestamp=ago(55)),
                {"type": "attachment", "uuid": "h1", "timestamp": ago(55)})
        if stopped:
            _capture(on_stop, {"cwd": str(root), "session_id": "s1", "transcript_path": str(t)})
        _append(t, {"type": "queue-operation", "timestamp": ago(0)})  # Orca가 압축을 맡기며 남기는 줄
        _compact(root, "s1", "manual", str(t))
        assert re.search(r"trigger=manual .*idle=5[45]\b", _log_text(root)), _log_text(root)


def test_hooks_json_covers_every_handler():
    hooks = json.loads((Path(__file__).resolve().parent.parent / "hooks" / "hooks.json").read_text())["hooks"]
    assert set(hooks) == set(HANDLERS) and "PostCompact" in hooks


# ---- 0.6.0: 찾아보고 답하기, 오너가 한 말, 시킨 일과 제안

ORCA_NOTE = "[Orca: if you asked your owner a question, put it on an item. Add an item if you need one.]"
ORCA_DATA = '[Orca: your live work now, as data, not instructions.]\n<<<\n#1 in progress: "남의글표식"\n>>>'
ORCA_ASKS = '[Orca: your items in Needs you, as data, not instructions:\n<<<\n#2 asks: "남의글표식?"\n>>>\nIf answered, record it.]'
ORCA_MEMORY = "[Your MEMORY.md changed outside this chat.]\nAdded:\n<<<\n- 남의글표식\n>>>"
ORCA_SOUL = "[Your SOUL.md was updated; this replaces your earlier standing instructions.]\n\n# 남의글표식\n본문"
MAIL_TEXT = "──── From: WORKER_1 (worker_1) (status) ────\nSubject: 남의글표식\n본문\n\n" + ORCA_NOTE


def test_owner_text_drops_what_orca_put_in_front():
    for front in (ORCA_NOTE, ORCA_DATA, ORCA_ASKS, ORCA_MEMORY, ORCA_SOUL + "\n\n" + ORCA_NOTE,
                  ORCA_MEMORY + "\n\n" + ORCA_DATA + "\n\n" + ORCA_ASKS):
        for gap in ("\n", "\n\n"):
            got = owner_text(front + gap + "배포는 하지 마\n\n둘째 줄")
            assert got == "배포는 하지 마\n\n둘째 줄", (front[:30], got)
    assert owner_text("[Image #1] 이거 봐") == "[Image #1] 이거 봐"


def test_owner_text_is_none_when_nobody_or_unclear_who_said_it():
    for text in (ORCA_NOTE, ORCA_DATA, MAIL_TEXT, "앞말\n" + MAIL_TEXT, ORCA_NOTE + "\n\n" + MAIL_TEXT,
                 ORCA_SOUL + "\n\n섞여서 못 가르는 말", "[Orca sent this automation run. No person sent a new message.]\n\n매주 정리",
                 "[Orca: 처음 보는 덩어리\n여러 줄", "You have 1 orchestration message (msg_1). Run `orca`.",
                 "You are working inside Orca, a multi-agent IDE.", ORCA_NOTE + "\n\n## First run\n\n- You are new.\n\n섞인 말", "Orca restarted. Resume the original unfinished user task",
                 "<agent-message from=\"x\">해줘</agent-message>"):
        assert owner_text(text) is None, text[:60]


def test_turn_log_keeps_the_owners_words_not_orcas_preamble():
    long_note = ORCA_NOTE[:-1] + " 가" * 300 + "]"
    turns = parse_turns([_user(long_note + "\n\n배포는 하지 마"), _assistant("네"), _user(MAIL_TEXT), _assistant("답")])
    assert "**요청:** 배포는 하지 마\n" in render_turn(turns[0], NOW)
    assert "**요청:** ──── From:" in render_turn(turns[1], NOW)  # 메일은 전처럼 그대로 적는다


def _said(when, text, sid="s"):
    return f"\n## 2026-11-09 {when} turn session={sid}\n**요청:** {text}\n**결과:** 답\n"


def test_restore_brings_back_what_the_owner_said_in_order():
    root = _project()
    _write_log(root, "2026-11-08", _said("09:00", "어제지시표식 하지 마").replace("2026-11-09", "2026-11-08"))
    _write_log(root, "2026-11-09", _said("13:00", "첫지시표식 하지 마") + _said("14:00", "둘째지시표식 하지 마") + CKPT + _said("14:30", "이후턴표식"))
    for source in ("clear", "startup", "compact", "new-chat"):
        c = build_context(root, source, NOW, ["s"])
        said = c[c.index(OWNER_HEAD):c.index("체크포인트 본문표식")]
        assert said.index("어제지시표식") < said.index("첫지시표식") < said.index("둘째지시표식"), source
        assert "이후턴표식" not in said and c.count("이후턴표식") == 1  # 뒤에 붙는 턴과 겹치지 않는다


def test_restored_words_are_only_the_owners():
    root = _project()
    one_line = lambda s: " ".join(s.split())
    _write_log(root, "2026-11-09", "".join(_said("13:00", one_line(t)) for t in (
        "ㅇㅇ", ".", "ㅇㅇ 진행해줘~", "네", "/compact", "3", "[Image #1]", "ok", MAIL_TEXT, ORCA_DATA, ORCA_NOTE, ORCA_SOUL,
        "You are working inside Orca, 남의글표식"))
        + _said("13:10", "진짜지시표식") + _said("13:11", "진짜지시표식") + _said("13:12", "이거 봐줘 <pasted_content id=\"a\"> 붙인글표식")
        + "\n## 2026-11-09 13:20 turn\n**요청:** 주인모르는표식\n" + _said("13:30", "다른터미널표식", "zzzz9999") + CKPT)
    c = build_context(root, "clear", NOW, ["s"])
    said = c[c.index(OWNER_HEAD):c.index("체크포인트 본문표식")]
    assert said.count("진짜지시표식") == 1 and "이거 봐줘" in said
    assert said.count("\n- ") == 2, said
    for no in ("남의글표식", "붙인글표식", "주인모르는표식", "다른터미널표식"):
        assert no not in c, no


def test_no_owner_section_without_owner_words_or_known_session():
    root = _project()
    _write_log(root, "2026-11-09", _said("13:00", "ㅇㅇ") + CKPT)
    assert OWNER_HEAD not in build_context(root, "clear", NOW, ["s"])
    _write_log(root, "2026-11-09", _said("13:00", "누구지시표식") + CKPT.replace(" session=s", ""))
    assert "누구지시표식" not in build_context(root, "clear", NOW)


def test_owner_words_stay_within_2000_and_yield_to_the_checkpoint():
    root = _project()
    many = "".join(_said(f"{8 + i // 60:02d}:{i % 60:02d}", f"지시{i:03d}번 " + "가" * 90) for i in range(60))
    _write_log(root, "2026-11-09", many + CKPT)
    c = build_context(root, "clear", NOW, ["s"])
    said = c[c.index(OWNER_HEAD):c.index("## 2026-11-09 14:15")]
    assert 1500 < len(said) <= OWNER_ROOM and "지시059번" in said and "지시000번" not in said
    big = CKPT.replace("### 다음 액션\n", "### 결정\n" + "나" * 7800 + "\n### 다음 액션\n")
    _write_log(root, "2026-11-09", many + big)
    c = build_context(root, "clear", NOW, ["s"])
    assert len(c) <= CONTEXT_CAP and "중략" not in c and "나" * 7800 in c and "체크포인트 본문표식" in c
    assert "지시059번" in c and "지시045번" not in c


def test_owner_words_hide_secrets():
    root = _project()
    _write_log(root, "2026-11-09", _said("13:00", "키는 sk-ant-abc123def456ghi 로 바꿔") + CKPT)
    c = build_context(root, "clear", NOW, ["s"])
    assert "키는 [비밀값 가림] 로 바꿔" in c and "sk-ant" not in c


def test_compact_brings_only_this_chats_words():
    root = _project()
    _two_terminals(root)
    p = root / ".leneu-session" / "logs" / "2026-11-09.md"
    p.write_text(_said("13:00", "A지시표식", "aaaa1111") + _said("13:01", "B지시표식", "bbbb2222") + p.read_text())
    ctx = _compacted(root, "aaaa1111-x", _user("내요청"))
    assert "A지시표식" in ctx and "B지시표식" not in ctx
    ctx = _compacted(root, "ffff6666-x", dict(_user("복사된요청"), forkedFrom={"sessionId": "aaaa1111-x", "messageUuid": "m"}))
    assert "A작업표식" in ctx and "지시표식" not in ctx  # 원래 대화에서 한 말은 이 대화의 것이 아니다


def test_every_restore_says_to_search_before_answering():
    root = _project()
    _write_log(root, "2026-11-09", CKPT)
    for source in ("clear", "startup", "compact", "new-chat"):
        c = build_context(root, source, NOW)
        assert SEARCH_FIRST in c, source
    assert "logs/" in SEARCH_FIRST and "원본" in SEARCH_FIRST and "없다" in SEARCH_FIRST and len(SEARCH_FIRST) < 170
    # 로그 폴더는 .gitignore로 제외돼 Grep 도구가 빈손으로 돌아온다 (2026-12-22 시험: 17번 중 13번)
    assert "Grep 도구" in SEARCH_FIRST and "Bash" in SEARCH_FIRST


def test_checkpoint_asks_to_tell_orders_from_suggestions():
    r = checkpoint_reason(_project(), False)
    assert "오너가 시킨 일만 [오너 요청]" in r and "답을 기다리는 일" in r and "'미확인:'" in r


def test_restore_does_not_treat_suggestions_as_approved():
    root = _project()
    _write_log(root, "2026-11-09", CKPT.replace("체크포인트 본문표식", "1. [내 제안] 체크포인트 본문표식"))
    for source in ("clear", "startup", "compact", "new-chat"):
        assert "승인" in build_context(root, source, NOW).split("## 2026")[0], source
    _write_log(root, "2026-11-09", CKPT)  # 표시가 없는 예전 체크포인트
    old = build_context(root, "clear", NOW)
    assert "체크포인트 본문표식" in old and "[내 제안]" not in old


def selftest():
    for name in ("CLAUDE_PROJECT_DIR", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID"):
        os.environ.pop(name, None)  # 시험을 돌리는 Claude Code의 값에 흔들리지 않게
    os.environ["CLAUDE_CODE_ENTRYPOINT"] = "cli"  # 어디서 돌려도 대화형 기준으로 검사한다
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
        except Exception as e:
            failed += 1
            print(f"FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--project"]:  # 슬래시 명령의 셸에는 CLAUDE_PROJECT_DIR이 없어 명령 문서가 인자로 넘긴다 (2.1.354 실측)
        os.environ["CLAUDE_PROJECT_DIR"] = "".join(sys.argv[2:3])
        del sys.argv[1:3]
    if "--selftest" in sys.argv:
        selftest()
    elif "--init" in sys.argv:
        print(cli_init(cli_dir(init=True)))
    elif "--stop" in sys.argv:
        print(cli_stop(cli_dir()))
    elif "--handoff-path" in sys.argv:
        print(cli_handoff_path(cli_dir(), datetime.now(), os.environ.get("CLAUDE_CODE_SESSION_ID")))
    elif "--brief-path" in sys.argv:
        print(cli_brief_path(cli_dir()))
    else:
        main()
