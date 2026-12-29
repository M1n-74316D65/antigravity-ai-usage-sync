#!/usr/bin/env python3
"""Unit tests for sync_usage.py (stdlib unittest, no external deps)."""

import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import sync_usage  # noqa: E402


class SyncUsageTests(unittest.TestCase):
    def test_collect_jsonl_and_sqlite_no_prompt_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            # Antigravity transcript.jsonl
            log_dir = (
                home
                / ".gemini"
                / "antigravity"
                / "brain"
                / "session-1"
                / ".system_generated"
                / "logs"
            )
            log_dir.mkdir(parents=True)
            transcript = log_dir / "transcript.jsonl"
            records = [
                {
                    "id": "req-1",
                    "timestamp": "2026-12-28T10:15:00Z",
                    "model": "gemini-2.5-pro",
                    "prompt": "SECRET PROMPT TEXT MUST NEVER APPEAR",
                    "usageMetadata": {
                        "promptTokenCount": 120,
                        "candidatesTokenCount": 45,
                        "cachedContentTokenCount": 30,
                    },
                },
                # Duplicate id should be ignored
                {
                    "id": "req-1",
                    "timestamp": "2026-12-28T10:15:00Z",
                    "model": "gemini-2.5-pro",
                    "usageMetadata": {
                        "promptTokenCount": 120,
                        "candidatesTokenCount": 45,
                        "cachedContentTokenCount": 30,
                    },
                },
            ]
            transcript.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")

            # Antigravity SQLite DB
            conv_dir = home / ".gemini" / "antigravity" / "conversations"
            conv_dir.mkdir(parents=True)
            db_path = conv_dir / "conv1.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE messages (id TEXT, model TEXT, timestamp TEXT, content TEXT, "
                "input_tokens INT, output_tokens INT, cache_read_tokens INT, cost_usd REAL)"
            )
            conn.execute(
                "INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "db-1",
                    "claude-sonnet-4",
                    "2026-12-29T09:00:00Z",
                    "PRIVATE CONVERSATION CONTENT",
                    500,
                    200,
                    100,
                    0.0125,
                ),
            )
            conn.commit()
            conn.close()

            rows, stats = sync_usage.collect_usage(home=home, days=0)
            self.assertEqual(stats["files_scanned"], 2)
            self.assertEqual(len(rows), 2)

            payload_str = sync_usage.build_payload("antigravity-win11", rows).decode("utf-8")
            self.assertNotIn("SECRET PROMPT TEXT", payload_str)
            self.assertNotIn("PRIVATE CONVERSATION CONTENT", payload_str)

            by_key = {(r["day"], r["model"]): r for r in rows}
            self.assertIn(("2026-12-28", "antigravity/gemini-2.5-pro"), by_key)
            r1 = by_key[("2026-12-28", "antigravity/gemini-2.5-pro")]
            self.assertEqual(r1["input"], 120)
            self.assertEqual(r1["output"], 45)
            self.assertEqual(r1["cache_read"], 30)
            self.assertEqual(r1["requests"], 1)

            r2 = by_key[("2026-12-29", "antigravity/claude-sonnet-4")]
            self.assertEqual(r2["input"], 500)
            self.assertEqual(r2["output"], 200)
            self.assertEqual(r2["cache_read"], 100)
            self.assertAlmostEqual(r2["cost_usd"], 0.0125)

    def test_optional_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            hermes_dir = home / ".hermes"
            hermes_dir.mkdir(parents=True)
            (hermes_dir / "usage.jsonl").write_text(
                json.dumps(
                    {
                        "date": "2026-12-29",
                        "model": "llama-3.3",
                        "usage": {"prompt_tokens": 50, "completion_tokens": 25},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            rows_off, _ = sync_usage.collect_usage(home=home, days=0, include_optional=False)
            self.assertEqual(rows_off, [])

            rows_on, _ = sync_usage.collect_usage(home=home, days=0, include_optional=True)
            self.assertEqual(len(rows_on), 1)
            self.assertEqual(rows_on[0]["model"], "hermes/llama-3.3")
            self.assertEqual(rows_on[0]["input"], 50)
            self.assertEqual(rows_on[0]["output"], 25)

    def test_normalize_day_utc_and_calendar_validation(self) -> None:
        self.assertEqual(sync_usage._normalize_day("2026-12-29T23:30:00-05:00"), "2026-12-30")
        self.assertEqual(sync_usage._normalize_day("2026-12-29T01:00:00+02:00"), "2026-12-28")
        self.assertEqual(sync_usage._normalize_day("2026-12-29"), "2026-12-29")
        self.assertIsNone(sync_usage._normalize_day("2026-02-31"))
        self.assertEqual(sync_usage._normalize_day(1767052200), "2025-12-29")

    def test_safe_float_and_utf8_model_truncation(self) -> None:
        self.assertEqual(sync_usage._safe_float(float("inf")), 0.0)
        self.assertEqual(sync_usage._safe_float(float("nan")), 0.0)
        self.assertEqual(sync_usage._safe_float(-1.5), 0.0)
        self.assertEqual(sync_usage._safe_float(0.25), 0.25)
        truncated = sync_usage._normalize_model("antigravity", "é" * 200)
        self.assertLessEqual(len(truncated.encode("utf-8")), 300)

    def test_build_payload_escapes_source_and_validates_url_and_token(self) -> None:
        source = 'win"11\\box'
        parsed = json.loads(sync_usage.build_payload(source, []).decode("utf-8"))
        self.assertEqual(parsed, {"source": source, "rows": []})
        # Also test overflow fallback path with huge row list or patched MAX_PAYLOAD_BYTES
        orig_limit = sync_usage.MAX_PAYLOAD_BYTES
        try:
            sync_usage.MAX_PAYLOAD_BYTES = 2
            fallback = json.loads(sync_usage.build_payload(source, [{"day": "2026-12-29"}]).decode("utf-8"))
            self.assertEqual(fallback, {"source": source, "rows": []})
        finally:
            sync_usage.MAX_PAYLOAD_BYTES = orig_limit

        with self.assertRaises(ValueError):
            sync_usage.validate_url("file:///etc/passwd")
        self.assertEqual(sync_usage.validate_url("https://example.com"), "https://example.com")
        self.assertTrue(sync_usage.validate_token_format("12.secret"))
        self.assertFalse(sync_usage.validate_token_format("badtoken"))
        self.assertFalse(sync_usage.validate_token_format("abc.secret"))

    def test_real_antigravity_transcript_schema_and_step_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            line_usage = {
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-29T17:14:44Z",
                "model": "gemini-4-neon-medium",
                "input_tokens": 1000,
                "cache_read_tokens": 200,
                "output_tokens": 150,
            }
            line_generic = {
                "step_index": 3,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "created_at": "2026-12-29T17:14:45Z",
                "content": "tool output without tokens",
            }
            for conv_id, lines in (
                ("conv-a", [line_usage, line_usage, line_generic]),
                ("conv-b", [line_usage]),
            ):
                log_dir = (
                    home / ".gemini" / "antigravity" / "brain" / conv_id / ".system_generated" / "logs"
                )
                log_dir.mkdir(parents=True)
                (log_dir / "transcript.jsonl").write_text(
                    "\n".join(json.dumps(x) for x in lines), encoding="utf-8"
                )

            rows, _ = sync_usage.collect_usage(home=home, days=0)
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["day"], "2026-12-29")
            self.assertEqual(row["model"], "antigravity/gemini-4-neon-medium")
            self.assertEqual(row["requests"], 2)
            self.assertEqual(row["input"], 2000)
            self.assertEqual(row["output"], 300)
            self.assertEqual(row["cache_read"], 400)

    def test_sqlite_cross_db_id_does_not_collide(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            conv_dir = home / ".gemini" / "antigravity" / "conversations"
            conv_dir.mkdir(parents=True)
            for db_name in ("conv1.db", "conv2.db"):
                conn = sqlite3.connect(conv_dir / db_name)
                conn.execute(
                    "CREATE TABLE messages (id INT, model TEXT, timestamp TEXT, "
                    "input_tokens INT, output_tokens INT)"
                )
                conn.execute(
                    "INSERT INTO messages VALUES (?, ?, ?, ?, ?)",
                    (1, "gemini-2.5-pro", "2026-12-29T10:00:00Z", 100, 50),
                )
                conn.commit()
                conn.close()

            rows, _ = sync_usage.collect_usage(home=home, days=0)
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["requests"], 2)
            self.assertEqual(row["input"], 200)
            self.assertEqual(row["output"], 100)

    def test_load_config_windows_appdata_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = pathlib.Path(tmp) / "home"
            fake_appdata = pathlib.Path(tmp) / "appdata"
            cfg_dir = fake_appdata / "ai-usage-tracker"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "config.json").write_text(
                json.dumps({"url": "https://win.example.com", "interval_minutes": 15}),
                encoding="utf-8",
            )
            with (
                mock.patch.object(pathlib.Path, "home", return_value=fake_home),
                mock.patch.dict(os.environ, {"APPDATA": str(fake_appdata)}, clear=False),
            ):
                cfg = sync_usage.load_config()
            self.assertEqual(cfg.get("url"), "https://win.example.com")
            self.assertEqual(cfg.get("interval_minutes"), 15)

    def test_save_state_atomic_and_retries_permission_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = pathlib.Path(tmp) / "state.json"
            real_replace = os.replace
            calls = {"count": 0}

            def flaky_replace(src: os.PathLike[str] | str, dst: os.PathLike[str] | str) -> None:
                calls["count"] += 1
                if calls["count"] == 1:
                    raise PermissionError("Windows sharing violation")
                real_replace(src, dst)

            with mock.patch("os.replace", side_effect=flaky_replace):
                sync_usage.save_state({"last_sync_ts": 123.0}, path=state_file)

            self.assertEqual(calls["count"], 2)
            self.assertEqual(json.loads(state_file.read_text(encoding="utf-8")), {"last_sync_ts": 123.0})
            leftovers = list(pathlib.Path(tmp).glob("*.tmp"))
            self.assertEqual(leftovers, [])

    def test_should_skip_throttled(self) -> None:
        self.assertTrue(sync_usage.should_skip_throttled(60, {"last_sync_ts": 1000.0}, now=1000.0 + 1800))
        self.assertFalse(sync_usage.should_skip_throttled(60, {"last_sync_ts": 1000.0}, now=1000.0 + 3600))
        self.assertFalse(sync_usage.should_skip_throttled(60, {}, now=1000.0))


if __name__ == "__main__":
    unittest.main()
