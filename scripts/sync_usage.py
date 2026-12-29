#!/usr/bin/env python3
"""Read-only aggregated token usage sync for Dukko/ai-usage-tracker (v0.1.1).

Reads local Antigravity (and optionally Hermes / Mistral Vibe) usage logs in
read-only mode, aggregates strictly numeric daily counters by (day, model),
and posts them to POST /api/ingest.

Never reads or transmits prompt/response text. Never hardcodes secrets.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import pathlib
import platform
import re
import signal
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Tuple

DEFAULT_URL = "https://tokens-m1n.exe.xyz"
DEFAULT_INTERVAL_MINUTES = 60
DEFAULT_DAYS = 30
MAX_ROWS = 100_000
MAX_PAYLOAD_BYTES = 8 * 1024 * 1024  # 8 MiB hard limit in Dukko/ai-usage-tracker v0.1.1
MAX_MODEL_LEN = 300
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_STOP_REQUESTED = False


def _handle_stop(signum: int, frame: Any) -> None:
    global _STOP_REQUESTED
    _STOP_REQUESTED = True


def default_source_name() -> str:
    system = platform.system().lower()
    if system == "windows":
        release = platform.release()
        if release == "10" or release == "11":
            # Python reports Windows 11 as release '10' on older builds, check build >= 22000
            try:
                build = int(platform.version().split(".")[-1])
                if build >= 22000:
                    return "antigravity-win11"
            except (ValueError, IndexError):
                pass
        return f"antigravity-win{release}" if release else "antigravity-windows"
    if system == "darwin":
        return "antigravity-macos"
    return "antigravity-linux"


def config_dir() -> pathlib.Path:
    home = pathlib.Path.home()
    return home / ".config" / "ai-usage-tracker"


def load_config(path: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    candidates: List[pathlib.Path] = []
    if path is not None:
        candidates.append(path)
    candidates.append(config_dir() / "config.json")
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(pathlib.Path(appdata) / "ai-usage-tracker" / "config.json")

    for cfg_path in candidates:
        if cfg_path.is_file():
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError):
                continue
    return {}


def load_token(token_file: Optional[pathlib.Path] = None) -> Optional[str]:
    env_tok = os.environ.get("TRACKER_PUSH_TOKEN", "").strip()
    if env_tok:
        return env_tok

    candidates: List[pathlib.Path] = []
    if token_file is not None:
        candidates.append(token_file)
    candidates.append(config_dir() / "token")
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(pathlib.Path(appdata) / "ai-usage-tracker" / "token")

    for candidate in candidates:
        if candidate.is_file():
            try:
                tok = candidate.read_text(encoding="utf-8").strip()
                if tok:
                    return tok
            except OSError:
                continue
    return None


def state_path() -> pathlib.Path:
    return config_dir() / "state.json"


def load_state() -> Dict[str, Any]:
    p = state_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state: Dict[str, Any], path: Optional[pathlib.Path] = None) -> None:
    p = path or state_path()
    tmp = p.parent / f".{p.name}.{os.getpid()}.tmp"
    payload = json.dumps(state, indent=2)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        for attempt in range(3):
            try:
                os.replace(tmp, p)
                return
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.05)
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def should_skip_throttled(
    interval_minutes: int, state: Dict[str, Any], now: Optional[float] = None
) -> bool:
    current = time.time() if now is None else now
    try:
        last_sync = float(state.get("last_sync_ts", 0))
    except (ValueError, TypeError):
        return False
    return last_sync > 0 and (current - last_sync) < interval_minutes * 60


def _safe_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        n = int(float(value))
        return n if n > 0 else 0
    except (ValueError, TypeError):
        return 0


def _safe_float(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        n = float(value)
        return n if math.isfinite(n) and n > 0 else 0.0
    except (ValueError, TypeError):
        return 0.0


def _normalize_day(value: Any, fallback_ts: Optional[float] = None) -> Optional[str]:
    if isinstance(value, str):
        s = value.strip()
        if len(s) == 10 and DATE_RE.match(s):
            try:
                dt.date.fromisoformat(s)
                return s
            except ValueError:
                return None
        try:
            parsed = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%d")
        except ValueError:
            pass
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        ts = float(value)
        if math.isfinite(ts):
            # Heuristic: milliseconds vs seconds
            if ts > 1_000_000_000_000:
                ts /= 1000.0
            if 1_000_000_000 <= ts <= 4_102_444_800:
                return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")

    if fallback_ts is not None:
        return dt.datetime.fromtimestamp(fallback_ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")
    return None


def _truncate_utf8(text: str, max_bytes: int) -> str:
    return text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def _normalize_model(prefix: str, raw_model: Any) -> str:
    if isinstance(raw_model, str):
        m = raw_model.strip()
    else:
        m = ""
    if not m:
        m = "unknown"
    if not m.startswith(f"{prefix}/"):
        m = f"{prefix}/{m}"
    return _truncate_utf8(m, MAX_MODEL_LEN)


def _pick_first(mapping: Dict[str, Any], keys: Iterable[str]) -> Any:
    for k in keys:
        if k in mapping and mapping[k] is not None:
            return mapping[k]
    return None


def _extract_usage_from_dict(
    obj: Dict[str, Any],
    prefix: str,
    fallback_ts: float,
    parent_model: Optional[str] = None,
    parent_day: Optional[str] = None,
    source_scope: Optional[str] = None,
) -> Optional[Tuple[str, str, int, int, int, int, int, float, Optional[str]]]:
    """Extract strictly numeric usage counters from a JSON object (no text content)."""
    usage_obj: Optional[Dict[str, Any]] = None
    for key in (
        "usageMetadata",
        "usage_metadata",
        "usage",
        "token_usage",
        "tokenUsage",
        "metrics",
    ):
        cand = obj.get(key)
        if isinstance(cand, dict):
            usage_obj = cand
            break

    source = usage_obj if usage_obj is not None else obj

    inp = _pick_first(
        source,
        (
            "promptTokenCount",
            "prompt_tokens",
            "input_tokens",
            "inputTokens",
            "input",
        ),
    )
    out = _pick_first(
        source,
        (
            "candidatesTokenCount",
            "completion_tokens",
            "output_tokens",
            "outputTokens",
            "output",
        ),
    )
    cache_read = _pick_first(
        source,
        (
            "cachedContentTokenCount",
            "cache_read_input_tokens",
            "cacheReadInputTokens",
            "cache_read_tokens",
            "cache_read",
            "cacheRead",
        ),
    )
    cache_write = _pick_first(
        source,
        (
            "cache_creation_input_tokens",
            "cacheCreationInputTokens",
            "cache_write_tokens",
            "cache_write",
            "cacheWrite",
        ),
    )
    cost = _pick_first(source, ("cost_usd", "costUsd", "total_cost_usd", "cost"))
    requests = _pick_first(source, ("requests", "request_count"))

    # Require at least one explicit token/cost key so we don't emit empty noise records.
    if all(v is None for v in (inp, out, cache_read, cache_write, cost)):
        return None

    inp_i = _safe_int(inp)
    out_i = _safe_int(out)
    cr_i = _safe_int(cache_read)
    cw_i = _safe_int(cache_write)
    cost_f = _safe_float(cost)
    req_i = _safe_int(requests) if requests is not None else 1

    if inp_i == 0 and out_i == 0 and cr_i == 0 and cw_i == 0 and cost_f == 0.0:
        return None

    raw_model = _pick_first(
        obj, ("model", "modelVersion", "model_version", "model_id", "modelId")
    ) or _pick_first(
        source, ("model", "modelVersion", "model_version", "model_id", "modelId")
    ) or parent_model

    raw_time = _pick_first(
        obj, ("day", "date", "timestamp", "created_at", "createdAt", "ts", "time")
    ) or _pick_first(
        source, ("day", "date", "timestamp", "created_at", "createdAt", "ts", "time")
    ) or parent_day

    day = _normalize_day(raw_time, fallback_ts=fallback_ts)
    if not day or not DATE_RE.match(day):
        return None

    model = _normalize_model(prefix, raw_model)
    global_id = _pick_first(
        obj, ("responseId", "response_id", "message_id", "messageId", "request_id")
    )
    if isinstance(global_id, (str, int)) and not isinstance(global_id, bool) and str(global_id):
        dedup_key: Optional[str] = f"{prefix}:{global_id}"
    else:
        local_id = _pick_first(obj, ("step_index", "stepIndex", "id"))
        if isinstance(local_id, (str, int)) and not isinstance(local_id, bool) and str(local_id) != "":
            if source_scope:
                dedup_key = f"{prefix}:{source_scope}:{local_id}"
            else:
                dedup_key = f"{prefix}:{local_id}"
        else:
            dedup_key = None

    return (day, model, inp_i, out_i, cr_i, cw_i, max(req_i, 1), cost_f, dedup_key)


class Aggregator:
    def __init__(self, cutoff_day: Optional[str] = None) -> None:
        self.cutoff_day = cutoff_day
        self.buckets: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.seen_ids: set[str] = set()

    def add(
        self,
        day: str,
        model: str,
        inp: int,
        out: int,
        cache_read: int,
        cache_write: int,
        requests: int,
        cost_usd: float,
        dedup_key: Optional[str] = None,
    ) -> None:
        if not DATE_RE.match(day):
            return
        if self.cutoff_day and day < self.cutoff_day:
            return
        if dedup_key:
            if dedup_key in self.seen_ids:
                return
            self.seen_ids.add(dedup_key)

        model = _truncate_utf8(model.strip(), MAX_MODEL_LEN) or "unknown"
        key = (day, model)
        if key not in self.buckets:
            self.buckets[key] = {
                "day": day,
                "model": model,
                "input": 0,
                "output": 0,
                "cache_read": 0,
                "cache_write": 0,
                "requests": 0,
                "cost_usd": 0.0,
            }
        row = self.buckets[key]
        row["input"] += max(0, int(inp))
        row["output"] += max(0, int(out))
        row["cache_read"] += max(0, int(cache_read))
        row["cache_write"] += max(0, int(cache_write))
        row["requests"] += max(0, int(requests))
        row["cost_usd"] = round(row["cost_usd"] + max(0.0, float(cost_usd)), 6)

    def rows(self) -> List[Dict[str, Any]]:
        return [self.buckets[k] for k in sorted(self.buckets.keys())]


def scan_jsonl_file(
    path: pathlib.Path,
    prefix: str,
    agg: Aggregator,
    verbose: bool = False,
    source_scope: Optional[str] = None,
) -> int:
    count = 0
    try:
        fallback_ts = path.stat().st_mtime
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                extracted = _extract_usage_from_dict(
                    obj, prefix, fallback_ts, source_scope=source_scope
                )
                if extracted is not None:
                    agg.add(*extracted)
                    count += 1
    except OSError as exc:
        if verbose:
            print(f"[warn] cannot read {path}: {exc}", file=sys.stderr)
    return count


def scan_json_file(path: pathlib.Path, prefix: str, agg: Aggregator, verbose: bool = False) -> int:
    count = 0
    try:
        fallback_ts = path.stat().st_mtime
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, json.JSONDecodeError) as exc:
        if verbose:
            print(f"[warn] cannot read {path}: {exc}", file=sys.stderr)
        return 0

    stack: List[Tuple[Any, Optional[str], Optional[str]]] = [(data, None, None)]
    while stack:
        node, p_model, p_day = stack.pop()
        if isinstance(node, dict):
            cur_model = _pick_first(node, ("model", "modelVersion", "model_id")) or p_model
            cur_day = _pick_first(node, ("day", "date", "timestamp", "created_at")) or p_day
            extracted = _extract_usage_from_dict(node, prefix, fallback_ts, cur_model, cur_day)
            if extracted is not None:
                agg.add(*extracted)
                count += 1
                continue
            for v in node.values():
                if isinstance(v, (dict, list)):
                    stack.append((v, cur_model, cur_day))
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    stack.append((item, p_model, p_day))
    return count


def _open_sqlite_readonly(path: pathlib.Path) -> sqlite3.Connection:
    # URI read-only mode prevents creating/modifying WAL or DB files.
    uri = f"{path.resolve().as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=2.0)


def scan_sqlite_db(path: pathlib.Path, prefix: str, agg: Aggregator, verbose: bool = False) -> int:
    count = 0
    try:
        fallback_ts = path.stat().st_mtime
    except OSError:
        return 0

    try:
        conn = _open_sqlite_readonly(path)
    except sqlite3.Error as exc:
        if verbose:
            print(f"[warn] cannot open sqlite {path} read-only: {exc}", file=sys.stderr)
        return 0

    try:
        cur = conn.cursor()
        tables = [
            row[0]
            for row in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for table in tables:
            safe_table = table.replace('"', '""')
            try:
                cols_info = cur.execute(f'PRAGMA table_info("{safe_table}")').fetchall()
            except sqlite3.Error:
                continue
            cols = [c[1] for c in cols_info]
            col_lower = {c.lower(): c for c in cols}

            # Case 1: Dedicated numeric token columns (never select prompt/content columns!)
            token_candidates = [
                "input_tokens",
                "output_tokens",
                "prompt_tokens",
                "completion_tokens",
                "cache_read_tokens",
                "cache_read_input_tokens",
                "cache_creation_input_tokens",
                "cache_write_tokens",
                "prompttokencount",
                "candidatestokencount",
                "cachedcontenttokencount",
                "input",
                "output",
                "cache_read",
                "cache_write",
                "cost_usd",
                "cost",
            ]
            selected_cols = [col_lower[k] for k in token_candidates if k in col_lower]
            if selected_cols:
                meta_candidates = [
                    "id",
                    "message_id",
                    "request_id",
                    "response_id",
                    "model",
                    "model_id",
                    "model_version",
                    "day",
                    "date",
                    "timestamp",
                    "created_at",
                    "updated_at",
                    "requests",
                ]
                for mk in meta_candidates:
                    if mk in col_lower and col_lower[mk] not in selected_cols:
                        selected_cols.append(col_lower[mk])

                select_sql = ", ".join(f'"{c.replace(chr(34), chr(34)*2)}"' for c in selected_cols)
                try:
                    for row in cur.execute(f'SELECT {select_sql} FROM "{safe_table}"'):
                        row_dict = dict(zip(selected_cols, row))
                        extracted = _extract_usage_from_dict(
                            row_dict,
                            prefix,
                            fallback_ts,
                            source_scope=f"{path.name}:{table}",
                        )
                        if extracted is not None:
                            agg.add(*extracted)
                            count += 1
                except sqlite3.Error:
                    pass
                continue

            # Case 2: Metadata-only JSON columns (explicit allowlist; excludes prompt/text/body)
            json_meta_cols = [
                col_lower[k]
                for k in ("usage", "usage_metadata", "token_usage", "metadata", "metrics")
                if k in col_lower
            ]
            if json_meta_cols:
                extra_cols = [
                    col_lower[k]
                    for k in ("id", "model", "day", "date", "timestamp", "created_at")
                    if k in col_lower
                ]
                query_cols = list(dict.fromkeys(json_meta_cols + extra_cols))
                select_sql = ", ".join(f'"{c.replace(chr(34), chr(34)*2)}"' for c in query_cols)
                try:
                    for row in cur.execute(f'SELECT {select_sql} FROM "{safe_table}"'):
                        row_dict = dict(zip(query_cols, row))
                        p_model = _pick_first(row_dict, ("model",))
                        p_day = _pick_first(row_dict, ("day", "date", "timestamp", "created_at"))
                        for jc in json_meta_cols:
                            raw = row_dict.get(jc)
                            if not isinstance(raw, str) or "{" not in raw:
                                continue
                            try:
                                parsed = json.loads(raw)
                            except json.JSONDecodeError:
                                continue
                            if isinstance(parsed, dict):
                                extracted = _extract_usage_from_dict(
                                    parsed,
                                    prefix,
                                    fallback_ts,
                                    p_model,
                                    p_day,
                                    source_scope=f"{path.name}:{table}",
                                )
                                if extracted is not None:
                                    agg.add(*extracted)
                                    count += 1
                except sqlite3.Error:
                    pass
    finally:
        conn.close()

    return count


def collect_usage(
    home: Optional[pathlib.Path] = None,
    days: int = DEFAULT_DAYS,
    include_optional: bool = False,
    verbose: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    base = home or pathlib.Path.home()
    cutoff_day: Optional[str] = None
    if days and days > 0:
        cutoff_day = (dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=days - 1)).isoformat()

    agg = Aggregator(cutoff_day=cutoff_day)
    stats = {"files_scanned": 0, "records_extracted": 0}

    gemini_dir = base / ".gemini"
    antigravity_variants = ("antigravity", "antigravity-cli", "antigravity-ide")
    for variant in antigravity_variants:
        root = gemini_dir / variant
        if not root.is_dir():
            continue
        conv_dir = root / "conversations"
        if conv_dir.is_dir():
            for db_path in sorted(conv_dir.glob("*.db")):
                stats["files_scanned"] += 1
                stats["records_extracted"] += scan_sqlite_db(db_path, "antigravity", agg, verbose)
        brain_dir = root / "brain"
        if brain_dir.is_dir():
            for log_path in sorted(brain_dir.glob("*/.system_generated/logs/transcript.jsonl")):
                stats["files_scanned"] += 1
                conv_scope = log_path.parent.parent.parent.name
                stats["records_extracted"] += scan_jsonl_file(
                    log_path, "antigravity", agg, verbose, source_scope=conv_scope
                )

    if include_optional:
        optional_roots = [
            (base / ".hermes", "hermes"),
            (base / ".vibe", "vibe"),
            (base / ".mistral" / "vibe", "vibe"),
        ]
        for opt_root, prefix in optional_roots:
            if not opt_root.is_dir():
                continue
            for p in sorted(opt_root.rglob("*")):
                if not p.is_file():
                    continue
                suffix = p.suffix.lower()
                if suffix == ".jsonl":
                    stats["files_scanned"] += 1
                    stats["records_extracted"] += scan_jsonl_file(p, prefix, agg, verbose)
                elif suffix == ".json":
                    stats["files_scanned"] += 1
                    stats["records_extracted"] += scan_json_file(p, prefix, agg, verbose)
                elif suffix == ".db":
                    stats["files_scanned"] += 1
                    stats["records_extracted"] += scan_sqlite_db(p, prefix, agg, verbose)

    rows = agg.rows()
    if len(rows) > MAX_ROWS:
        rows = rows[-MAX_ROWS:]
    return rows, stats


def validate_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid tracker URL (must be http:// or https://): {url}")
    return url.strip()


def validate_token_format(token: str) -> bool:
    if "." not in token:
        return False
    acc_id, secret = token.split(".", 1)
    return acc_id.isdigit() and bool(secret)


def build_payload(source: str, rows: List[Dict[str, Any]]) -> bytes:
    payload = {"source": source, "rows": rows}
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_PAYLOAD_BYTES:
        # Trim oldest rows until under 8 MiB limit
        lo, hi = 0, len(rows)
        best = json.dumps(
            {"source": source, "rows": []},
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = json.dumps(
                {"source": source, "rows": rows[-mid:] if mid else []},
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            if len(cand) <= MAX_PAYLOAD_BYTES:
                best = cand
                lo = mid + 1
            else:
                hi = mid - 1
        data = best
    return data


def post_ingest(url: str, token: str, payload_bytes: bytes, timeout: int = 15) -> Dict[str, Any]:
    validated = validate_url(url)
    endpoint = validated.rstrip("/") + "/api/ingest"
    req = urllib.request.Request(
        endpoint,
        data=payload_bytes,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "antigravity-ai-usage-sync/0.1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        if not (200 <= resp.status < 300):
            raise RuntimeError(f"HTTP {resp.status}: {body[:200]}")
        parsed = json.loads(body) if body else {}
        return parsed if isinstance(parsed, dict) else {"raw": body[:200]}


def run_once(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    url = args.url or os.environ.get("TRACKER_URL") or cfg.get("url") or DEFAULT_URL
    source = args.source or os.environ.get("TRACKER_SOURCE") or cfg.get("source") or default_source_name()
    days = args.days if args.days is not None else int(cfg.get("days", DEFAULT_DAYS))
    include_optional = bool(args.include_optional or cfg.get("include_optional", False))
    interval_minutes = max(
        5, int(args.interval_minutes or cfg.get("interval_minutes", DEFAULT_INTERVAL_MINUTES))
    )

    if args.hook or args.daemon:
        st = load_state()
        if should_skip_throttled(interval_minutes, st):
            if args.verbose:
                print("[skip] throttled by interval_minutes", file=sys.stderr)
            return 0

    rows, stats = collect_usage(
        days=days,
        include_optional=include_optional,
        verbose=args.verbose,
    )
    payload_bytes = build_payload(source, rows)

    if args.dry_run:
        summary = {
            "dry_run": True,
            "endpoint": url.rstrip("/") + "/api/ingest",
            "source": source,
            "files_scanned": stats["files_scanned"],
            "records_extracted": stats["records_extracted"],
            "rows_count": len(rows),
            "payload_bytes": len(payload_bytes),
            "rows": rows,
        }
        print(json.dumps(summary, indent=2, ensure_ascii=True))
        return 0

    if not rows:
        if args.verbose or not args.hook:
            print(
                f"No usage rows found (files scanned: {stats['files_scanned']}). Nothing to send.",
                file=sys.stderr,
            )
        return 0

    token_file = pathlib.Path(args.token_file) if args.token_file else None
    token = load_token(token_file)
    if not token:
        msg = (
            "Missing push token. Set TRACKER_PUSH_TOKEN or save it in "
            f"{config_dir() / 'token'}"
        )
        print(f"[error] {msg}", file=sys.stderr)
        return 0 if args.hook else 2

    if not validate_token_format(token):
        print("[error] Invalid push token format (expected <numeric_id>.<secret>).", file=sys.stderr)
        return 0 if args.hook else 2

    try:
        resp = post_ingest(url, token, payload_bytes)
    except (
        ValueError,
        urllib.error.URLError,
        urllib.error.HTTPError,
        RuntimeError,
        json.JSONDecodeError,
    ) as exc:
        print(f"[error] failed to POST {url.rstrip('/')}/api/ingest: {exc}", file=sys.stderr)
        return 0 if args.hook else 1

    st = load_state()
    st["last_sync_ts"] = time.time()
    st["last_sync_iso"] = dt.datetime.now(dt.timezone.utc).isoformat()
    st["last_rows"] = int(resp.get("rows", len(rows)))
    st["last_source"] = source
    save_state(st)

    if not args.hook:
        print(json.dumps(resp, ensure_ascii=True))
    elif args.verbose:
        print(f"[ok] synced {resp.get('rows', len(rows))} rows", file=sys.stderr)
    return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sync aggregated Antigravity token usage to Dukko/ai-usage-tracker."
    )
    parser.add_argument("--url", help=f"Tracker base URL (default: {DEFAULT_URL})")
    parser.add_argument("--source", help="Source label sent in payload (default: auto by OS)")
    parser.add_argument("--token-file", help="Path to file containing the Bearer push token")
    parser.add_argument("--config", help="Path to optional JSON config file")
    parser.add_argument("--days", type=int, default=None, help="Sync last N days (0 = all)")
    parser.add_argument(
        "--include-optional",
        action="store_true",
        help="Also scan ~/.hermes, ~/.vibe, and ~/.mistral/vibe",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print aggregated payload without sending HTTP requests",
    )
    parser.add_argument(
        "--hook",
        action="store_true",
        help="Run in throttled lifecycle hook mode (always exits 0)",
    )
    parser.add_argument(
        "--daemon",
        action="store_true",
        help="Run continuously, syncing every --interval-minutes",
    )
    parser.add_argument(
        "--interval-minutes",
        type=int,
        default=None,
        help=f"Minimum interval between syncs in hook/daemon mode (default: {DEFAULT_INTERVAL_MINUTES})",
    )
    parser.add_argument("--verbose", action="store_true", help="Print diagnostic logs to stderr")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except Exception:
                pass
    args = parse_args(argv)
    cfg = load_config(pathlib.Path(args.config) if args.config else None)

    if args.daemon:
        signal.signal(signal.SIGINT, _handle_stop)
        signal.signal(signal.SIGTERM, _handle_stop)
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, _handle_stop)
        while not _STOP_REQUESTED:
            cfg = load_config(pathlib.Path(args.config) if args.config else None)
            interval_minutes = max(
                5, int(args.interval_minutes or cfg.get("interval_minutes", DEFAULT_INTERVAL_MINUTES))
            )
            run_once(args, cfg)
            slept = 0
            target = interval_minutes * 60
            while slept < target and not _STOP_REQUESTED:
                time.sleep(min(5, target - slept))
                slept += 5
        return 0

    return run_once(args, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
