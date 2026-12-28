"""Exercise the packaged V4L2 pipeline tails without a display or an encoder."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / 'packages/gnome-shell-aurora'
PATCH = '0005-screencastService-Add-V4L2-H.264-hardware-encoder-pi.patch'


def _can_run_gl_pipeline(env):
    if not shutil.which('gst-inspect-1.0'):
        return False
    if subprocess.run(
        ['gst-inspect-1.0', 'glcolorscale'],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
    ).returncode != 0:
        return False
    return subprocess.run(
        ['gst-launch-1.0', 'videotestsrc', 'num-buffers=1', '!', 'glupload', '!', 'gldownload', '!', 'fakesink'],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
    ).returncode == 0


def pipelines():
    text = (RECIPE / PATCH).read_text()
    js = ''.join(line[1:] for line in text.splitlines(keepends=True) if line.startswith('+'))
    for mode in ('dmabuf', 'memfd'):
        config = js.split(f"id: 'hwenc-{mode}-h264-v4l2'", 1)[1].split('},', 1)[0]
        raw = config.split("pipelineString:", 1)[1].split('v4l2h264enc ', 1)[0]
        raw = raw.replace('\\\n', '').strip().lstrip("'").replace('%F', '60').replace('%T', '1')
        yield mode, raw.split()


class ScreencastTests(unittest.TestCase):
    def test_both_paths_scale_and_pin_par_upstream(self):
        for mode, elements in pipelines():
            with self.subTest(mode=mode):
                self.assertEqual(elements[0], 'capsfilter')
                self.assertIn('pixel-aspect-ratio=1/1', elements[1])
                self.assertIn('video/x-raw,format=NV12,pixel-aspect-ratio=1/1', elements)
                if mode == 'dmabuf':
                    # Scale on GPU before gldownload; videoscale after gldownload
                    # aborts in gst_value_subtract_int_range_int_range on stepped caps.
                    self.assertNotIn('videoscale', elements)
                    gl_chain = ' '.join(elements)
                    self.assertIn(
                        'glupload ! glcolorconvert ! glcolorscale ! glcolorconvert ! gldownload !',
                        gl_chain,
                    )
                else:
                    self.assertIn('videoconvertscale', elements)

    @unittest.skipUnless(shutil.which('gst-launch-1.0'), 'requires GStreamer tools and base plugins')
    def test_negotiate_stepwise_encoder_caps(self):
        # VIDIOC_ENUM_FRAMESIZES from the reporter's AVE device, fedora-aurora#935.
        sink = 'video/x-raw,format=NV12,width=(int)[320,4096,2],height=(int)[240,4096,2]'
        gl_env = dict(
            os.environ,
            GST_GL_WINDOW='surfaceless',
            GST_GL_PLATFORM='egl',
            LIBGL_ALWAYS_SOFTWARE='1',
        )
        has_gl = _can_run_gl_pipeline(gl_env)
        for mode, elements in pipelines():
            if mode == 'dmabuf' and not has_gl:
                continue
            # Drop memory:DMABuf feature for headless videotestsrc simulation while
            # keeping the exact upstream capsfilter, GL/memfd chain, and downstream caps.
            test_elements = [
                e.replace('(memory:DMABuf)', '') if e.startswith('caps=video/x-raw') else e
                for e in elements
            ]
            run_env = gl_env if mode == 'dmabuf' else None
            # First verify unfixed upstream caps negotiate cleanly (catches gldownload
            # stepped-range subtraction SIGABRT without fixing width/height upfront).
            with self.subTest(mode=mode, size='unfixed'):
                result = subprocess.run(
                    ['gst-launch-1.0', 'videotestsrc', 'num-buffers=1', '!',
                     *test_elements, 'capsfilter', 'caps=' + sink, '!', 'fakesink'],
                    env=run_env, capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)

            for w, h in [(883, 622), (882, 623), (917, 681), (99, 73), (960, 1384), (5120, 2880)]:
                with self.subTest(mode=mode, size=(w, h)):
                    source = f'video/x-raw,format=BGRx,width={w},height={h},framerate=30/1'
                    result = subprocess.run(
                        ['gst-launch-1.0', '-v', 'videotestsrc', 'num-buffers=1', '!', source,
                         '!', *test_elements, 'capsfilter', 'caps=' + sink, '!', 'fakesink'],
                        env=run_env, capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    if (w, h) == (960, 1384):
                        line = next(s for s in result.stdout.splitlines() if 'GstFakeSink' in s)
                        self.assertRegex(line, r'width=\(int\)960, height=\(int\)1384\b')
