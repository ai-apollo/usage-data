#!/usr/bin/env python3
# AIレート制限ウィジェット用データ (usage-data.json) の更新スクリプト
# 作成: モカ 2026-11-29
#
# やること:
# - `subscription-status overview` を実行し、Muse の週間使用量・リセット時刻・
#   追加トークン残量・プラン終了予定を抜き出して usage-data.json を書き換える。
# - Grok は、この VM にログイン済みの Grok CLI を tmux 上で起動して /usage を開き、
#   CLI 自身のログ（~/.grok/logs/unified.jsonl）に記録される credits config
#   （creditUsagePercent と週間期間の終了=リセット時刻）を読む（2026-12-02 検証済み）。
#   取得に失敗したら Grok の行は status: "unavailable" のままにする（数字は入れない）。
# - ChatGPT(Codex) は、Mac 上の Codex セッション記録（~/.codex/sessions の
#   rollout jsonl に残る rate_limits）に SSH で読みに行く（2026-12-02 検証済み）。
#   週間ウィンドウ（10080分）の used_percent と resets_at を使う。
#   取得に失敗したら status: "unavailable" にし、数字は入れない。
# - Google Colab は、この VM の Colab CLI（~/workspace/colab-cli/colab usage）で
#   残りコンピュートユニット（CU）を読む。取得後はセッションが残っていないことも確認する。
# - Tripo は自動取得しない。本人が契約しているのは Tripo Studio の Pro プラン
#   （月3,000クレジット）で、Studio のクレジットと API プラットフォームのクレジットは
#   別会計（公式ヘルプで確認済み）。API の残高取得（GET /v3/account/balance）は
#   API 側プールの残高しか返さず、Studio 残高は返さない。Studio 残高をプログラムで
#   定期取得できる公開経路はないため、JSON には status: "unavailable" と理由だけを
#   入れる。数字は入れない（2026-12-02 調査）。
# - Gemini は自動取得しない（サブスク使用量の公開された取得手段がないため）。
#   JSON には status: "unavailable" と理由だけを入れる。数字は入れない。
# - Claudeの抜き出しに失敗したら、既存の usage-data.json は上書きせず、終了コード1で
#   終わる（古い数字を新しいものと偽らないため）。

import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
HERE = Path(__file__).resolve().parent
OUT = HERE / "usage-data.json"

GROK_BIN = Path.home() / ".grok" / "bin" / "grok"
GROK_LOG = Path.home() / ".grok" / "logs" / "unified.jsonl"
GROK_TMUX_SESSION = "grok-usage-fetch"

COLAB_BIN = Path.home() / "workspace" / "colab-cli" / "colab"

MAC_SSH = [
    "ssh",
    "-o", "ProxyCommand=python3 /home/hatch/workspace/ssh-relay/relay.py %h %p",
    "-o", "UserKnownHostsFile=/home/hatch/.ssh/known_hosts",
    "-o", "ConnectTimeout=40",
    "-o", "BatchMode=yes",
    "-i", "/home/hatch/.ssh/id_ed25519",
    "apollo@100.83.22.93",
]

# Mac 上で Codex の最新 rate_limits を探して JSON で返すリモートスクリプト
CODEX_REMOTE_PY = r"""
import glob, json, os, sys
files = sorted(
    glob.glob(os.path.expanduser("~/.codex/sessions/**/*.jsonl"), recursive=True),
    key=os.path.getmtime,
)
for f in reversed(files[-15:]):
    try:
        lines = open(f, encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        continue
    for line in reversed(lines):
        if "rate_limits" not in line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        p = d.get("payload") or {}
        rl = p.get("rate_limits") or (p.get("info") or {}).get("rate_limits")
        if rl:
            print(json.dumps({"ts": d.get("timestamp"), "rate_limits": rl}))
            sys.exit(0)
sys.exit(1)
"""


def parse_jst_datetime(text, now):
    # "Dec 3 at 3:01 PM" のような表記を、その年（過ぎていれば翌年）のJST日時として解釈する
    m = re.match(r"(\w{3}) (\d{1,2}) at (\d{1,2}):(\d{2}) ([AP]M)", text.strip())
    if not m:
        return None
    mon, day, hh, mm, ampm = m.groups()
    base = datetime.strptime(
        f"{mon} {day} {now.year} {hh}:{mm} {ampm}", "%b %d %Y %I:%M %p"
    ).replace(tzinfo=JST)
    if base < now - timedelta(days=1):
        base = base.replace(year=now.year + 1)
    return base


def tokens_left_text(raw):
    # "2.9B tokens" -> "約29億トークン" / "850M tokens" -> "約8.5億トークン"
    m = re.match(r"([\d.]+)\s*([BMK]?)", raw.strip())
    if not m:
        return raw.strip()
    val = float(m.group(1))
    unit = m.group(2)
    if unit == "B":
        oku = val * 10
    elif unit == "M":
        oku = val / 100
    elif unit == "K":
        oku = val / 100000
    else:
        return raw.strip()
    if oku >= 1:
        return f"約{oku:g}億トークン"
    return f"約{oku * 10000:g}万トークン"


def _latest_grok_config():
    # Grok CLI のログから最新の credits config を返す: (取得時刻, config) / 無ければ None
    try:
        lines = GROK_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if "billing: fetched credits config" not in line:
            continue
        try:
            d = json.loads(line)
            ts = datetime.fromisoformat(d["ts"].replace("Z", "+00:00"))
            return ts, d["ctx"]["config"]
        except Exception:
            continue
    return None


def fetch_grok():
    # ログイン済み Grok CLI を tmux で起動し /usage を開かせて、CLI がログに書く
    # credits config から週間使用率とリセット時刻（期間終了）を取る。
    # 失敗したら None（呼び出し側で unavailable のままにする）。
    if not GROK_BIN.exists():
        return None
    start = datetime.now(timezone.utc)

    def tmux(*args):
        return subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=15)

    try:
        tmux("kill-session", "-t", GROK_TMUX_SESSION)
        subprocess.run(
            ["tmux", "new-session", "-d", "-s", GROK_TMUX_SESSION,
             "-x", "200", "-y", "50", f"cd /tmp && {GROK_BIN}"],
            capture_output=True, text=True, timeout=15, check=True,
        )
        deadline = time.time() + 40
        ready = False
        while time.time() < deadline:
            r = tmux("capture-pane", "-t", GROK_TMUX_SESSION, "-p")
            if "❯" in (r.stdout or ""):
                ready = True
                break
            time.sleep(1)
        if not ready:
            return None
        tmux("send-keys", "-t", GROK_TMUX_SESSION, "/usage", "Enter")
        deadline = time.time() + 60
        while time.time() < deadline:
            got = _latest_grok_config()
            if got and got[0] > start - timedelta(seconds=5):
                cfg = got[1]
                pct = cfg.get("creditUsagePercent")
                end = (cfg.get("currentPeriod") or {}).get("end")
                if pct is None or not end:
                    return None
                reset_dt = datetime.fromisoformat(
                    end.replace("Z", "+00:00")
                ).astimezone(JST)
                return {
                    "id": "grok",
                    "name": "Grok",
                    "status": "ok",
                    "weeklyUsedPercent": int(round(float(pct))),
                    "weeklyResetAt": reset_dt.isoformat(),
                }
            time.sleep(1)
        return None
    except Exception:
        return None
    finally:
        try:
            tmux("kill-session", "-t", GROK_TMUX_SESSION)
        except Exception:
            pass


def fetch_codex():
    # Mac の Codex セッション記録から週間レート制限を読む。
    # 失敗したら None（呼び出し側で unavailable にする。古い数字の使い回しはしない）。
    try:
        proc = subprocess.run(
            [*MAC_SSH, "python3", "-"],
            input=CODEX_REMOTE_PY,
            capture_output=True, text=True, timeout=150,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        got = json.loads(proc.stdout.strip().splitlines()[-1])
        rl = got.get("rate_limits") or {}
        windows = [w for w in (rl.get("primary"), rl.get("secondary")) if w]
        weekly = None
        for w in windows:
            if w.get("window_minutes") == 10080:
                weekly = w
                break
        if weekly is None:
            return None
        pct = weekly.get("used_percent")
        resets = weekly.get("resets_at")
        if pct is None or not resets:
            return None
        reset_dt = datetime.fromtimestamp(int(resets), timezone.utc).astimezone(JST)
        svc = {
            "id": "codex",
            "name": "ChatGPT / Codex",
            "status": "ok",
            "weeklyUsedPercent": int(round(float(pct))),
            "weeklyResetAt": reset_dt.isoformat(),
        }
        ts = got.get("ts")
        if ts:
            try:
                obs = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(JST)
                svc["rateLimitObservedAt"] = obs.isoformat()
            except Exception:
                pass
        if rl.get("plan_type"):
            svc["planType"] = rl["plan_type"]
        return svc
    except Exception:
        return None


def fetch_colab():
    # Colab CLI で残り CU を読む。失敗したら None。
    # 取得後にセッションが残っていないことも確認する（残っていたら標準エラーに記録）。
    if not COLAB_BIN.exists():
        return None
    try:
        proc = subprocess.run(
            [str(COLAB_BIN), "usage"],
            capture_output=True, text=True, timeout=120,
        )
        m = re.search(r"Current balance:\s*([\d.]+)\s*compute units", proc.stdout or "")
        if not m:
            return None
        raw = m.group(1)
        try:
            sess = subprocess.run(
                [str(COLAB_BIN), "sessions"],
                capture_output=True, text=True, timeout=120,
            )
            if "No active sessions" not in (sess.stdout or ""):
                print("警告: Colab にアクティブなセッションが残っている", file=sys.stderr)
        except Exception:
            pass
        return {
            "id": "colab",
            "name": "Google Colab",
            "status": "ok",
            "balanceCU": float(raw),
            "balanceText": f"残り {raw} CU",
        }
    except Exception:
        return None


def main():
    now = datetime.now(JST)
    proc = subprocess.run(
        ["subscription-status", "overview"],
        capture_output=True, text=True, timeout=120,
    )
    brief = proc.stdout or ""
    if proc.returncode != 0 or not brief:
        print("subscription-status overview の取得に失敗", file=sys.stderr)
        return 1

    m_used = re.search(r"Usage:\s*(\d+)%\s*of weekly limit", brief)
    m_reset = re.search(r"Weekly limit resets\s+(.+?)\s*JST", brief)
    m_extra = re.search(r"Additional tokens:\s*(\d+)% used\s*\(([^)]+)\)", brief)
    m_expire = re.search(r"will expire on\s+(\w{3} \d{1,2} at [\d:]+ [AP]M)\s+JST", brief)

    if not (m_used and m_reset):
        print("使用量またはリセット時刻を抜き出せなかったため、JSONは更新しない", file=sys.stderr)
        return 1

    reset_dt = parse_jst_datetime(m_reset.group(1), now)
    if reset_dt is None:
        print("リセット時刻の解釈に失敗したため、JSONは更新しない", file=sys.stderr)
        return 1

    claude = {
        "id": "Muse",
        "name": "Muse",
        "status": "ok",
        "weeklyUsedPercent": int(m_used.group(1)),
        "weeklyResetAt": reset_dt.isoformat(),
    }
    if m_extra:
        left = m_extra.group(2).replace(" tokens left", "").replace(" left", "")
        claude["extraTokensUsedPercent"] = int(m_extra.group(1))
        claude["extraTokensLeftText"] = tokens_left_text(left)
    if m_expire:
        expire_dt = parse_jst_datetime(m_expire.group(1), now)
        if expire_dt is not None:
            claude["planExpiresAt"] = expire_dt.isoformat()

    grok = fetch_grok()
    if grok is None:
        grok = {
            "id": "grok",
            "name": "Grok",
            "status": "unavailable",
            "reason": "自動取得に失敗（ログイン済みGrok CLIの/usageから取得できなかった。推測値は入れない）",
        }

    codex = fetch_codex()
    if codex is None:
        codex = {
            "id": "codex",
            "name": "ChatGPT / Codex",
            "status": "unavailable",
            "reason": "自動取得に失敗（Macへ接続できなかった、またはCodexの週間レート制限の記録が見つからなかった。推測値は入れない）",
        }

    colab = fetch_colab()
    if colab is None:
        colab = {
            "id": "colab",
            "name": "Google Colab",
            "status": "unavailable",
            "reason": "自動取得に失敗（Colab CLIで残りCUを取得できなかった。推測値は入れない）",
        }

    data = {
        "generatedAt": now.isoformat(),
        "services": [
            claude,
            grok,
            codex,
            colab,
            {
                "id": "tripo",
                "name": "Tripo",
                "status": "unavailable",
                "reason": "StudioのクレジットはAPIと別会計で、Studio残高を自動取得できる公開経路がない（API残高は別プール）",
            },
            {
                "id": "gemini",
                "name": "Gemini",
                "status": "unavailable",
                "reason": "サブスク使用量の公開された取得手段なし",
            },
        ],
    }

    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(OUT)
    print(f"updated: {OUT}")
    print(json.dumps(data, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
