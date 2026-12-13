"""scripts/gh-retry: transient GitHub API failures are retried, others are not,
a rate limit is waited out longer (a minute or more, or until a primary limit's
reset), and a release left created by a failed create gets its files uploaded."""
import time
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "gh-retry"

FAKE = r"""#!/bin/bash
# a fake gh: plays the outcomes listed in $FAKE_PLAN (one per call: ok, 504, 404, secondary, primary), logs its
# arguments; `api rate_limit` answers $FAKE_RESET and is neither logged nor counted
case "$1 $2" in "api rate_limit") echo "${FAKE_RESET:-0}"; exit 0 ;; esac
n=$(cat "$FAKE_DIR/n" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$FAKE_DIR/n"
echo "$*" >> "$FAKE_DIR/calls"
case "$1 $2" in "release view") [ -e "$FAKE_DIR/created" ] && { echo found; exit 0; } || { echo "release not found" >&2; exit 1; } ;; esac
what=$(sed -n "${n}p" "$FAKE_DIR/plan")
case $what in
  ok) [ "$1 $2" = "release create" ] && touch "$FAKE_DIR/created"; echo "out $n"; exit 0 ;;
  504) echo "HTTP 504: Gateway Timeout (https://api.github.com/repos/x/y/releases)" >&2; exit 1 ;;
  504created) touch "$FAKE_DIR/created"; echo "HTTP 504: Gateway Timeout" >&2; exit 1 ;;
  404) echo "HTTP 404: Not Found" >&2; exit 1 ;;
  secondary) echo "HTTP 403: You have exceeded a secondary rate limit. Please wait a few minutes before you try again." >&2; exit 1 ;;
  primary) echo "HTTP 403: API rate limit exceeded for installation. If you reach out to GitHub Support..." >&2; exit 1 ;;
esac
"""
# a fake sleep: records how long gh-retry waited instead of waiting
SLEEP = """#!/bin/sh
echo "$1" >> "$FAKE_DIR/sleeps"
"""


class GhRetry(unittest.TestCase):
    def run_with(self, plan, *args, **extra):
        d = tempfile.mkdtemp()
        os.makedirs(f"{d}/bin")
        for name, text in (("gh", FAKE), ("sleep", SLEEP)):
            f = pathlib.Path(f"{d}/bin/{name}")
            f.write_text(text)
            f.chmod(f.stat().st_mode | stat.S_IEXEC)
        pathlib.Path(f"{d}/plan").write_text("\n".join(plan) + "\n")
        env = {**os.environ, "PATH": f"{d}/bin:" + os.environ["PATH"], "FAKE_DIR": d, "GH_RETRY_DELAY": "0", **extra}
        r = subprocess.run([str(SCRIPT), *args], env=env, capture_output=True, text=True)
        calls = pathlib.Path(f"{d}/calls").read_text().splitlines() if os.path.exists(f"{d}/calls") else []
        self.sleeps = [int(x) for x in pathlib.Path(f"{d}/sleeps").read_text().split()] \
            if os.path.exists(f"{d}/sleeps") else []
        return r, calls

    def test_a_504_is_retried(self):
        r, calls = self.run_with(["504", "504", "ok"], "api", "repos/x/y/releases", "--paginate")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "out 3\n")
        self.assertEqual(len(calls), 3)

    def test_a_404_is_not_retried(self):
        r, calls = self.run_with(["404", "ok"], "api", "repos/x/y/releases/tags/t")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(calls), 1)

    def test_gives_up_after_the_attempts(self):
        r, calls = self.run_with(["504"] * 9, "api", "repos/x/y/releases")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(calls), 5)

    def test_release_view_of_a_missing_release_fails_at_once(self):
        r, calls = self.run_with([], "release", "view", "t1", "--repo", "x/y")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(calls), 1)

    def test_a_create_that_failed_after_creating_uploads_instead(self):
        r, calls = self.run_with(["504created", "x", "ok"], "release", "create", "t1", "a.rpm", "b.rpm",
                                 "--repo", "x/y", "--target", "abc", "--title", "T")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls[-1], "release upload t1 a.rpm b.rpm --repo x/y --clobber")

    def test_a_secondary_rate_limit_waits_a_minute_or_more_and_gets_more_attempts(self):
        # the 2026-12-05 snapshot uploads: five attempts 5-40 s apart all hit the same limit
        r, calls = self.run_with(["secondary"] * 7 + ["ok"], "release", "upload", "t1", "a.pkg", "--repo", "x/y")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(calls), 8)
        self.assertEqual(self.sleeps, [60, 120, 240, 480, 600, 600, 600])

    def test_a_secondary_rate_limit_gives_up_after_the_rate_attempts(self):
        r, calls = self.run_with(["secondary"] * 12, "api", "repos/x/y/releases", GH_RETRY_RATE_ATTEMPTS="3")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("secondary rate limit", r.stderr)
        self.assertEqual(len(calls), 3)

    def test_a_primary_rate_limit_waits_for_its_reset(self):
        # testing-f45-20261205.2: "API rate limit exceeded for installation" was not retried at all
        reset = int(time.time()) + 300
        r, calls = self.run_with(["primary", "ok"], "api", "repos/x/y/releases/tags/t1", FAKE_RESET=str(reset))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(self.sleeps), 1)
        self.assertTrue(295 <= self.sleeps[0] <= 306, self.sleeps)

    def test_a_primary_rate_limit_wait_is_capped(self):
        r, calls = self.run_with(["primary", "ok"], "api", "x", FAKE_RESET=str(int(time.time()) + 3600))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.sleeps, [600])

    def test_other_transient_failures_keep_the_short_backoff(self):
        r, calls = self.run_with(["504", "504", "ok"], "api", "x", GH_RETRY_DELAY="5")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.sleeps, [5, 10])

    def test_a_retried_download_overwrites(self):
        r, calls = self.run_with(["504", "ok"], "release", "download", "t1", "--repo", "x/y", "--dir", "d")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls[0], "release download t1 --repo x/y --dir d")
        self.assertEqual(calls[1], "release download t1 --repo x/y --dir d --clobber")


if __name__ == "__main__":
    unittest.main()
