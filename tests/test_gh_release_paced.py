"""scripts/gh-release-paced: a release is uploaded as a draft in batches of at most RATE
files a minute, only the missing files are sent again after a rate limit, a rerun resumes a
half-uploaded draft, stale, unfinished and stray assets are replaced or removed before
publishing, and a published tag is refused. Also the plan step of publish.yml
lets a draft through and refuses a published release."""
import hashlib
import os
import pathlib
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "gh-release-paced"

# A fake gh keeping one release in $FAKE_DIR: exists, draft (true/false), assets/<name>, and
# starter/<name> for an asset GitHub has not finished (state "starter"). Upload number
# $FAIL_UPLOAD fails once with the secondary rate limit after storing one file; with $UPLOAD_ERROR
# every upload fails with that message. sent has one line of file names for each upload. An upload
# moves the fake clock on by $UPLOAD_SECONDS; times has its start, end and number of files.
FAKE = r"""#!/bin/bash
S=$FAKE_DIR; mkdir -p "$S/assets" "$S/starter"
case "$1 $2" in
"release view") [ -e "$S/exists" ] || { echo "release not found" >&2; exit 1; }
  case " $* " in *" isDraft "*) cat "$S/draft" ;; *" databaseId "*) echo 7 ;; esac ;;
"release create") touch "$S/exists"; echo true > "$S/draft" ;;
"release upload") n=$(cat "$S/uploads" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$S/uploads"
  l=; for a in "$@"; do [ -f "$a" ] && l="$l ${a##*/}"; done; echo "$l" >> "$S/sent"
  [ -z "${UPLOAD_ERROR:-}" ] || { echo "$UPLOAD_ERROR" >&2; exit 1; }
  t=$(date +%s); echo $((t + ${UPLOAD_SECONDS:-0})) > "$S/clock"
  echo "$t $(date +%s) $(echo $l | wc -w)" >> "$S/times"
  for a in "$@"; do [ -f "$a" ] || continue; b=${a##*/}; b=${b//[^A-Za-z0-9._-]/.}; cp "$a" "$S/assets/$b"; rm -f "$S/starter/$b"
    if [ "$n" = "${FAIL_UPLOAD:-0}" ] && [ ! -e "$S/failed" ]; then
      touch "$S/failed"; echo "HTTP 403: You have exceeded a secondary rate limit" >&2; exit 1; fi; done; exit 0 ;;
"release edit") echo false > "$S/draft" ;;
"api --paginate") k=$(cat "$S/lists" 2>/dev/null || echo 0); k=$((k + 1)); echo $k > "$S/lists"
  for f in "$S"/assets/*; do [ -e "$f" ] || continue; b=${f##*/}
    st=uploaded; [ -e "$S/starter/$b" ] && st=starter
    echo "$b $st sha256:$(sha256sum "$f" | cut -d' ' -f1) $b"; [ -n "${FAIL_LIST_FROM:-}" ] && [ $k -ge $FAIL_LIST_FROM ] && break; done
  if [ -n "${FAIL_LIST_FROM:-}" ] && [ $k -ge $FAIL_LIST_FROM ]; then echo "HTTP 503: Service Unavailable" >&2; exit 1; fi ;;
"api -X") id=${4##*/}; rm -f "$S/assets/$id"; echo "$id" >> "$S/deleted" ;;
*) echo "unexpected $*" >&2; exit 2 ;;
esac
"""


class GhReleasePaced(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(f"{self.d}/bin")
        gh = pathlib.Path(f"{self.d}/bin/gh")
        gh.write_text(FAKE)
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        # a fake clock: sleep notes its argument and moves the clock on, so no test waits in real time
        for name, body in (("date", 'cat "$FAKE_DIR/clock" 2>/dev/null || echo 0'),
                           ("sleep", 'echo "$1" >> "$FAKE_DIR/sleeps"; echo $(($(date +%s) + $1)) > "$FAKE_DIR/clock"')):
            tool = pathlib.Path(f"{self.d}/bin/{name}")
            tool.write_text(f"#!/bin/bash\n{body}\n")
            tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
        self.src = pathlib.Path(f"{self.d}/src")
        self.src.mkdir()
        for i in range(23):
            (self.src / f"f{i:02d}-1-aarch64.pkg.tar.zst").write_text(f"pkg {i}\n")
        self.state = pathlib.Path(f"{self.d}/state")
        (self.state / "assets").mkdir(parents=True)
        (self.state / "starter").mkdir()

    def draft(self):
        (self.state / "exists").touch()
        (self.state / "draft").write_text("true\n")

    def run_it(self, **extra):
        env = dict(os.environ, PATH=f"{self.d}/bin:" + os.environ["PATH"], FAKE_DIR=str(self.state),
                   GH_RETRY_DELAY="0", BATCH="5", GITHUB_REPOSITORY="x/y", GITHUB_SHA="abc")
        for name in ("RATE", "GH_RETRY_RATE_DELAY", "GH_RETRY_RATE_ATTEMPTS", "GH_RETRY_MAX_DELAY"):
            env.pop(name, None)
        env.update(extra)
        return subprocess.run([str(SCRIPT), "t1", str(self.src), "title", "notes"], env=env,
                              capture_output=True, text=True)

    def reset(self):
        shutil.rmtree(self.state)
        self.state.mkdir()

    def most_files_in_a_minute(self):
        """The most files that any 60 seconds can have seen, wherever in its upload each file went out."""
        times = [tuple(map(int, line.split())) for line in (self.state / "times").read_text().splitlines()]
        return max(sum(n for _, end, n in times[:i + 1] if end > start - 60) for i, (start, _, _) in enumerate(times))

    def sleeps(self):
        log = self.state / "sleeps"
        return [int(n) for n in log.read_text().split()] if log.exists() else []

    def sent(self):
        return [line.split() for line in (self.state / "sent").read_text().splitlines()]

    def published_matches_src(self):
        self.assertEqual((self.state / "draft").read_text().strip(), "false")
        got = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.state / "assets").iterdir()}
        want = {re.sub(r"[^A-Za-z0-9._-]", ".", p.name): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.src.iterdir()}
        self.assertEqual(got, want)

    def test_uploads_in_batches_and_publishes(self):
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.published_matches_src()
        self.assertEqual((self.state / "uploads").read_text().strip(), "5")

    def test_a_secondary_rate_limit_is_retried(self):
        r = self.run_it(FAIL_UPLOAD="2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("secondary rate limit", r.stderr)
        self.published_matches_src()

    def test_after_a_rate_limit_only_the_missing_files_are_sent_again(self):
        r = self.run_it(FAIL_UPLOAD="2")
        self.assertEqual(r.returncode, 0, r.stderr)
        names = sorted(p.name for p in self.src.iterdir())
        # the refused upload had stored f05; the other four of its batch follow
        self.assertEqual(self.sent()[1:3], [names[5:10], names[6:10]])
        self.assertEqual(self.sleeps(), [60])

    def test_after_a_rate_limit_the_pace_is_halved(self):
        r = self.run_it(RATE="10")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.most_files_in_a_minute(), 10)
        self.reset()
        r = self.run_it(RATE="10", FAIL_UPLOAD="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.published_matches_src()
        self.assertEqual(self.most_files_in_a_minute(), 5)

    def test_a_lasting_rate_limit_gives_up_and_publishes_nothing(self):
        for error in ("HTTP 403: You have exceeded a secondary rate limit", "HTTP 429: Too Many Requests"):
            with self.subTest(error):
                self.reset()
                r = self.run_it(UPLOAD_ERROR=error, GH_RETRY_RATE_ATTEMPTS="6", GH_RETRY_MAX_DELAY="300")
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(len(self.sent()), 6)
                self.assertEqual(self.sleeps(), [60, 120, 240, 300, 300])
                self.assertEqual((self.state / "draft").read_text().strip(), "true")

    def test_another_upload_error_stops_at_once(self):
        r = self.run_it(UPLOAD_ERROR="HTTP 403: Resource not accessible by integration")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Resource not accessible", r.stderr)
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.sleeps(), [])
        self.assertEqual((self.state / "draft").read_text().strip(), "true")

    def test_the_default_pace_keeps_to_80_files_a_minute(self):
        for i in range(23, 170):
            (self.src / f"f{i:03d}-1-aarch64.pkg.tar.zst").write_text(f"pkg {i}\n")
        r = self.run_it(BATCH="40", UPLOAD_SECONDS="9")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.published_matches_src()
        self.assertEqual([len(names) for names in self.sent()], [40, 40, 40, 40, 10])
        self.assertEqual(self.most_files_in_a_minute(), 80)
        # batches 3 and 5 wait for room in the minute, 2 and 4 follow at once
        self.assertEqual(self.sleeps(), [52, 52])

    def test_a_slow_upload_adds_no_pause(self):
        r = self.run_it(RATE="10", UPLOAD_SECONDS="70")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.sent()), 5)
        self.assertEqual(self.sleeps(), [])

    def test_a_resumed_draft_does_not_wait_for_files_it_has(self):
        self.draft()
        for p in sorted(self.src.iterdir())[:-1]:
            (self.state / "assets" / p.name).write_bytes(p.read_bytes())
        r = self.run_it(RATE="5")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.published_matches_src()
        self.assertEqual([len(names) for names in self.sent()], [1])
        self.assertEqual(self.sleeps(), [])

    def test_a_rerun_resumes_a_half_uploaded_draft(self):
        self.draft()
        for p in sorted(self.src.iterdir())[:12]:
            (self.state / "assets" / p.name).write_bytes(p.read_bytes())
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("resuming draft t1", r.stdout)
        self.published_matches_src()
        self.assertEqual((self.state / "uploads").read_text().strip(), "3")

    def test_a_stale_same_name_asset_is_replaced(self):
        self.draft()
        for p in self.src.iterdir():
            (self.state / "assets" / p.name).write_bytes(p.read_bytes())
        (self.state / "assets" / "f03-1-aarch64.pkg.tar.zst").write_text("pkg X\n")  # same size, other content
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.published_matches_src()
        self.assertEqual((self.state / "uploads").read_text().strip(), "1")

    def test_an_unfinished_empty_asset_is_uploaded_again(self):
        self.draft()
        for p in self.src.iterdir():
            (self.state / "assets" / p.name).write_bytes(p.read_bytes())
        (self.state / "assets" / "f07-1-aarch64.pkg.tar.zst").write_bytes(b"")
        (self.state / "starter" / "f07-1-aarch64.pkg.tar.zst").touch()
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.published_matches_src()

    def test_a_stray_asset_is_deleted(self):
        self.draft()
        (self.state / "assets" / "old-1-aarch64.pkg.tar.zst").write_text("old\n")
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.state / "deleted").read_text().split(), ["old-1-aarch64.pkg.tar.zst"])
        self.published_matches_src()

    def test_github_asset_names_are_matched(self):
        (self.src / "aura-1.0.0~b19-1-aarch64.pkg.tar.zst").write_text("aura\n")
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.published_matches_src()
        self.assertTrue((self.state / "assets" / "aura-1.0.0.b19-1-aarch64.pkg.tar.zst").exists())
        r = self.run_it()  # a rerun of a published tag is refused, not re-uploaded
        self.assertNotEqual(r.returncode, 0)

    def test_a_failed_inventory_publishes_nothing(self):
        self.draft()
        for p in self.src.iterdir():
            (self.state / "assets" / p.name).write_bytes(p.read_bytes())
        (self.state / "assets" / "zz-stray.pkg.tar.zst").write_text("stray\n")
        # every listing returns one partial page, then HTTP 503 on all retries
        r = self.run_it(FAIL_LIST_FROM="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("listing the assets of t1 failed", r.stderr)
        self.assertEqual((self.state / "draft").read_text().strip(), "true")
        self.assertTrue((self.state / "assets" / "zz-stray.pkg.tar.zst").exists())

    def test_a_failed_final_check_publishes_nothing(self):
        self.draft()
        for p in self.src.iterdir():
            (self.state / "assets" / p.name).write_bytes(p.read_bytes())
        # listings 1-6 (prune + 5 batches) succeed; the final check before publishing fails
        r = self.run_it(FAIL_LIST_FROM="7")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((self.state / "lists").read_text().strip(), "11")  # 7th listing + 4 retries
        self.assertEqual((self.state / "draft").read_text().strip(), "true")

    def test_a_published_release_is_refused(self):
        (self.state / "exists").touch()
        (self.state / "draft").write_text("false\n")
        r = self.run_it()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("already published", r.stderr)

    def test_batched_sha256sum_parity_and_single_invocation(self):
        # Add tricky filenames including leading dash, tilde, plus, and underscore.
        (self.src / "-dash-1.0-1-aarch64.pkg.tar.zst").write_text("dash\n")
        (self.src / "aura-1.0.0~b19+git1-1-aarch64.pkg.tar.zst").write_text("tilde-plus\n")
        real_sha = shutil.which("sha256sum")
        wrapper = pathlib.Path(f"{self.d}/bin/sha256sum")
        wrapper.write_text(
            f"#!/bin/bash\n"
            f"echo \"$#\" >> \"$FAKE_DIR/sha256sum_calls\"\n"
            f"exec {real_sha} \"$@\"\n"
        )
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.published_matches_src()
        # Only gh-release-paced's single batched call (plus calls from FAKE's api --paginate per asset);
        # verify the first call was batched across all 25 files (args: "--" + 25 files = 26).
        calls = [int(n) for n in (self.state / "sha256sum_calls").read_text().split()]
        self.assertEqual(calls[0], 26)


class PlanStep(unittest.TestCase):
    """The tag check of publish.yml's plan step, run with a fake gh-retry."""
    WORKFLOW = "publish.yml"

    def run_check(self, draft):
        text = (ROOT / ".github" / "workflows" / self.WORKFLOW).read_text()
        m = re.search(r"\n( +)draft=\$\(.*?\n\1fi\n", text, re.S)
        self.assertIsNotNone(m)
        d = tempfile.mkdtemp()
        os.makedirs(f"{d}/scripts")
        fake = pathlib.Path(f"{d}/scripts/gh-retry")
        body = "exit 1" if draft is None else f"echo {draft}"
        fake.write_text(f"#!/bin/bash\n{body}\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        env = dict(os.environ, GITHUB_WORKSPACE=d, RELEASE_TAG="testing-1", GITHUB_REPOSITORY="x/y")
        # cwd is the fake workspace: publish-edge.yml calls scripts/gh-retry relative to it
        return subprocess.run(["bash", "-euo", "pipefail", "-c", m.group(0)], env=env, capture_output=True, text=True,
                              cwd=d)

    def test_no_release_passes(self):
        self.assertEqual(self.run_check(None).returncode, 0)

    def test_a_draft_passes(self):
        r = self.run_check("true")
        self.assertEqual(r.returncode, 0)
        self.assertIn("resumes it", r.stderr)

    def test_a_published_release_is_refused(self):
        self.assertNotEqual(self.run_check("false").returncode, 0)

    def test_the_release_step_publishes_through_gh_release_paced(self):
        text = (ROOT / ".github" / "workflows" / self.WORKFLOW).read_text()
        self.assertIn('"$GITHUB_WORKSPACE/scripts/gh-release-paced" "$RELEASE_TAG"', text)
        self.assertNotRegex(text, r"gh(-retry\"?)? release create")


class EdgePlanStep(PlanStep):
    """The same checks for publish-edge.yml, whose release also goes through gh-release-paced."""
    WORKFLOW = "publish-edge.yml"


if __name__ == "__main__":
    unittest.main()
