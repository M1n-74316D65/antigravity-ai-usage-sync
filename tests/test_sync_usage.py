#!/usr/bin/env python3
"""Unit tests for sync_usage.py (stdlib unittest, no external deps)."""

import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
