"""Conflict-free JSON state sync for GitHub Actions workflows (enqueue & process modes)."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
PENDING_PATH = ROOT / "data" / "pending_comments.json"
PLAYLISTS_PATH = ROOT / "data" / "playlists_cache.json"
HISTORY_PATH = ROOT / "data" / "history_db.json"
LOCAL_DB_PATH = ROOT / "data" / "local_db.json"


def _run(cmd: List[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, check=check)


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _read_head_json(rel_path: str, default: Any) -> Any:
    r = _run(["git", "show", f"HEAD:{rel_path}"], check=False)
    if r.returncode != 0:
        return default
    try:
        return json.loads(r.stdout)
    except Exception:
        return default


def _key(it: Dict[str, Any]) -> Tuple[str, str]:
    return (str(it.get("platform", "")), str(it.get("video_id", "")))


def _merge_dict_deep(base: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in incoming.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge_dict_deep(out[k], v)
        elif isinstance(v, list) and isinstance(out.get(k), list):
            seen = {json.dumps(x, sort_keys=True, ensure_ascii=False) for x in out[k]}
            merged = list(out[k])
            for item in v:
                sig = json.dumps(item, sort_keys=True, ensure_ascii=False)
                if sig not in seen:
                    seen.add(sig)
                    merged.append(item)
            out[k] = merged
        else:
            out[k] = v
    return out


def sync_state(mode: str, commit_msg: str) -> None:
    head_pending_doc = _read_head_json("data/pending_comments.json", {"brand": "Psyche Archive", "pending": []})
    local_pending_doc = _read_json(PENDING_PATH, {"brand": "Psyche Archive", "pending": []})

    head_keys: Set[Tuple[str, str]] = {_key(x) for x in head_pending_doc.get("pending", [])}
    local_map: Dict[Tuple[str, str], Dict[str, Any]] = {_key(x): x for x in local_pending_doc.get("pending", [])}

    added_items = [it for k, it in local_map.items() if k not in head_keys]
    removed_keys = {k for k in head_keys if k not in local_map}
    local_retries = {k: int(it.get("retry_count", 0)) for k, it in local_map.items()}
    local_alerts = dict(local_pending_doc.get("perm_alerted_at") or {})

    local_playlists = _read_json(PLAYLISTS_PATH, None)
    local_history = _read_json(HISTORY_PATH, None)
    local_db = _read_json(LOCAL_DB_PATH, None)

    for attempt in range(1, 5):
        _run(["git", "rebase", "--abort"], check=False)
        _run(["git", "fetch", "origin", "main"], check=True)
        _run(["git", "reset", "--hard", "origin/main"], check=True)

        # Apply pending_comments delta onto latest origin/main
        remote_pending_doc = _read_json(PENDING_PATH, {"brand": "Psyche Archive", "pending": [], "perm_alerted_at": {}})
        remote_pending: List[Dict[str, Any]] = list(remote_pending_doc.get("pending", []))
        remote_keys: Set[Tuple[str, str]] = {_key(x) for x in remote_pending}

        if mode == "enqueue":
            for it in added_items:
                if _key(it) not in remote_keys:
                    remote_pending.append(it)
                    remote_keys.add(_key(it))
        elif mode == "process":
            new_pending: List[Dict[str, Any]] = []
            for it in remote_pending:
                k = _key(it)
                if k in removed_keys:
                    continue
                if k in local_retries and local_retries[k] > int(it.get("retry_count", 0)):
                    it["retry_count"] = local_retries[k]
                new_pending.append(it)
            remote_pending = new_pending
            alerts = dict(remote_pending_doc.get("perm_alerted_at") or {})
            alerts.update(local_alerts)
            remote_pending_doc["perm_alerted_at"] = alerts

        remote_pending_doc["pending"] = remote_pending
        PENDING_PATH.parent.mkdir(parents=True, exist_ok=True)
        PENDING_PATH.write_text(json.dumps(remote_pending_doc, indent=2, ensure_ascii=False), encoding="utf-8")

        files_to_add = ["data/pending_comments.json"]
        if mode == "enqueue":
            if local_playlists is not None:
                remote_pl = _read_json(PLAYLISTS_PATH, {"brand": "Psyche Archive", "playlists": {}})
                merged_pl = _merge_dict_deep(remote_pl, local_playlists)
                PLAYLISTS_PATH.write_text(json.dumps(merged_pl, indent=2, ensure_ascii=False), encoding="utf-8")
                files_to_add.append("data/playlists_cache.json")
            if local_history is not None:
                remote_hist = _read_json(HISTORY_PATH, {})
                merged_hist = _merge_dict_deep(remote_hist, local_history)
                HISTORY_PATH.write_text(json.dumps(merged_hist, indent=2, ensure_ascii=False), encoding="utf-8")
                files_to_add.append("data/history_db.json")
            if local_db is not None:
                remote_db = _read_json(LOCAL_DB_PATH, {})
                merged_db = _merge_dict_deep(remote_db, local_db)
                LOCAL_DB_PATH.write_text(json.dumps(merged_db, indent=2, ensure_ascii=False), encoding="utf-8")
                files_to_add.append("data/local_db.json")
        elif mode == "process" and local_db is not None:
            remote_db = _read_json(LOCAL_DB_PATH, {})
            if local_db.get("commented_ids"):
                merged_cids = list(dict.fromkeys(list(local_db.get("commented_ids", [])) + list(remote_db.get("commented_ids", []))))[:1000]
                remote_db["commented_ids"] = merged_cids
                LOCAL_DB_PATH.write_text(json.dumps(remote_db, indent=2, ensure_ascii=False), encoding="utf-8")
                files_to_add.append("data/local_db.json")

        _run(["git", "add", *files_to_add], check=True)
        diff = _run(["git", "diff", "--staged", "--quiet"], check=False)
        if diff.returncode == 0:
            print("No state changes to push.")
            return

        _run(["git", "commit", "-m", commit_msg], check=True)
        push = _run(["git", "push", "origin", "main"], check=False)
        if push.returncode == 0:
            print(f"Synced state ({mode}) to origin/main on attempt {attempt}.")
            return
        print(f"Push attempt {attempt} failed, retrying: {push.stderr.strip()[:200]}")
        time.sleep(attempt * 4)

    raise RuntimeError("Failed to push git state after 4 attempts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["enqueue", "process"], required=True)
    parser.add_argument("--message", required=True)
    args = parser.parse_args()
    sync_state(args.mode, args.message)
