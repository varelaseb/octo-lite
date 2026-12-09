"""x-search reads the box's X token itself and runs one X API v2 recent
search, so no command an agent runs names the X credential file or holds the
token. Its output tells apart posts found, no token, X refusing the token, X's
429, and X's error for the query.
Spec: spec/domains/octo-lite.spec.html#roles-research-x,
#acceptance-research-x-no-read; spec/domains/install.spec.html#install-x-token.
X is tests/floor-bin/curl, which fails a token on its command line."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
X_SEARCH = ROOT / "scripts" / "x-search"
FLOOR = ROOT / "tests" / "floor-bin"


class XSearchTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.x_env = self.tmp / "home/.config/workbench/x.env"
        self.x_env.parent.mkdir(parents=True)
        # curl records its command line and standard input, then X answers
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        (bin_ / "curl").write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$OUT/argv"\n'
                                   'tee "$OUT/stdin" | "$FLOOR/curl" "$@"\n')
        (bin_ / "curl").chmod(0o755)
        self.env = {**os.environ, "HOME": str(self.tmp / "home"), "OUT": str(self.tmp),
                    "FLOOR": str(FLOOR), "PATH": f"{bin_}:{os.environ['PATH']}"}

    def search(self, held: str | None, query: str = "octo-lite -is:retweet") -> subprocess.CompletedProcess:
        if held is not None:
            self.x_env.write_text(held)
        r = subprocess.run([str(X_SEARCH), query], env=self.env, capture_output=True, text=True)
        token = (held or "").partition("=")[2].strip("\n'\"")
        if token:
            self.assertNotIn(token, r.stdout + r.stderr)
        return r

    def test_finds_posts_for_the_query_with_the_token_on_stdin_only(self) -> None:
        token = "AAAA%3Dproved-secret"
        r = self.search(f"X_BEARER_TOKEN={token}\n")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(r.stdout, '{"meta":{"result_count":0}}\n')
        argv = (self.tmp / "argv").read_text().splitlines()
        self.assertEqual((self.tmp / "stdin").read_text(), f"Authorization: Bearer {token}\n")
        self.assertIn("https://api.x.com/2/tweets/search/recent", argv)
        self.assertIn("query=octo-lite -is:retweet", argv)
        self.assertNotIn("secret", "".join(argv))

    def test_prints_a_long_post_in_full_in_its_text(self) -> None:
        # X cuts a post over 280 characters in its text and gives it whole only
        # in note_tweet, when asked for (octo-lite.spec.html#roles-research)
        r = self.search("X_BEARER_TOKEN=long-post-token\n")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        answer = json.loads(r.stdout)
        long, short = answer["data"]
        self.assertGreater(len(long["text"]), 280)
        self.assertTrue(long["text"].endswith("the end of the post is here."), long["text"])
        self.assertEqual(sorted(long), ["author_id", "created_at", "id", "text"])
        self.assertEqual(short["text"], "A short post.")
        self.assertEqual(answer["includes"]["users"][0]["username"], "ada")

    def test_no_token_names_the_file_and_asks_x_nothing(self) -> None:
        for held in (None, "", "X_BEARER_TOKEN=\n", "TOKEN=kept\n"):
            with self.subTest(held=held):
                r = self.search(held)
                self.assertEqual(r.returncode, 1)
                self.assertEqual(r.stderr, f"x-search: no X token in {self.x_env}\n")
                self.assertFalse((self.tmp / "argv").exists(), "asked X with no token")

    def test_takes_a_quoted_token_unquoted_and_never_runs_the_file(self) -> None:
        # install.spec.html#install-x-token: one pair of matching quotes dropped,
        # never sourced, so a planted command never runs
        ran = self.tmp / "ran"
        for held in ("'proved-token'", '"proved-token"', f'"$(touch {ran})proved"'):
            with self.subTest(held):
                r = self.search(f"X_BEARER_TOKEN={held}\n")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertFalse(ran.exists(), "ran the X credential file")

    def test_names_x_refusing_the_token_with_x_answer(self) -> None:
        r = self.search("X_BEARER_TOKEN=refused-token\n")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "x-search: X token refused by X (401 Unauthorized)\n")
        self.assertIn('"status":401', r.stdout)

    def test_names_x_429_and_x_not_answering_apart_from_a_refusal(self) -> None:
        for token, said in (("limited-token", "X answered (429 Too Many Requests)"),
                            ("capped-token", "X answered (429 UsageCapExceeded)"),
                            ("unavailable-token", "X did not answer (503)"),
                            ("unreachable-token", "X did not answer")):
            with self.subTest(token):
                r = self.search(f"X_BEARER_TOKEN={token}\n")
                self.assertEqual((r.returncode, r.stderr), (3, f"x-search: {said}\n"))

    def test_names_x_error_for_the_query_apart_from_a_refusal(self) -> None:
        r = self.search("X_BEARER_TOKEN=proved-token\n", query="")
        self.assertEqual((r.returncode, r.stderr), (4, "x-search: X answered (400 Invalid Request)\n"))
        self.assertIn("query must be at least 1 character", r.stdout)


if __name__ == "__main__":
    unittest.main()
