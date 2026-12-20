"""Exercise the packaged V4L2 pipeline tails without a display or an encoder."""
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / 'packages/gnome-shell-aurora'
PATCH = '0005-screencastService-Add-V4L2-H.264-hardware-encoder-pi.patch'


def pipelines():
    # Start at the downloaded NV12 frame for GL, or Mutter's BGRx for memfd.
    text = (RECIPE / PATCH).read_text()
    js = ''.join(line[1:] for line in text.splitlines(keepends=True) if line.startswith('+'))
    for mode, start, fmt in [('dmabuf', 'gldownload !', 'NV12'), ('memfd', 'max-framerate=%F/1 !', 'BGRx')]:
        config = js.split(f"id: 'hwenc-{mode}-h264-v4l2'", 1)[1].split('},', 1)[0]
        tail = config.split(start, 1)[1].split('v4l2h264enc ', 1)[0]
        yield mode, fmt, tail.replace('\\\n', '').replace('%T', '1').split()


class ScreencastTests(unittest.TestCase):
    def test_both_paths_scale_before_encoding(self):
        for mode, _, elements in pipelines():
            with self.subTest(mode=mode):
                self.assertEqual(elements[0], 'videoscale' if mode == 'dmabuf' else 'videoconvertscale')
                self.assertIn('video/x-raw,format=NV12,pixel-aspect-ratio=1/1', elements)

    @unittest.skipUnless(shutil.which('gst-launch-1.0'), 'requires GStreamer tools and base plugins')
    def test_negotiate_stepwise_encoder_caps(self):
        # VIDIOC_ENUM_FRAMESIZES from the reporter's AVE device, fedora-aurora#935.
        sink = 'video/x-raw,format=NV12,width=(int)[320,4096,2],height=(int)[240,4096,2]'
        for mode, fmt, elements in pipelines():
            for w, h in [(883, 622), (882, 623), (917, 681), (99, 73), (960, 1384)]:
                with self.subTest(mode=mode, size=(w, h)):
                    source = f'video/x-raw,format={fmt},width={w},height={h},framerate=30/1'
                    result = subprocess.run(
                        ['gst-launch-1.0', '-v', 'videotestsrc', 'num-buffers=1', '!', source,
                         '!', *elements, 'capsfilter', 'caps=' + sink, '!', 'fakesink'],
                        capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    if (w, h) == (960, 1384):
                        line = next(s for s in result.stdout.splitlines() if 'GstFakeSink' in s)
                        self.assertRegex(line, r'width=\(int\)960, height=\(int\)1384\b')
