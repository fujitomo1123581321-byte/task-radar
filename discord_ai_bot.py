"""
Discord AI Task Bot for Tokyo University of Science (TUS)
Powered by Google Gemini (Auto-fallback: 3.8 -> 3.7 -> 3.6 -> 3.5 -> 2.5) & discord.py
Features:
- 24/7 Cloud Ready (Embedded aiohttp health check for Render/Koyeb)
- Interactive Dialog & Confirmation UI (Discord Buttons)
- Simple & Robust 1-Deadline + Natural Memo Architecture
- Cloud Git Sync via GitHub API (with local git push fallback)
"""

import os
import sys

# Ensure UTF-8 output on Windows console
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

import json
import re
import time
import base64
import asyncio
import subprocess
from datetime import datetime, timezone, timedelta
import urllib.request
import urllib.error

import threading
import http.server
import discord
from discord.ext import commands
from aiohttp import web
import crypto_vault

# -------------------------------------------------------------
# Configuration & Paths (Local + Cloud Support)
# -------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
JSON_PATH = os.path.join(BASE_DIR, "assignments.json")
JS_PATH = os.path.join(BASE_DIR, "assignments.js")
IGNORED_PATH = os.path.join(BASE_DIR, "ignored_titles.json")
VAULT_PATH = os.path.join(BASE_DIR, "auth_vault.json")

JST = timezone(timedelta(hours=9))

def fetch_remote_ignored_titles():
    """Fetch latest ignored titles and UIDs from GitHub API (or raw GitHub fallback)."""
    gh_token = CONFIG.get("github_token") or os.environ.get("GITHUB_TOKEN")
    if gh_token:
        try:
            url = "https://api.github.com/repos/fujitomo1123581321-byte/task-radar/contents/ignored_titles.json"
            req = urllib.request.Request(url, headers={
                "Authorization": f"Bearer {gh_token}",
                "User-Agent": "TaskRadarBot",
                "Accept": "application/vnd.github.v3+json"
            })
            with urllib.request.urlopen(req, timeout=5) as res:
                data = json.loads(res.read().decode("utf-8"))
                content = base64.b64decode(data.get("content", "")).decode("utf-8")
                parsed = json.loads(content)
                if isinstance(parsed, list):
                    return parsed
        except Exception:
            pass

    try:
        url = f"https://raw.githubusercontent.com/fujitomo1123581321-byte/task-radar/main/ignored_titles.json?_={int(time.time())}"
        req = urllib.request.Request(url, headers={"User-Agent": "TaskRadarBot", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=5) as res:
            parsed = json.loads(res.read().decode("utf-8"))
            if isinstance(parsed, list):
                return parsed
    except Exception:
        pass
    return []

def load_ignored_titles(force_remote: bool = False):
    local = []
    if os.path.exists(IGNORED_PATH):
        try:
            with open(IGNORED_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    local = data
        except Exception:
            local = []
    if force_remote or not local:
        remote = fetch_remote_ignored_titles()
        if remote:
            merged = list(dict.fromkeys(local + remote))
            try:
                with open(IGNORED_PATH, "w", encoding="utf-8") as f:
                    json.dump(merged, f, ensure_ascii=False, indent=2)
            except Exception:
                pass
            return merged
    return local

def save_ignored_titles(titles):
    try:
        remote = fetch_remote_ignored_titles()
        all_titles = list(dict.fromkeys(list(titles) + remote))
        with open(IGNORED_PATH, "w", encoding="utf-8") as f:
            json.dump(all_titles, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[Save Ignored Error] {e}")

def load_config():
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            pass

    # Cloud environment variable fallbacks
    if not cfg.get("discord_bot_token"):
        cfg["discord_bot_token"] = os.environ.get("DISCORD_BOT_TOKEN")
    if not cfg.get("gemini_api_key"):
        cfg["gemini_api_key"] = os.environ.get("GEMINI_API_KEY")
    if not cfg.get("github_token"):
        cfg["github_token"] = os.environ.get("GITHUB_TOKEN")
    if not cfg.get("letus_calendar_url"):
        cfg["letus_calendar_url"] = os.environ.get("LETUS_CALENDAR_URL")

    url_file = os.path.join(BASE_DIR, "letus_url.txt")
    if os.path.exists(url_file):
        try:
            with open(url_file, "r", encoding="utf-8") as f:
                saved = f.read().strip()
                if saved:
                    cfg["letus_calendar_url"] = saved
        except Exception:
            pass

    return cfg

CONFIG = load_config()

DATA_LOCK = threading.RLock()

# Debounced git push management
_git_push_timer = None
_pending_commit_msgs = []
_git_push_timer_lock = threading.Lock()
_last_remote_sync_time = 0
REMOTE_SYNC_TTL = 30  # 30 seconds cache for read endpoints

def parse_deadline_dt(dl_str):
    """Safely parse deadline strings of length 16 (YYYY-MM-DDTHH:MM) or 19+."""
    if not dl_str:
        return None
    s = str(dl_str)[:19]
    if len(s) == 16:
        s += ":00"
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")
    except Exception:
        try:
            return datetime.fromisoformat(s)
        except Exception:
            return None

def fetch_remote_assignments():
    """Fetch real-time assignments from GitHub API directly (or raw CDN fallback)."""
    gh_token = CONFIG.get("github_token") or os.environ.get("GITHUB_TOKEN")
    if gh_token:
        try:
            url = "https://api.github.com/repos/fujitomo1123581321-byte/task-radar/contents/assignments.json"
            req = urllib.request.Request(url, headers={
                "Authorization": f"Bearer {gh_token}",
                "User-Agent": "TaskRadarBot",
                "Accept": "application/vnd.github.v3+json"
            })
            with urllib.request.urlopen(req, timeout=5) as res:
                data = json.loads(res.read().decode("utf-8"))
                content = base64.b64decode(data.get("content", "")).decode("utf-8")
                return crypto_vault.decrypt_json_data(content, default=[])
        except Exception as e:
            print(f"[Remote Fetch API Notice] {e}")

    try:
        url = f"https://raw.githubusercontent.com/fujitomo1123581321-byte/task-radar/main/assignments.json?_={int(time.time())}"
        req = urllib.request.Request(url, headers={"User-Agent": "TaskRadarBot", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=5) as res:
            return crypto_vault.decrypt_json_data(res.read().decode("utf-8"), default=[])
    except Exception as e:
        print(f"[Remote Fetch Fallback Notice] {e}")
        return []

def smart_merge_assignments(local: list, remote: list) -> list:
    """
    Safely merges local container assignments with remote GitHub assignments:
    1. Preserves 'submitted' status if present in either source (prevents accidental reverts).
    2. Preserves 'in_progress' over 'not_started'.
    3. Adopts updated metadata/deadlines from remote (LETUS sync).
    4. Preserves any items that exist in only local or only remote.
    5. Deduplicates by 'id' and 'moodleUid'.
    """
    if not remote:
        return local
    if not local:
        return remote

    local_map = {str(a.get("id")): dict(a) for a in local if a.get("id")}
    local_moodle = {str(a.get("moodleUid")): str(a.get("id")) for a in local if a.get("moodleUid")}

    remote_map = {str(a.get("id")): dict(a) for a in remote if a.get("id")}

    merged_ids = set()
    merged = []

    for rid, rem in remote_map.items():
        matching_lid = rid if rid in local_map else local_moodle.get(str(rem.get("moodleUid", "")))
        loc = local_map.get(matching_lid) if matching_lid else None

        item = dict(rem)
        if loc:
            # Preservation Rule: Submitted status is sticky unless explicitly uncompleted
            if loc.get("status") == "submitted" or rem.get("status") == "submitted":
                item["status"] = "submitted"
                item["completedAt"] = rem.get("completedAt") or loc.get("completedAt") or datetime.now(JST).isoformat()
            elif loc.get("status") == "in_progress" or rem.get("status") == "in_progress":
                item["status"] = "in_progress"
                item["completedAt"] = None
            else:
                item["status"] = rem.get("status") or loc.get("status") or "not_started"
                item["completedAt"] = None

            if loc.get("folderPath") and not rem.get("folderPath"):
                item["folderPath"] = loc["folderPath"]
            if loc.get("memo") and not rem.get("memo"):
                item["memo"] = loc["memo"]
            if loc.get("letusUrl") and not rem.get("letusUrl"):
                item["letusUrl"] = loc["letusUrl"]
            if loc.get("letusSubmitted") and not rem.get("letusSubmitted"):
                item["letusSubmitted"] = True
            elif "letusSubmitted" in loc and "letusSubmitted" not in rem:
                item["letusSubmitted"] = loc["letusSubmitted"]

            merged_ids.add(str(loc.get("id")))

        merged_ids.add(rid)
        merged.append(item)

    # Append tasks that existed only locally (e.g. added via Discord Bot)
    for lid, loc in local_map.items():
        if lid not in merged_ids:
            merged.append(dict(loc))

    return merged

def load_assignments(force_remote: bool = False):
    global _last_remote_sync_time
    with DATA_LOCK:
        now = time.time()
        local = crypto_vault.load_assignments_file(JSON_PATH)

        should_fetch_remote = force_remote or not local or (now - _last_remote_sync_time > REMOTE_SYNC_TTL)

        if not should_fetch_remote:
            return local

        remote = fetch_remote_assignments()
        _last_remote_sync_time = now

        if not remote:
            return local
        if not local:
            _raw_save_assignments(remote)
            return remote

        merged = smart_merge_assignments(local, remote)
        _raw_save_assignments(merged)
        return merged

def _raw_save_assignments(items):
    crypto_vault.save_assignments_files(items, JSON_PATH, JS_PATH)

def save_assignments(items):
    with DATA_LOCK:
        _raw_save_assignments(items)

def sync_to_github_via_api(path: str, content_bytes: bytes, commit_msg: str, token: str, repo: str = "fujitomo1123581321-byte/task-radar"):
    """Update file in GitHub repo directly using GitHub REST API (No git CLI required in cloud)"""
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": "TaskRadarCloudBot",
        "Accept": "application/vnd.github.v3+json"
    }
    for attempt in range(3):
        sha = None
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=8) as res:
                data = json.loads(res.read().decode("utf-8"))
                sha = data.get("sha")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                print(f"[GitHub API GET Warning] {path} HTTP {e.code}: {e.read().decode('utf-8', errors='ignore')[:100]}")
        except Exception as e:
            print(f"[GitHub API GET Warning] {path} error: {e}")

        payload = {
            "message": commit_msg,
            "content": base64.b64encode(content_bytes).decode("utf-8")
        }
        if sha:
            payload["sha"] = sha

        put_req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="PUT"
        )
        try:
            with urllib.request.urlopen(put_req, timeout=10) as res:
                return res.status in (200, 201)
        except urllib.error.HTTPError as e:
            print(f"[GitHub API PUT Error] {path} HTTP {e.code} (attempt {attempt+1}): {e.read().decode('utf-8', errors='ignore')[:100]}")
            if e.code == 409 and attempt < 2:
                time.sleep(1.0)
                continue
            return False
        except Exception as e:
            print(f"[GitHub API PUT Error] {path} error: {e}")
            return False
    return False

def git_push_sync(commit_msg="Update assignments via Discord Bot"):
    """Dual-mode sync: GitHub API (Cloud) or Git Subprocess (Local)"""
    with DATA_LOCK:
        # Avoid triggering cascading Render redeploy loops on data sync (keep GitHub Pages deploy active)
        if "[skip render]" not in commit_msg:
            commit_msg = f"{commit_msg} [skip render]"
        # Always merge latest remote ignored titles before pushing
        load_ignored_titles(force_remote=True)
        gh_token = CONFIG.get("github_token") or os.environ.get("GITHUB_TOKEN")
        
        if gh_token:
            try:
                with open(JSON_PATH, "rb") as f:
                    json_bytes = f.read()
                with open(JS_PATH, "rb") as f:
                    js_bytes = f.read()

                sync_to_github_via_api("assignments.json", json_bytes, commit_msg, gh_token)
                time.sleep(0.5)
                sync_to_github_via_api("assignments.js", js_bytes, commit_msg, gh_token)

                if os.path.exists(IGNORED_PATH):
                    with open(IGNORED_PATH, "rb") as f:
                        ign_bytes = f.read()
                    time.sleep(0.5)
                    sync_to_github_via_api("ignored_titles.json", ign_bytes, commit_msg, gh_token)

                if os.path.exists(VAULT_PATH):
                    with open(VAULT_PATH, "rb") as f:
                        vault_bytes = f.read()
                    time.sleep(0.5)
                    sync_to_github_via_api("auth_vault.json", vault_bytes, commit_msg, gh_token)

                print(f"[Cloud Git Sync] Pushed to GitHub via API: {commit_msg}")
                return True
            except Exception as e:
                print(f"[Cloud Git Sync Warning] API sync failed, trying local git: {e}")

        try:
            files = ["assignments.json", "assignments.js"]
            if os.path.exists(IGNORED_PATH):
                files.append("ignored_titles.json")
            if os.path.exists(VAULT_PATH):
                files.append("auth_vault.json")
            subprocess.run(["git", "add"] + files, cwd=BASE_DIR, check=True, capture_output=True)
            status = subprocess.run(["git", "status", "--porcelain"] + files, cwd=BASE_DIR, capture_output=True, text=True)
            if any(f in status.stdout for f in files):
                subprocess.run(["git", "commit", "-m", commit_msg], cwd=BASE_DIR, check=True, capture_output=True)
                subprocess.run(["git", "push", "origin", "main"], cwd=BASE_DIR, check=True, capture_output=True)
                print(f"[Local Git Sync] Successfully pushed to GitHub: {commit_msg}")
                return True
            return False
        except Exception as e:
            print(f"[Git Sync Notice] {e}")
            return False

def _execute_debounced_push():
    global _git_push_timer, _pending_commit_msgs
    with _git_push_timer_lock:
        _git_push_timer = None
        if not _pending_commit_msgs:
            return
        msgs = list(dict.fromkeys([m for m in _pending_commit_msgs if m]))
        _pending_commit_msgs = []

    combined_msg = " ; ".join(msgs)
    if len(combined_msg) > 130:
        combined_msg = f"Batch update ({len(msgs)} actions): {msgs[0][:40]}..."
    print(f"[Debounced Git Sync] Starting bundled push to GitHub: {combined_msg}")
    threading.Thread(target=git_push_sync, args=(combined_msg,), daemon=True).start()

def schedule_git_push(commit_msg: str, delay: float = 3.0):
    """Debounce multiple rapid actions into a single GitHub commit after delay seconds (fast 3s sync)"""
    global _git_push_timer, _pending_commit_msgs
    with _git_push_timer_lock:
        if commit_msg:
            _pending_commit_msgs.append(commit_msg)
        if _git_push_timer is not None:
            try:
                _git_push_timer.cancel()
            except Exception:
                pass
        _git_push_timer = threading.Timer(delay, _execute_debounced_push)
        _git_push_timer.daemon = True
        _git_push_timer.start()
        print(f"[Debounced Git Sync] Queued push in {delay}s: {commit_msg}")

# -------------------------------------------------------------
# Session & Conversation History Management
# -------------------------------------------------------------
user_sessions = {}
user_chat_histories = {}
user_last_tasks = {}
SESSION_TIMEOUT = 1800  # 30分間有効

def get_user_session(user_id: int):
    now = time.time()
    if user_id in user_sessions:
        session = user_sessions[user_id]
        if now - session.get("updated_at", 0) < SESSION_TIMEOUT:
            session["updated_at"] = now
            return session
        else:
            del user_sessions[user_id]
    return None

def clear_user_session(user_id: int):
    if user_id in user_sessions:
        del user_sessions[user_id]

def set_last_task(user_id: int, task_dict: dict):
    if not isinstance(task_dict, dict):
        return
    user_last_tasks[user_id] = {
        "id": task_dict.get("id"),
        "subject": task_dict.get("subject"),
        "title": task_dict.get("title"),
        "deadline": task_dict.get("deadline"),
        "status": task_dict.get("status"),
        "category": task_dict.get("category"),
        "priority": task_dict.get("priority"),
        "memo": task_dict.get("memo"),
        "createdAt": task_dict.get("createdAt"),
        "last_action": task_dict.get("last_action", "touched"),
        "updated_at": time.time()
    }

def get_last_task(user_id: int):
    now = time.time()
    info = user_last_tasks.get(user_id)
    if not info:
        return None
    if now - info.get("updated_at", 0) < SESSION_TIMEOUT:
        return info
    del user_last_tasks[user_id]
    return None

def clear_last_task(user_id: int):
    if user_id in user_last_tasks:
        del user_last_tasks[user_id]

def add_chat_history(user_id: int, role: str, content: str):
    """
    ユーザーとBotの直近のやり取り（直近30分・最大16件）をインメモリに保持
    role: "user" | "assistant"
    """
    now = time.time()
    if user_id not in user_chat_histories:
        user_chat_histories[user_id] = []
    user_chat_histories[user_id] = [
        item for item in user_chat_histories[user_id]
        if now - item.get("time", 0) < SESSION_TIMEOUT
    ]
    user_chat_histories[user_id].append({
        "role": role,
        "content": str(content)[:600],
        "time": now
    })
    # 最大16件（8往復）に制限
    if len(user_chat_histories[user_id]) > 16:
        user_chat_histories[user_id] = user_chat_histories[user_id][-16:]

def get_chat_history(user_id: int) -> list:
    now = time.time()
    if user_id not in user_chat_histories:
        return []
    valid = [
        item for item in user_chat_histories[user_id]
        if now - item.get("time", 0) < SESSION_TIMEOUT
    ]
    user_chat_histories[user_id] = valid
    return valid

def clear_chat_history(user_id: int):
    if user_id in user_chat_histories:
        del user_chat_histories[user_id]

# -------------------------------------------------------------
# Gemini AI Engine with Dynamic Fallback
# -------------------------------------------------------------
GEMINI_MODELS = [
    "gemini-4-hydrogen",         # ① 最新Gemini 4高速フロンティア（利用可能時は最優先）
    "gemini-3.6-flash",          # ② 3.6世代フルFlash（高精度・安定）
    "gemini-3.5-flash",          # ③ 3.5世代フルFlash
    "gemini-3-flash-preview",    # ④ 3.0世代Flash（高速フォールバック）
    "gemini-flash-lite-latest",  # ⑤ 最新Flash-Lite（超高速フォールバック）
    "gemini-2.5-flash",          # ⑥ 2.5 Flashフォールバック
    "gemini-2.5-flash-lite"      # ⑦ 最終フォールバック
]

def call_gemini(prompt: str, api_key: str):
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 2048,
            "responseMimeType": "application/json"
        }
    }).encode("utf-8")

    last_error = None
    for model_name in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
        timeout = 6 if "lite" in model_name else (8 if "gemini-4" in model_name else 14)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                res_data = json.loads(response.read().decode("utf-8"))
                text = res_data["candidates"][0]["content"]["parts"][0]["text"]
                return text, model_name
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            print(f"[Gemini Fallback] Model {model_name} HTTP {e.code}: {err_body[:80]}")
            last_error = f"{model_name} (HTTP {e.code})"
            continue
        except Exception as e:
            print(f"[Gemini Fallback] Model {model_name} Error: {e}")
            last_error = f"{model_name} ({e})"
            continue

    raise RuntimeError(f"All Gemini models failed. Last error: {last_error}")

def parse_json_from_ai(ai_text: str):
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", ai_text)
    raw = m.group(1).strip() if m else ai_text.strip()
    try:
        return json.loads(raw)
    except Exception:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1:
            return json.loads(raw[start:end+1])
        raise ValueError("Could not parse JSON from AI output.")

# -------------------------------------------------------------
# Dialog Flow Logic (Clean 1-Deadline + Natural Memo Architecture)
# -------------------------------------------------------------
def analyze_dialog_with_gemini(user_id: int, user_msg: str, api_key: str, prev_history: list = None):
    assignments = load_assignments()
    now_dt = datetime.now(JST)
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S (JST, %A)")

    # 今週末の日曜日 23:59:00 の計算 (JST)
    days_until_sunday = (6 - now_dt.weekday()) % 7
    if days_until_sunday == 0 and now_dt.hour >= 20:
        days_until_sunday = 7
    default_sunday_dt = (now_dt + timedelta(days=days_until_sunday)).replace(hour=23, minute=59, second=0, microsecond=0)
    default_deadline_iso = default_sunday_dt.strftime("%Y-%m-%dT23:59:00")
    default_deadline_display = default_sunday_dt.strftime("%Y年%m月%d日(%a) 23:59")

    session = get_user_session(user_id)
    existing_draft = session.get("draft") if session else None
    last_task = get_last_task(user_id)

    if prev_history is None:
        prev_history = get_chat_history(user_id)

    if prev_history:
        history_lines = []
        for h in prev_history:
            spk = "ユーザー" if h.get("role") == "user" else "アシスタント"
            history_lines.append(f"- {spk}: {h.get('content')}")
        history_text = "\n".join(history_lines)
    else:
        history_text = "なし（前回の会話なし）"

    uncompleted = [a for a in assignments if a.get("status") != "submitted"]
    uncompleted.sort(key=lambda x: x.get("createdAt") or "", reverse=True)
    tasks_summary = []
    for t in uncompleted:
        tasks_summary.append({
            "id": t.get("id"),
            "category": t.get("category"),
            "subject": t.get("subject"),
            "title": t.get("title"),
            "deadline": t.get("deadline"),
            "createdAt": t.get("createdAt"),
            "memo": t.get("memo")
        })

    completed = [a for a in assignments if a.get("status") == "submitted"]
    completed.sort(key=lambda x: x.get("completedAt") or x.get("deadline") or "", reverse=True)
    recent_completed_summary = [
        {"subject": c.get("subject"), "title": c.get("title"), "completedAt": c.get("completedAt")}
        for c in completed[:6]
    ]

    last_task_clean = {k: v for k, v in last_task.items() if k != "updated_at"} if last_task else None

    prompt = f"""現在は {now_str} です。
ユーザーは東京理科大学の学生で、学業（LETUS）や個人のタスクを管理しています。
ユーザーからの発言を文脈を踏まえて正確に解析し、適切なアクションを1つ選択してJSONで出力してください。

【直近の会話履歴（過去30分以内・古い順）】:
{history_text}

【直前に追加・変更・操作したタスク】:
{json.dumps(last_task_clean, ensure_ascii=False, indent=2) if last_task_clean else "なし"}

【既存の入力中ドラフト（未確定の下書き）】:
{json.dumps(existing_draft, ensure_ascii=False, indent=2) if existing_draft else "なし（新規または確定後の会話）"}

【デフォルト締切（今週末・締切未指定時の仮設定用）】:
{default_deadline_iso} ({default_deadline_display})

【現在の未完了タスク一覧（createdAt新しい順）】:
{json.dumps(tasks_summary, ensure_ascii=False, indent=2)}

【直近で完了したタスク（最新6件・新しい順）】:
{json.dumps(recent_completed_summary, ensure_ascii=False, indent=2)}

【重要ルール（話が通じるアシスタントとしての振る舞い）】:
1. **既存タスクの締切や内容の変更は必ず `action: "update"`（絶対に `add` で複製しない）**:
   - ユーザーが「今週の金曜までにして」「締切を明日に変えて」「さっきの実験のやつタイトル変更して」「メモに〇〇追加して」など、**すでに登録されているタスクの変更**を求めた場合（`既存の入力中ドラフト` が `なし` で、`直前に操作したタスク` や `現在の未完了タスク一覧` に対象タスクが存在する場合）は、**必ず `action: "update"`** を出力し、`target_task_id` に該当ID、`updates` に変更したい項目のみ（他は `null`）を設定してください。
   - もし「さっき追加したやつ」「これ」「実験のやつ」などと言われ対象が明らかなら、`直前に操作したタスク` や `createdAt` が最も新しい該当タスクを迷わず選んでください。
   - `action: "add"` は「全く新しいタスクの追加」または「未確定の `既存の入力中ドラフト` の編集」にのみ使います。

2. **削除依頼は即座に `action: "delete"` を実行（くどく聞き返さない）**:
   - ユーザーが「変更前のやつ消して」「さっきの削除して」「重複してる方消して」「うんそれ消して」「取り消して」など削除を求めている場合、対象タスクが `【直前に操作したタスク】`、`【直近の会話履歴】`、`【現在の未完了タスク一覧】`（例: 同じタイトルが2件あり片方が古い締切、など）から特定できるなら、**確認の聞き返しをせず即座に `action: "delete"` を出力**してください。
   - 対象IDは `matched_task_ids`（リスト）と `target_task_id`（代表1件）に入れてください。
   - どうしても対象が2つ以上候補があり絞り込めない場合のみ `action: "chat"` で自然な日本語（内部IDは絶対に書かない）でどちらを消すか聞いてください。

3. **指示語・短い返答の解決**:
   - 「さっき追加したやつ」「前のやつ」「それ」「実験の」「うん」「そうです」「変更したなら〜」などは、必ず `【直近の会話履歴】` と `【直前に追加・変更・操作したタスク】` と `【現在の未完了タスク一覧】` の `createdAt` から文脈を解決してください。
   - ユーザーが会話の途中で「名前は？」「それどれ？」のように聞いた場合、直前に話題になっているタスクの正式なタイトルを答えてください（決して「私はあなたのタスク管理AIアシスタントです〜」のような無関係な自己紹介をしてはいけません）。

4. **ユーザーへの返信文 (`reply_text` / `ask_question`) の禁止事項**:
   - **`custom-2026...` や `letus-...` のような内部システムIDを絶対に返信文に出力しないでください。**
   - タスクを説明するときは必ず `[科目] タイトル（M/D HH:MM締切）` のように人間が読める表記を使ってください。

【タスク新規追加（`action: "add"`）の対話ルール】:
- 必要な情報:
  1. `title`: タスクの内容
  2. `subject`: 科目名または分類（`08実験`, `03量子力学3`, `個人` など）。指定がなければ「一般」または「個人」。
  3. `deadline`: 締切日時（YYYY-MM-DDTHH:MM:SS 形式）。
  4. `category`: "academic"（大学・授業課題）または "personal"（個人・日常・機材・ToDo）
  5. `priority`: "high" | "medium" | "low"
  6. `memo`: ユーザーの補足や希望
  7. `is_default_deadline`: 締切が明示されずデフォルト締切を仮設定した場合は true、ユーザーが日時を指定した場合は false
- 未確定ドラフトがある場合:
  - ユーザーが「登録して」「お願い」「はい」「追加して」と承諾したら直前話題のタスクで `action: "add"` を生成する。
  - 未確定ドラフトに対して締切だけ返信された場合は、既存ドラフトの `title`/`subject` を引き継いで `deadline` を更新し `action: "add"`, `is_ready: true` にする。
- `is_ready` ルール:
  - `personal`: 日時未指定ならデフォルト締切（{default_deadline_iso}）を仮設定して `is_default_deadline: true, is_ready: true`。
  - `academic`: 日時未指定なら `is_ready: false` として `ask_question` で尋ねる（「未定」「適当でいい」と答えた場合はデフォルト締切で `is_ready: true`）。
- 雑談・相談（`chat`）時でもメモ的にタスク候補があれば `draft` に仮保存可。

【サポートされる全アクション一覧】:
- `"add"`: 新規タスク追加（または未確定ドラフトの更新）
- `"update"`: 既存タスクの締切・タイトル・科目・優先度・メモの変更
- `"delete"`: 既存タスクの削除
- `"complete"`: 既存タスクの完了マーク
- `"list"`: 未完了タスクの一覧表示
- `"completed_list"`: 完了済みタスクの一覧表示
- `"sync"`: LETUS同期
- `"cancel"`: 未確定ドラフト追加の中止
- `"chat"`: 質問・確認・雑談

【出力フォーマット（必ずこのJSONオブジェクトのみを出力してください）】:
{{
  "action": "add" | "update" | "delete" | "complete" | "list" | "completed_list" | "sync" | "chat" | "cancel",
  "is_ready": true | false,
  "target_task_id": "update または delete の対象タスクID（該当なければ null）",
  "target_task_title": "update または delete の対象タスク名（該当なければ null）",
  "updates": {{
    "title": null,
    "subject": null,
    "deadline": null,
    "category": null,
    "priority": null,
    "memo": null
  }},
  "draft": {{
    "title": "タスク名",
    "subject": "科目または分類",
    "deadline": "YYYY-MM-DDTHH:MM:SS",
    "is_default_deadline": true | false,
    "category": "academic" | "personal",
    "priority": "high" | "medium" | "low",
    "memo": "詳細メモ"
  }},
  "ask_question": "不足情報がある場合の質問文（内部ID禁止）",
  "matched_task_ids": ["complete または delete 対象のIDリスト（複数可）"],
  "matched_task_id": "complete の代表ID（単一の場合）",
  "matched_task_title": "complete のタイトル",
  "reply_text": "自然な返信文（内部ID禁止）"
}}

ユーザーの最新メッセージ: 「{user_msg}」
"""
    ai_raw, model_used = call_gemini(prompt, api_key)
    parsed = parse_json_from_ai(ai_raw)
    parsed["_model_used"] = model_used
    return parsed

# -------------------------------------------------------------
# Discord Confirmation View (Buttons)
# -------------------------------------------------------------
class TaskConfirmView(discord.ui.View):
    def __init__(self, user_id: int, draft: dict, model_used: str, timeout: float = 300):
        super().__init__(timeout=timeout)
        self.user_id = user_id
        self.draft = draft
        self.model_used = model_used
        self.message = None

    @discord.ui.button(label="この内容で追加する", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ この操作はリクエストした本人のみ実行できます。", ephemeral=True)
            return

        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(view=self)

        loop = asyncio.get_running_loop()
        title = self.draft.get("title") or "無題タスク"
        subject = self.draft.get("subject") or "一般"
        category = self.draft.get("category", "personal")
        priority = self.draft.get("priority", "medium")
        dl = self.draft.get("deadline")
        memo = self.draft.get("memo") or "Discordより登録"
        
        if not dl:
            dl = (datetime.now(JST) + timedelta(days=1)).strftime("%Y-%m-%dT23:59:00")

        new_id = f"custom-{datetime.now(JST).strftime('%Y%m%d%H%M%S')}"
        new_item = {
            "id": new_id,
            "category": category,
            "subject": subject,
            "title": title,
            "deadline": dl,
            "submissionMethod": "Discord Bot",
            "status": "not_started",
            "priority": priority,
            "memo": memo,
            "folderPath": None,
            "createdAt": datetime.now(JST).isoformat(),
            "completedAt": None
        }

        with DATA_LOCK:
            assignments = load_assignments()
            assignments.append(new_item)
            save_assignments(assignments)
        clear_user_session(self.user_id)
        set_last_task(self.user_id, {**new_item, "last_action": "added"})

        schedule_git_push(f"Add task via Discord: {title}", delay=3.0)

        try:
            dl_dt = datetime.strptime(dl, "%Y-%m-%dT%H:%M:%S")
            dl_display = dl_dt.strftime("%Y年%m月%d日(%a) %H:%M")
        except Exception:
            dl_display = dl

        add_chat_history(self.user_id, "assistant", f"タスクを正式に追加しました: [{subject}] {title}（締切: {dl_display}）")

        embed = discord.Embed(
            title="✅ タスクを正式に追加しました！",
            description=f"**[{subject}]** {title}",
            color=0x2ecc71
        )
        embed.add_field(name="⏰ 締切", value=dl_display, inline=True)
        embed.add_field(name="🏷️ 分類", value="📚 学業" if category == "academic" else "👤 自分", inline=True)
        embed.add_field(name="🔥 優先度", value=priority.upper(), inline=True)
        if memo and memo != "Discordより登録":
            embed.add_field(name="📝 メモ", value=memo, inline=False)
        embed.add_field(name="🌐 Webダッシュボード", value="[Task Radarを開く](https://fujitomo1123581321-byte.github.io/task-radar/)", inline=False)
        embed.set_footer(text=f"AI Brain: {self.model_used} | Task ID: {new_id} | Web同期完了")

        await interaction.followup.send(embed=embed)

    @discord.ui.button(label="キャンセル", style=discord.ButtonStyle.secondary, emoji="❌")
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ この操作はリクエストした本人のみ実行できます。", ephemeral=True)
            return

        for child in self.children:
            child.disabled = True
        clear_user_session(self.user_id)
        clear_chat_history(self.user_id)
        await interaction.response.edit_message(content="❌ タスクの追加をキャンセルしました。", embed=None, view=self)

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        clear_user_session(self.user_id)
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

# -------------------------------------------------------------
# Discord Bot Client
# -------------------------------------------------------------
intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

_periodic_sync_started = False

async def cloud_periodic_letus_sync():
    """24/7 Cloud Background Loop: checks LETUS every 1 hour, auto-pushes to GitHub/Web and notifies Discord"""
    await asyncio.sleep(300)  # Wait 5 min for server setup and prevent redeploy startup races
    while True:
        try:
            cfg = load_config()
            cal_url = cfg.get("letus_calendar_url") or os.environ.get("LETUS_CALENDAR_URL")
            if cal_url:
                # Ensure local cache is in sync with GitHub before sync calculations
                load_assignments(force_remote=True)
                load_ignored_titles(force_remote=True)
                print(f"[{datetime.now(JST).strftime('%Y-%m-%d %H:%M:%S')}] [Cloud LETUS Sync] Starting hourly background sync...")
                import sync_letus
                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(None, sync_letus.fetch_and_sync)
                new_items = (result or {}).get("new_items", [])
                updated_count = (result or {}).get("updated_count", 0)

                if new_items or updated_count > 0:
                    commit_msg = f"Auto-sync LETUS assignments (New: {len(new_items)}, Updated: {updated_count})"
                    await loop.run_in_executor(None, git_push_sync, commit_msg)
                    print(f"[Cloud LETUS Sync] Pushed to GitHub. New: {len(new_items)}, Updated: {updated_count}")

                    # Notify Discord channel if new tasks found!
                    upcoming_new = [x for x in new_items if x.get("status") != "submitted"]
                    if upcoming_new:
                        for guild in bot.guilds:
                            for channel in guild.text_channels:
                                if any(k in channel.name.lower() for k in ["課題", "タスク", "task", "todo", "bot"]):
                                    try:
                                        embed = discord.Embed(
                                            title="📥 LETUS新着課題を検出しました（クラウド自動同期）",
                                            description="\n".join([f"・**[{x.get('subject')}] {x.get('title')}**\n  締切: `{x.get('deadline')}`" for x in upcoming_new]),
                                            color=0x2ecc71
                                        )
                                        embed.add_field(name="🌐 Webダッシュボード", value="[Task Radarを開く](https://fujitomo1123581321-byte.github.io/task-radar/)", inline=False)
                                        await channel.send(embed=embed)
                                        break
                                    except Exception as notify_err:
                                        print(f"[Cloud Notify Error] {notify_err}")
                else:
                    print("[Cloud LETUS Sync] Check complete. No changes.")
            else:
                print("[Cloud LETUS Sync] Skipped: LETUS_CALENDAR_URL not configured.")
        except Exception as e:
            print(f"[Cloud LETUS Sync Error] {e}")
        await asyncio.sleep(3600)  # Repeat every 1 hour

@bot.event
async def on_ready():
    global _periodic_sync_started
    if not _periodic_sync_started:
        _periodic_sync_started = True
        bot.loop.create_task(cloud_periodic_letus_sync())
    print(f"==================================================")
    print(f"🤖 Bot is ONLINE: {bot.user.name} (ID: {bot.user.id})")
    print(f"🏠 Connected Guilds: {len(bot.guilds)}")
    for g in bot.guilds:
        print(f"   - {g.name} (ID: {g.id})")
    print(f"🧠 AI Engine: Google Gemini (Interactive Task Management)")
    print(f"==================================================")
    await bot.change_presence(
        activity=discord.Activity(
            type=discord.ActivityType.watching,
            name="課題と締切 | 話しかけてタスク追加"
        )
    )

@bot.event
async def on_message(message: discord.Message):
    if message.author == bot.user:
        return

    is_mentioned = bot.user in message.mentions
    is_dm = isinstance(message.channel, discord.DMChannel)
    is_command = message.content.startswith("!")
    is_task_channel = False
    if hasattr(message.channel, "name"):
        ch_name = str(message.channel.name).lower()
        if any(k in ch_name for k in ["課題", "タスク", "task", "todo", "bot"]):
            is_task_channel = True

    is_reply_to_bot = False
    if message.reference and message.reference.resolved:
        ref_msg = message.reference.resolved
        if getattr(ref_msg, "author", None) and ref_msg.author.id == bot.user.id:
            is_reply_to_bot = True

    if is_command:
        await bot.process_commands(message)
        return

    user_id = message.author.id
    has_active_draft = (get_user_session(user_id) is not None)
    has_active_session = has_active_draft or (get_last_task(user_id) is not None)

    if is_mentioned or is_dm or is_task_channel or has_active_session or is_reply_to_bot:
        clean_content = message.content.replace(f"<@{bot.user.id}>", "").strip()
        if not clean_content:
            await message.reply("👋 何か用事かな？「〜のレポート追加して」「締切変更して」「〜終わった」「〜消して」など何でも話しかけてね！")
            return

        if clean_content.lower() in ["キャンセル", "cancel", "やめる", "とりけし", "取り消し"]:
            if has_active_draft:
                clear_user_session(user_id)
                await message.reply("❌ タスクの追加をキャンセルしました。")
                return

        async with message.channel.typing():
            try:
                loop = asyncio.get_running_loop()
                api_key = CONFIG.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY")

                # 直前までの会話履歴を取得し、今回のユーザー発言を履歴に追加
                prev_history = get_chat_history(user_id)
                add_chat_history(user_id, "user", clean_content)

                res = await loop.run_in_executor(None, analyze_dialog_with_gemini, user_id, clean_content, api_key, prev_history)
                action = res.get("action", "chat")
                model_used = res.get("_model_used", "Gemini")

                # Handle ACTION: ADD
                if action == "add":
                    is_ready = res.get("is_ready", False)
                    draft = res.get("draft") or {}

                    if not is_ready:
                        user_sessions[user_id] = {"draft": draft, "updated_at": time.time()}
                        question = res.get("ask_question") or "締切は何月何日の何時頃でしょうか？（または『特にない』とお答えください）"
                        embed = discord.Embed(title="📝 情報を教えてください", description=question, color=0x3498db)
                        embed.set_footer(text="💡 キャンセルしたい場合は「キャンセル」と返信してください")
                        await message.reply(embed=embed)
                        add_chat_history(user_id, "assistant", question)
                        return

                    user_sessions[user_id] = {"draft": draft, "updated_at": time.time()}
                    title = draft.get("title") or "無題タスク"
                    subject = draft.get("subject") or "一般"
                    category = draft.get("category", "personal")
                    priority = draft.get("priority", "medium")
                    dl = draft.get("deadline")
                    memo = draft.get("memo")
                    is_default_dl = draft.get("is_default_deadline", False)

                    try:
                        dl_dt = datetime.strptime(dl, "%Y-%m-%dT%H:%M:%S")
                        dl_display = dl_dt.strftime("%Y年%m月%d日(%a) %H:%M")
                        if is_default_dl:
                            dl_display += "（仮設定・今週末）"
                    except Exception:
                        dl_display = dl or "未定"

                    embed = discord.Embed(
                        title="📋 【登録確認】以下の内容で追加しますか？",
                        description=f"**[{subject}]** {title}",
                        color=0x3498db
                    )
                    embed.add_field(name="⏰ 締切日時", value=dl_display, inline=True)
                    embed.add_field(name="🏷️ カテゴリー", value="📚 学業" if category == "academic" else "👤 自分", inline=True)
                    embed.add_field(name="🔥 優先度", value=priority.upper(), inline=True)
                    if memo and memo != "Discordより登録":
                        embed.add_field(name="📝 メモ", value=memo, inline=False)

                    if is_default_dl:
                        embed.set_footer(text=f"AI Brain: {model_used} | 💡 締切を変更したい場合は「明日の18時で」「来週月曜まで」などと返信してください")
                    else:
                        embed.set_footer(text=f"AI Brain: {model_used} | 下のボタンを押して確定してください")

                    view = TaskConfirmView(user_id=user_id, draft=draft, model_used=model_used)
                    sent_msg = await message.reply(embed=embed, view=view)
                    view.message = sent_msg
                    add_chat_history(user_id, "assistant", f"タスク『{title}』の登録確認カードを提示（締切: {dl_display}）")

                # Handle ACTION: UPDATE (edit existing task in-place without duplicating)
                elif action == "update":
                    clear_user_session(user_id)
                    target_id = res.get("target_task_id") or res.get("matched_task_id")
                    target_title = (res.get("target_task_title") or res.get("matched_task_title") or "").strip()
                    updates = res.get("updates") or {}
                    last_t = get_last_task(user_id)

                    updated_target = None
                    change_logs = []
                    with DATA_LOCK:
                        assignments = load_assignments()
                        if target_id:
                            updated_target = next((a for a in assignments if str(a.get("id")) == str(target_id)), None)
                        if not updated_target and target_title:
                            candidates = [
                                a for a in assignments
                                if a.get("status") != "submitted" and (
                                    a.get("title", "").strip() == target_title
                                    or target_title in a.get("title", "")
                                    or (len(a.get("title", "").strip()) >= 4 and a.get("title", "").strip() in target_title)
                                )
                            ]
                            if candidates:
                                candidates.sort(key=lambda x: x.get("createdAt") or "", reverse=True)
                                updated_target = candidates[0]
                        if not updated_target and not target_title and last_t and last_t.get("id"):
                            updated_target = next((a for a in assignments if str(a.get("id")) == str(last_t.get("id"))), None)

                        if updated_target:
                            def _fmt_dl(s):
                                try:
                                    return datetime.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S").strftime("%m/%d(%a) %H:%M")
                                except Exception:
                                    return str(s or "未定")

                            if updates.get("deadline"):
                                old_dl = updated_target.get("deadline")
                                new_dl = str(updates["deadline"]).strip()
                                if len(new_dl) == 16:
                                    new_dl += ":00"
                                if new_dl != old_dl:
                                    updated_target["deadline"] = new_dl
                                    change_logs.append(("⏰ 締切", f"{_fmt_dl(old_dl)} → **{_fmt_dl(new_dl)}**"))
                            if updates.get("title") and updates["title"] != updated_target.get("title"):
                                old_val = updated_target.get("title")
                                updated_target["title"] = updates["title"].strip()
                                change_logs.append(("📌 タイトル", f"{old_val} → **{updated_target['title']}**"))
                            if updates.get("subject") and updates["subject"] != updated_target.get("subject"):
                                old_val = updated_target.get("subject")
                                updated_target["subject"] = updates["subject"].strip()
                                change_logs.append(("📚 科目", f"{old_val} → **{updated_target['subject']}**"))
                            if updates.get("category") in ("academic", "personal") and updates["category"] != updated_target.get("category"):
                                updated_target["category"] = updates["category"]
                                change_logs.append(("🏷️ 分類", "📚 学業" if updates["category"] == "academic" else "👤 自分"))
                            if updates.get("priority") in ("high", "medium", "low") and updates["priority"] != updated_target.get("priority"):
                                updated_target["priority"] = updates["priority"]
                                change_logs.append(("🔥 優先度", updates["priority"].upper()))
                            if updates.get("memo") is not None and updates["memo"] != updated_target.get("memo"):
                                updated_target["memo"] = str(updates["memo"]).strip()
                                change_logs.append(("📝 メモ", updated_target["memo"]))

                            if change_logs:
                                save_assignments(assignments)
                                set_last_task(user_id, {**updated_target, "last_action": "updated"})
                                schedule_git_push(f"Update task via Discord: {updated_target.get('title')}", delay=3.0)

                    if updated_target and change_logs:
                        embed = discord.Embed(
                            title="✏️ タスクを更新しました！",
                            description=f"**[{updated_target.get('subject')}]** {updated_target.get('title')}",
                            color=0x3498db
                        )
                        for fname, fval in change_logs:
                            embed.add_field(name=fname, value=fval, inline=False)
                        embed.add_field(name="🌐 Webダッシュボード", value="[Task Radarを開く](https://fujitomo1123581321-byte.github.io/task-radar/)", inline=False)
                        embed.set_footer(text=f"AI Brain: {model_used} | Web同期完了")
                        await message.reply(embed=embed)
                        summary_changes = ", ".join([f"{n}: {v}" for n, v in change_logs])
                        add_chat_history(user_id, "assistant", f"タスク『[{updated_target.get('subject')}] {updated_target.get('title')}』を更新しました（{summary_changes}）")
                    elif updated_target and not change_logs:
                        await message.reply(f"💡 **[{updated_target.get('subject')}] {updated_target.get('title')}** はすでにその内容になっています！")
                    else:
                        await message.reply("🤔 変更したいタスクが見つかりませんでした。\n「未完了の課題を教えて」と聞いてタスク名を確認してみてください！")

                # Handle ACTION: DELETE
                elif action == "delete":
                    clear_user_session(user_id)
                    raw_ids = []
                    for mid in (res.get("matched_task_ids") or []):
                        if mid:
                            raw_ids.append(str(mid))
                    if res.get("target_task_id"):
                        raw_ids.append(str(res.get("target_task_id")))
                    if res.get("matched_task_id"):
                        raw_ids.append(str(res.get("matched_task_id")))
                    delete_id_set = set(raw_ids)
                    target_title = (res.get("target_task_title") or res.get("matched_task_title") or "").strip()
                    last_t = get_last_task(user_id)

                    deleted_targets = []
                    with DATA_LOCK:
                        assignments = load_assignments()
                        if delete_id_set:
                            deleted_targets = [a for a in assignments if str(a.get("id")) in delete_id_set]

                        if not deleted_targets and target_title and len(target_title) >= 3:
                            matches = [
                                a for a in assignments
                                if a.get("title", "").strip() == target_title
                                or target_title in a.get("title", "")
                            ]
                            if len(matches) == 1:
                                deleted_targets = matches

                        if not deleted_targets and not target_title and last_t and last_t.get("id"):
                            deleted_targets = [a for a in assignments if str(a.get("id")) == str(last_t.get("id"))]

                        if deleted_targets:
                            del_ids = {str(a.get("id")) for a in deleted_targets}
                            new_assignments = [a for a in assignments if str(a.get("id")) not in del_ids]
                            save_assignments(new_assignments)

                            # Permanently ignore any deleted LETUS tasks so auto-sync doesn't re-import them
                            cur_ignored = load_ignored_titles(force_remote=True)
                            ign_changed = False
                            for dt in deleted_targets:
                                if dt.get("moodleUid") or dt.get("submissionMethod") == "LETUS":
                                    if dt.get("title") and dt["title"] not in cur_ignored:
                                        cur_ignored.append(dt["title"])
                                        ign_changed = True
                                    if dt.get("moodleUid") and dt["moodleUid"] not in cur_ignored:
                                        cur_ignored.append(dt["moodleUid"])
                                        ign_changed = True
                            if ign_changed:
                                save_ignored_titles(cur_ignored)

                            if last_t and str(last_t.get("id")) in del_ids:
                                clear_last_task(user_id)

                            del_titles = [t.get("title", "無題") for t in deleted_targets]
                            schedule_git_push(f"Delete task(s) via Discord: {', '.join(del_titles)}", delay=3.0)

                    if deleted_targets:
                        def _fmt_del_dl(s):
                            try:
                                return datetime.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S").strftime("%m/%d %H:%M")
                            except Exception:
                                return str(s or "未定")
                        lines = [
                            f"• **[{t.get('subject', '一般')}]** {t.get('title', '無題')}（締切: {_fmt_del_dl(t.get('deadline'))}）"
                            for t in deleted_targets
                        ]
                        embed = discord.Embed(
                            title=f"🗑️ タスクを削除しました（{len(deleted_targets)}件）",
                            description="\n".join(lines),
                            color=0xe74c3c
                        )
                        embed.set_footer(text=f"AI Brain: {model_used} | Webダッシュボードに即時反映済み")
                        await message.reply(embed=embed)
                        add_chat_history(user_id, "assistant", f"タスクを削除しました: {', '.join(del_titles)}")
                    else:
                        await message.reply("🤔 削除したいタスクが特定できませんでした。\n「未完了の課題を教えて」で一覧をご確認のうえ、どのタスクを消すか教えてください！")

                # Handle ACTION: COMPLETE
                elif action == "complete":
                    clear_user_session(user_id)
                    matched_ids = res.get("matched_task_ids") or []
                    if not matched_ids and res.get("matched_task_id"):
                        matched_ids = [res.get("matched_task_id")]

                    completed_targets = []
                    with DATA_LOCK:
                        assignments = load_assignments()
                        if matched_ids:
                            for mid in matched_ids:
                                for a in assignments:
                                    if str(a.get("id")) == str(mid):
                                        if a.get("status") != "submitted":
                                            a["status"] = "submitted"
                                            a["completedAt"] = datetime.now(JST).isoformat()
                                            completed_targets.append(a)
                                        break

                        # Fallback if no target matched via ID: query by title (strict matching only)
                        if not completed_targets:
                            query = (res.get("matched_task_title") or "").strip()
                            if query and len(query) >= 3 and query not in ["確認", "完了", "タスク", "課題", "提出", "discord"]:
                                for a in assignments:
                                    t = a.get("title", "").strip()
                                    if a.get("status") != "submitted" and (t == query or (len(t) >= 4 and t in query)):
                                        a["status"] = "submitted"
                                        a["completedAt"] = datetime.now(JST).isoformat()
                                        completed_targets.append(a)
                                        break

                        if completed_targets:
                            save_assignments(assignments)
                            set_last_task(user_id, {**completed_targets[0], "last_action": "completed"})
                            titles = [t.get("title") for t in completed_targets]
                            schedule_git_push(f"Complete task(s) via Discord: {', '.join(titles)}", delay=3.0)

                    if completed_targets:
                        if len(completed_targets) == 1:
                            target = completed_targets[0]
                            embed = discord.Embed(
                                title="🎉 タスクを完了にしました！",
                                description=f"**[{target.get('subject')}]** {target.get('title')}\nお疲れ様でした！",
                                color=0xf1c40f
                            )
                        else:
                            items_str = "\n".join([f"• **[{t.get('subject')}]** {t.get('title')}" for t in completed_targets])
                            embed = discord.Embed(
                                title=f"🎉 {len(completed_targets)} 件のタスクを一括完了にしました！",
                                description=f"{items_str}\n\nお疲れ様でした！素晴らしいペースです！👏",
                                color=0xf1c40f
                            )
                        embed.set_footer(text=f"AI Brain: {model_used} | Webダッシュボードに即時反映済み")
                        await message.reply(embed=embed)
                        add_chat_history(user_id, "assistant", f"タスク完了: {', '.join(titles)}")
                    else:
                        await message.reply("🤔 完了にしたいタスクが見つかりませんでした。\n「未完了の課題を教えて」と聞いて名前を確認してみてください！")

                # Handle ACTION: COMPLETED_LIST
                elif action == "completed_list":
                    with DATA_LOCK:
                        assignments = load_assignments()
                    completed = [a for a in assignments if a.get("status") == "submitted"]
                    completed.sort(key=lambda x: x.get("completedAt") or x.get("deadline") or "", reverse=True)

                    embed = discord.Embed(title=f"🎉 完了済みの課題・タスク（全 {len(completed)} 件）", color=0x2ecc71)
                    if not completed:
                        embed.description = "まだ完了済みのタスクはありません。頑張りましょう！💪"
                    else:
                        lines = []
                        for idx, item in enumerate(completed[:8], 1):
                            subject = item.get("subject", "一般")
                            title = item.get("title", "無題")
                            comp_at = item.get("completedAt")
                            if comp_at:
                                try:
                                    dt = datetime.fromisoformat(comp_at)
                                    comp_txt = dt.strftime("%m/%d %H:%M 完了")
                                except Exception:
                                    comp_txt = "完了済み"
                            else:
                                comp_txt = "完了済み"
                            lines.append(f"**{idx}. [{subject}] {title}**\n   ✅ {comp_txt}")

                        embed.description = "\n\n".join(lines)
                        if len(completed) > 8:
                            embed.set_footer(text=f"他 {len(completed) - 8} 件の完了タスクがあります | Webダッシュボードで全件確認可能")

                    embed.add_field(name="🌐 ダッシュボード", value="[Task Radarを開く](https://fujitomo1123581321-byte.github.io/task-radar/)", inline=False)
                    await message.reply(embed=embed)
                    add_chat_history(user_id, "assistant", f"完了タスク一覧を提示（{len(completed)}件）")

                # Handle ACTION: LIST
                elif action == "list":
                    assignments = load_assignments()
                    uncompleted = [a for a in assignments if a.get("status") != "submitted"]
                    now_dt = datetime.now(JST).replace(tzinfo=None)

                    def parse_dl(item):
                        try:
                            return datetime.strptime(item.get("deadline", "9999-12-31T23:59:00"), "%Y-%m-%dT%H:%M:%S")
                        except Exception:
                            return datetime.max
                    uncompleted.sort(key=parse_dl)

                    embed = discord.Embed(title=f"📋 未完了の課題・タスク一覧（残り {len(uncompleted)} 件）", color=0x3498db)
                    if not uncompleted:
                        embed.description = "🎉 現在未完了のタスクはありません！素晴らしいです！"
                    else:
                        lines = []
                        for idx, item in enumerate(uncompleted[:8], 1):
                            dl_str = item.get("deadline")
                            remaining_txt = ""
                            try:
                                dl_dt = datetime.strptime(dl_str, "%Y-%m-%dT%H:%M:%S")
                                diff = dl_dt - now_dt
                                if diff.total_seconds() < 0:
                                    remaining_txt = "⚠️ 期限切れ"
                                elif diff.days == 0:
                                    hours = int(diff.seconds // 3600)
                                    mins = int((diff.seconds % 3600) // 60)
                                    remaining_txt = f"🚨 残り **{hours}時間{mins}分**"
                                else:
                                    remaining_txt = f"⏳ 残り **{diff.days}日**"
                                dl_formatted = dl_dt.strftime("%m/%d %H:%M")
                            except Exception:
                                dl_formatted = dl_str

                            subject = item.get("subject", "一般")
                            title = item.get("title", "無題")
                            memo_hint = f" ({item.get('memo')})" if item.get("memo") and item.get("memo") != "LETUSより自動同期" else ""
                            lines.append(f"**{idx}. [{subject}] {title}{memo_hint}**\n   締切: {dl_formatted} ({remaining_txt})")

                        embed.description = "\n\n".join(lines)
                        if len(uncompleted) > 8:
                            embed.set_footer(text=f"他 {len(uncompleted) - 8} 件のタスクがあります | Webダッシュボードで確認可能")

                    embed.add_field(name="🌐 ダッシュボード", value="[Task Radarを開く](https://fujitomo1123581321-byte.github.io/task-radar/)", inline=False)
                    await message.reply(embed=embed)
                    add_chat_history(user_id, "assistant", f"未完了タスク一覧を提示（{len(uncompleted)}件）")

                # Handle ACTION: SYNC
                elif action == "sync":
                    await message.reply("🔄 LETUSとカレンダーを同期しています...")
                    try:
                        import sync_letus
                        await loop.run_in_executor(None, sync_letus.fetch_and_sync)
                        await loop.run_in_executor(None, git_push_sync, "Auto-sync LETUS assignments via Discord")
                        await message.reply("✅ LETUSの最新課題を同期し、Webダッシュボードへ反映しました！")
                        add_chat_history(user_id, "assistant", "LETUS同期完了")
                    except Exception as e:
                        await message.reply(f"⚠️ 同期中にエラーが発生しました: {e}")

                # Handle ACTION: CANCEL
                elif action == "cancel":
                    clear_user_session(user_id)
                    clear_chat_history(user_id)
                    await message.reply("❌ タスクの追加をキャンセルしました。")

                # Handle ACTION: CHAT
                else:
                    tentative_draft = res.get("draft")
                    if tentative_draft and tentative_draft.get("title"):
                        user_sessions[user_id] = {"draft": tentative_draft, "updated_at": time.time()}

                    reply_text = res.get("reply_text") or "承知いたしました！"
                    embed = discord.Embed(description=reply_text, color=0x9b59b6)
                    embed.set_footer(text=f"AI Brain: {model_used}")
                    await message.reply(embed=embed)
                    add_chat_history(user_id, "assistant", reply_text)

            except Exception as e:
                print(f"[Error in message handler]: {e}")
                await message.reply(f"⚠️ 処理中にエラーが発生しました: {e}")

# -------------------------------------------------------------
# Slash / Text Commands
# -------------------------------------------------------------
@bot.command(name="help")
async def cmd_help(ctx):
    embed = discord.Embed(
        title="🤖 Task Radar AI Bot の使い方",
        description="自然言語で話しかけるだけで、課題の追加・完了・確認ができます！\n24時間クラウド対応。",
        color=0x3498db
    )
    embed.add_field(
        name="📝 タスクを追加する",
        value="・「明日の18時までに電磁気レポート提出」\n・「締めは土曜正午だけどできれば金曜中に原稿覚える」\n・ボタンでワンタップ確定！",
        inline=False
    )
    embed.add_field(
        name="✏️ タスクを変更・削除する",
        value="・「さっきの締切を金曜までにして」\n・「実験のタスク削除して」\n・「変更前のやつ消しといて」",
        inline=False
    )
    embed.add_field(name="✅ タスクを完了にする", value="・「ミニテスト4終わった」\n・「原稿完了」", inline=False)
    embed.add_field(name="📋 課題を確認する", value="・「直近の締切教えて」\n・「!list」\n・「完了した課題教えて」または「!done」", inline=False)
    embed.add_field(name="🔄 LETUSを同期する", value="・「LETUS同期して」または「!sync」", inline=False)
    embed.add_field(name="🌐 Webダッシュボード", value="[Task Radarを開く](https://fujitomo1123581321-byte.github.io/task-radar/)", inline=False)
    await ctx.send(embed=embed)

@bot.command(name="completed", aliases=["done"])
async def cmd_completed(ctx):
    with DATA_LOCK:
        assignments = load_assignments()
    completed = [a for a in assignments if a.get("status") == "submitted"]
    completed.sort(key=lambda x: x.get("completedAt") or x.get("deadline") or "", reverse=True)

    embed = discord.Embed(title=f"🎉 直近で完了したタスク一覧（最新 {min(8, len(completed))} 件）", color=0x2ecc71)
    if not completed:
        embed.description = "完了したタスクはまだありません。"
    else:
        lines = []
        for idx, item in enumerate(completed[:8], 1):
            subject = item.get("subject", "一般")
            title = item.get("title", "無題")
            comp_at = item.get("completedAt")
            if comp_at:
                try:
                    dt = datetime.fromisoformat(comp_at)
                    comp_txt = dt.strftime("%m/%d %H:%M 完了")
                except Exception:
                    comp_txt = "完了済み"
            else:
                comp_txt = "完了済み"
            lines.append(f"**{idx}. [{subject}] {title}**\n   ✅ {comp_txt}")
        embed.description = "\n\n".join(lines)
        if len(completed) > 8:
            embed.set_footer(text=f"他 {len(completed) - 8} 件の完了タスクがあります")
    embed.add_field(name="🌐 Webダッシュボード", value="[Task Radar](https://fujitomo1123581321-byte.github.io/task-radar/)", inline=False)
    await ctx.send(embed=embed)

@bot.command(name="list")
async def cmd_list(ctx):
    assignments = load_assignments()
    uncompleted = [a for a in assignments if a.get("status") != "submitted"]
    now_dt = datetime.now(JST).replace(tzinfo=None)

    def parse_dl(item):
        try:
            return datetime.strptime(item.get("deadline", "9999-12-31T23:59:00"), "%Y-%m-%dT%H:%M:%S")
        except Exception:
            return datetime.max
    uncompleted.sort(key=parse_dl)

    embed = discord.Embed(title=f"📋 未完了の課題・タスク一覧（{len(uncompleted)} 件）", color=0x3498db)
    if not uncompleted:
        embed.description = "🎉 未完了のタスクはありません！"
    else:
        lines = []
        for idx, item in enumerate(uncompleted[:8], 1):
            dl_str = item.get("deadline")
            try:
                dl_dt = datetime.strptime(dl_str, "%Y-%m-%dT%H:%M:%S")
                diff = dl_dt - now_dt
                if diff.total_seconds() < 0:
                    remaining_txt = "⚠️ 期限切れ"
                elif diff.days == 0:
                    hours = int(diff.seconds // 3600)
                    mins = int((diff.seconds % 3600) // 60)
                    remaining_txt = f"🚨 残り **{hours}時間{mins}分**"
                else:
                    remaining_txt = f"⏳ 残り **{diff.days}日**"
                dl_formatted = dl_dt.strftime("%m/%d %H:%M")
            except Exception:
                dl_formatted = dl_str
                remaining_txt = ""
            lines.append(f"**{idx}. [{item.get('subject', '一般')}] {item.get('title', '無題')}**\n   締切: {dl_formatted} ({remaining_txt})")
        embed.description = "\n\n".join(lines)
    embed.add_field(name="🌐 Webダッシュボード", value="[Task Radar](https://fujitomo1123581321-byte.github.io/task-radar/)", inline=False)
    await ctx.send(embed=embed)

@bot.command(name="sync")
async def cmd_sync(ctx):
    await ctx.send("🔄 LETUS同期を開始します...")
    try:
        import sync_letus
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, sync_letus.fetch_and_sync)
        await loop.run_in_executor(None, git_push_sync, "Sync LETUS assignments via !sync")
        await ctx.send("✅ LETUSの課題を同期し、Webダッシュボードへ反映しました！")
    except Exception as e:
        await ctx.send(f"⚠️ 同期中にエラーが発生しました: {e}")

# -------------------------------------------------------------
# Background Health Server for Render (Standard Threaded Pattern)
# -------------------------------------------------------------
import http.server
import threading

class HealthHandler(http.server.BaseHTTPRequestHandler):
    def _send_cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors()
        self.end_headers()

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._send_cors()
        self.end_headers()

    def do_GET(self):
        normalized_path = self.path.split("?")[0].rstrip("/")
        if normalized_path in ("/api/sync", "/api/sync/"):
            try:
                import sync_letus
                res = sync_letus.fetch_and_sync() or {}
                new_items = res.get("new_items", [])
                updated_count = res.get("updated_count", 0)
                if new_items or updated_count > 0:
                    git_push_sync(f"Sync LETUS assignments via /api/sync (New: {len(new_items)}, Updated: {updated_count})")
                resp = json.dumps({"status": "ok", "new_count": len(new_items), "updated_count": updated_count}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(resp)
                return
            except Exception as e:
                resp = json.dumps({"status": "error", "error": str(e)}, ensure_ascii=False).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(resp)
                return

        if normalized_path in ("/api/assignments", "/assignments.json"):
            with DATA_LOCK:
                assignments = load_assignments()
                enc_payload = crypto_vault.encrypt_json_data(assignments)
                resp = json.dumps(enc_payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp)))
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            self._send_cors()
            self.end_headers()
            self.wfile.write(resp)
            return

        if normalized_path in ("/api/vault", "/auth_vault.json"):
            vault_obj = crypto_vault.load_vault()
            resp = json.dumps(vault_obj, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp)))
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self._send_cors()
            self.end_headers()
            self.wfile.write(resp)
            return

        with DATA_LOCK:
            assignments = load_assignments()
            count = len(assignments)

        data = {
            "status": "online",
            "app": "Task Radar Discord AI Bot",
            "bot_user": bot.user.name if bot.user else "Starting...",
            "tasks_count": count,
            "timestamp": datetime.now(JST).isoformat()
        }
        resp = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(resp)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self._send_cors()
        self.end_headers()
        self.wfile.write(resp)

    def do_POST(self):
        if self.path in ("/api/set-calendar-url", "/api/set-calendar-url/"):
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len)
                payload = json.loads(body.decode("utf-8"))
                secret = payload.get("secret", "")
                expected_secret = "TASK_RADAR_SECURE_SYNC_2026"
                if secret != expected_secret and secret != CONFIG.get("discord_bot_token"):
                    self.send_response(403)
                    self._send_cors()
                    self.end_headers()
                    self.wfile.write(b'{"error": "Forbidden"}')
                    return

                new_url = payload.get("url", "").strip()
                if new_url and new_url.startswith("http"):
                    CONFIG["letus_calendar_url"] = new_url
                    url_file = os.path.join(BASE_DIR, "letus_url.txt")
                    with open(url_file, "w", encoding="utf-8") as f:
                        f.write(new_url)

                    # Trigger instant sync in background thread
                    def _run_bg_sync():
                        try:
                            import sync_letus
                            sync_res = sync_letus.fetch_and_sync() or {}
                            new_items = sync_res.get("new_items", [])
                            updated_count = sync_res.get("updated_count", 0)
                            if new_items or updated_count > 0:
                                git_push_sync(f"Auto-sync LETUS assignments (New: {len(new_items)}, Updated: {updated_count})")
                        except Exception as e:
                            print(f"[BG Sync Error] {e}")
                    threading.Thread(target=_run_bg_sync, daemon=True).start()

                    resp = json.dumps({"status": "ok", "message": "Calendar URL saved and background sync triggered"}, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self._send_cors()
                    self.end_headers()
                    self.wfile.write(resp)
                    return
                else:
                    self.send_response(400)
                    self._send_cors()
                    self.end_headers()
                    self.wfile.write(b'{"error": "Invalid URL"}')
                    return
            except Exception as e:
                resp = json.dumps({"status": "error", "error": str(e)}, ensure_ascii=False).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self._send_cors()
                self.end_headers()
                self.wfile.write(resp)
                return

        if self.path in ("/api/task-status", "/api/task-status/"):
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len)
                payload = json.loads(body.decode("utf-8"))

                # Support single task or batch items
                items_to_update = payload.get("items")
                if not items_to_update:
                    if "id" in payload:
                        items_to_update = [payload]
                    else:
                        items_to_update = []

                if not items_to_update:
                    self.send_response(400)
                    self._send_cors()
                    self.end_headers()
                    self.wfile.write(b'{"error": "Missing id/status or items list"}')
                    return

                with DATA_LOCK:
                    assignments = load_assignments(force_remote=True)
                    updated_targets = []

                    for item in items_to_update:
                        task_id = item.get("id")
                        new_status = item.get("status")
                        task_title = item.get("title")

                        target = None
                        if task_id:
                            for a in assignments:
                                if str(a.get("id")) == str(task_id):
                                    target = a
                                    break
                        if not target and task_title:
                            for a in assignments:
                                if a.get("title", "").strip() == str(task_title).strip():
                                    target = a
                                    break

                        if target:
                            changed = False
                            if "letusUrl" in item and item.get("letusUrl"):
                                clean_url = re.sub(r'([?&])action=editsubmission(&|$)', r'\1', item.get("letusUrl")).rstrip('?&')
                                target["letusUrl"] = clean_url
                                changed = True
                            if "letusSubmitted" in item:
                                target["letusSubmitted"] = item.get("letusSubmitted")
                                changed = True

                            if new_status:
                                # Safeguard: protect submitted tasks from accidental demotion to in_progress
                                if target.get("status") == "submitted" and new_status == "in_progress":
                                    print(f"[Task Status Protection] Protected submitted task '{target.get('title')}' from demotion to in_progress")
                                else:
                                    target["status"] = new_status
                                    if new_status == "submitted":
                                        target["completedAt"] = datetime.now(JST).isoformat()
                                    else:
                                        target["completedAt"] = None
                                    changed = True

                            if changed and target not in updated_targets:
                                updated_targets.append(target)

                    if updated_targets:
                        save_assignments(assignments)
                        summary_title = updated_targets[0].get('title', 'task')
                        schedule_git_push(f"Update {len(updated_targets)} task(s) status via Web: {summary_title}", delay=3.0)

                        resp = json.dumps({
                            "status": "ok",
                            "updated_count": len(updated_targets),
                            "items": [{"id": t.get("id"), "status": t.get("status"), "title": t.get("title")} for t in updated_targets]
                        }, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(resp)))
                        self._send_cors()
                        self.end_headers()
                        self.wfile.write(resp)
                        print(f"🌐 [Web Sync API] Successfully updated {len(updated_targets)} task(s) via Web")
                    else:
                        self.send_response(404)
                        self._send_cors()
                        self.end_headers()
                        self.wfile.write(b'{"error": "Task not found"}')
            except Exception as e:
                self.send_response(500)
                self._send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
        elif self.path in ("/api/task-delete", "/api/task-delete/"):
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len)
                payload = json.loads(body.decode("utf-8"))
                task_id = payload.get("id")
                title = payload.get("title", task_id)

                with DATA_LOCK:
                    assignments = load_assignments(force_remote=True)
                    target = next((a for a in assignments if str(a.get("id")) == str(task_id)), None)
                    moodle_uid = target.get("moodleUid") if target else None

                    new_assignments = [a for a in assignments if str(a.get("id")) != str(task_id)]
                    save_assignments(new_assignments)

                    # If this was a LETUS task, permanently ignore so auto-sync never resurrects it!
                    if moodle_uid or (target and target.get("submissionMethod") == "LETUS"):
                        cur_ignored = load_ignored_titles(force_remote=True)
                        changed = False
                        if title and title not in cur_ignored:
                            cur_ignored.append(title)
                            changed = True
                        if moodle_uid and moodle_uid not in cur_ignored:
                            cur_ignored.append(moodle_uid)
                            changed = True
                        if changed:
                            save_ignored_titles(cur_ignored)

                    schedule_git_push(f"Delete task '{title}' via Web", delay=3.0)

                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self._send_cors()
                self.end_headers()
                self.wfile.write(b'{"status": "ok", "action": "deleted"}')
                print(f"🌐 [Web Sync API] Task '{task_id}' deleted via Web")
            except Exception as e:
                self.send_response(500)
                self._send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))

        elif self.path in ("/api/task-ignore", "/api/task-ignore/"):
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len)
                payload = json.loads(body.decode("utf-8"))
                title = payload.get("title")
                task_id = payload.get("id")

                with DATA_LOCK:
                    assignments = load_assignments(force_remote=True)
                    target = next((a for a in assignments if str(a.get("id")) == str(task_id) or a.get("title") == title), None)
                    moodle_uid = target.get("moodleUid") if target else None

                    new_assignments = [a for a in assignments if a.get("title") != title and str(a.get("id")) != str(task_id)]
                    save_assignments(new_assignments)

                    # Persist both title and moodleUid in ignored_titles.json (committed to git so sync never resurrects it)
                    cur_ignored = load_ignored_titles(force_remote=True)
                    changed = False
                    if title and title not in cur_ignored:
                        cur_ignored.append(title)
                        changed = True
                    if moodle_uid and moodle_uid not in cur_ignored:
                        cur_ignored.append(moodle_uid)
                        changed = True
                    if changed:
                        save_ignored_titles(cur_ignored)

                    # Add to local config.json ignored_titles if present
                    cfg = load_config()
                    if "ignored_titles" not in cfg:
                        cfg["ignored_titles"] = []
                    if title and title not in cfg["ignored_titles"]:
                        cfg["ignored_titles"].append(title)
                        if os.path.exists(CONFIG_PATH):
                            try:
                                with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                                    json.dump(cfg, f, ensure_ascii=False, indent=2)
                            except Exception:
                                pass

                    schedule_git_push(f"Ignore task '{title}' via Web", delay=3.0)

                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self._send_cors()
                self.end_headers()
                self.wfile.write(b'{"status": "ok", "action": "ignored"}')
                print(f"🌐 [Web Sync API] Task '{title}' ignored via Web")
            except Exception as e:
                self.send_response(500)
                self._send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))

        elif self.path in ("/api/task-add", "/api/task-add/"):
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len)
                payload = json.loads(body.decode("utf-8"))
                task = payload.get("task") or payload
                
                title = task.get("title", "").strip()
                if not title:
                    self.send_response(400)
                    self._send_cors()
                    self.end_headers()
                    self.wfile.write(b'{"error": "Missing task title"}')
                    return

                if not task.get("id"):
                    task["id"] = "custom-" + datetime.now(JST).strftime("%Y%m%d%H%M%S")
                if not task.get("createdAt"):
                    task["createdAt"] = datetime.now(JST).isoformat()
                if not task.get("status"):
                    task["status"] = "not_started"

                with DATA_LOCK:
                    assignments = load_assignments(force_remote=True)
                    # Check for existing id
                    assignments = [a for a in assignments if str(a.get("id")) != str(task["id"])]
                    assignments.append(task)
                    save_assignments(assignments)
                    schedule_git_push(f"Add task via Web: {title}", delay=3.0)

                resp = json.dumps({"status": "ok", "action": "added", "task": task}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(resp)))
                self._send_cors()
                self.end_headers()
                self.wfile.write(resp)
                print(f"🌐 [Web Sync API] New task '{title}' added via Web")
            except Exception as e:
                self.send_response(500)
                self._send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))

        elif self.path in ("/api/task-update", "/api/task-update/"):
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len)
                payload = json.loads(body.decode("utf-8"))
                task = payload.get("task") or payload
                task_id = str(task.get("id", ""))

                if not task_id:
                    self.send_response(400)
                    self._send_cors()
                    self.end_headers()
                    self.wfile.write(b'{"error": "Missing task id"}')
                    return

                with DATA_LOCK:
                    assignments = load_assignments(force_remote=True)
                    target = None
                    for a in assignments:
                        if str(a.get("id")) == task_id:
                            target = a
                            break

                    if target:
                        # Update fields
                        for k in ("title", "subject", "deadline", "category", "priority", "memo", "submissionMethod", "status"):
                            if k in task and task[k] is not None:
                                target[k] = task[k]
                        if target.get("status") == "submitted" and not target.get("completedAt"):
                            target["completedAt"] = datetime.now(JST).isoformat()
                        elif target.get("status") != "submitted":
                            target["completedAt"] = None

                        save_assignments(assignments)
                        schedule_git_push(f"Update task '{target.get('title')}' details via Web", delay=3.0)

                        resp = json.dumps({"status": "ok", "action": "updated", "task": target}, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(resp)))
                        self._send_cors()
                        self.end_headers()
                        self.wfile.write(resp)
                        print(f"🌐 [Web Sync API] Task '{target.get('title')}' updated via Web")
                    else:
                        self.send_response(404)
                        self._send_cors()
                        self.end_headers()
                        self.wfile.write(b'{"error": "Task not found"}')
            except Exception as e:
                self.send_response(500)
                self._send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))

        elif self.path in ("/api/update-vault", "/api/update-vault/"):
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len)
                payload = json.loads(body.decode("utf-8"))

                with DATA_LOCK:
                    current_vault = crypto_vault.load_vault()
                    if not current_vault or payload.get("key_id") != current_vault.get("key_id") or not payload.get("user_wrapped_key"):
                        self.send_response(400)
                        self._send_cors()
                        self.end_headers()
                        self.wfile.write(b'{"error": "Invalid key_id or missing user_wrapped_key"}')
                        return

                    if payload.get("user_salt"):
                        current_vault["user_salt"] = payload["user_salt"]
                    if payload.get("user_iterations"):
                        current_vault["user_iterations"] = payload["user_iterations"]
                    current_vault["user_wrapped_key"] = payload["user_wrapped_key"]
                    crypto_vault.save_vault(current_vault)

                    save_assignments(load_assignments())
                    schedule_git_push("Update passcode vault via Web", delay=2.0)

                resp = json.dumps({"status": "ok"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(resp)))
                self._send_cors()
                self.end_headers()
                self.wfile.write(resp)
                print("🔐 [Web Sync API] Passcode vault updated via Web")
            except Exception as e:
                self.send_response(500)
                self._send_cors()
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))

        else:
            self.send_response(404)
            self._send_cors()
            self.end_headers()
            self.wfile.write(b'{"error": "Endpoint not found"}')

    def log_message(self, format, *args):
        # Suppress noisy health ping access logs
        pass

def start_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = http.server.ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    print(f"🌐 [Cloud Server] Multi-threaded health check listener active on 0.0.0.0:{port}")

def start_self_ping():
    """Background keep-alive daemon: pings public health endpoint every 5 min to prevent 15-min free tier spin-down"""
    def _ping_loop():
        time.sleep(45)  # Wait for startup to complete
        app_url = os.environ.get("RENDER_EXTERNAL_URL") or "https://task-radar-us.onrender.com"
        ping_target = f"{app_url.rstrip('/')}/health"
        print(f"🔄 [Keep-Alive Engine] Active self-ping configured for {ping_target} (every 5 min)")

        while True:
            try:
                req = urllib.request.Request(
                    ping_target,
                    headers={"User-Agent": "TaskRadarInternalKeepAlive/1.0"}
                )
                with urllib.request.urlopen(req, timeout=20) as res:
                    if res.status == 200:
                        pass
            except Exception as e:
                print(f"[Keep-Alive Engine Notice] Ping attempt: {e}")
            time.sleep(300)  # 5 minutes

    t = threading.Thread(target=_ping_loop, daemon=True)
    t.start()

# -------------------------------------------------------------
# Main Runner
# -------------------------------------------------------------
def main():
    token = CONFIG.get("discord_bot_token") or os.environ.get("DISCORD_BOT_TOKEN")
    if not token:
        print("Error: 'discord_bot_token' is missing in config.json or environment variables.")
        sys.exit(1)

    # 0. Sync assignments with remote GitHub repository on startup
    try:
        load_assignments(force_remote=True)
        print("[Startup] Synchronized assignments with remote GitHub master.")
    except Exception as e:
        print(f"[Startup Warning] Remote sync failed: {e}")

    # 1. Start background web server for Render port check
    start_health_server()

    # 2. Start internal keep-alive engine (pings public URL every 8 min to prevent sleep)
    start_self_ping()

    # 3. Run standard Discord Bot (discord.py manages event loop & automatic backoff)
    print("Starting Discord AI Bot with standard bot.run()...")
    bot.run(token)

if __name__ == "__main__":
    main()
