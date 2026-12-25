"""Review new *_in_impl calls outside seat input tasks in GNU-style Mutter diffs."""
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
CALL = re.compile(r'\b(\w+_in_impl)\s*\(')
TASK = re.compile(r'^(\w+)\s*\(GTask\s*\*\w+\)\s*\n\{(.*?)^\}', re.M | re.S)


def unchecked_calls(patch):
    # Use the new side of each diff. Keep context for multi-line expressions,
    # but report only additions. A hunk boundary ends any known callback.
    for diff in re.split(r'(?=^\+\+\+ \S+)', patch, flags=re.M):
        if not re.search(r'^\+\+\+ \S+\.[ch](?:\t.*)?$', diff, re.M):
            continue
        hunks = re.split(r'^@@ .*?@@.*\n', diff, flags=re.M)[1:]
        parts = []
        for hunk in hunks:
            lines = [line for line in hunk.splitlines() if line.startswith(('+', ' '))]
            source = '\n'.join(line[1:] for line in lines)
            # Ignore comments and literals without changing source offsets.
            source = re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"',
                            lambda m: re.sub(r'[^\n]', ' ', m[0]), source, flags=re.S)
            parts.append((lines, source))
        code = '\n'.join(source for _, source in parts)
        callbacks = set(re.findall(
            r'meta_seat_impl_run_input_task\s*\([^;]*?\(GSourceFunc\)\s*(\w+)\s*\)', code))
        for lines, source in parts:
            safe = [m.span(2) for m in TASK.finditer(source) if m[1] in callbacks]
            for call in CALL.finditer(source):
                start = source.count('\n', 0, call.start())
                end = source.count('\n', 0, call.end())
                if not any(line.startswith('+') for line in lines[start:end + 1]):
                    continue
                # GNU-style function definitions and prototypes.
                prefix = source[source.rfind('\n', 0, call.start()) + 1:call.start()]
                if not prefix and re.match(r'[^;{}]*\)\s*\{', source[call.end():]):
                    continue
                if re.fullmatch(r'(?:static\s+)?void\s+', prefix):
                    continue
                if not any(a <= call.start() < b for a, b in safe):
                    yield call[1]


class MutterInputTests(unittest.TestCase):
    def test_no_unchecked_impl_calls(self):
        patches = sorted(ROOT.glob('packages/mutter*/**/*.patch'))
        self.assertTrue(patches)
        for patch in patches:
            with self.subTest(patch=patch.relative_to(ROOT)):
                self.assertEqual(list(unchecked_calls(patch.read_text())), [])

    def test_original_scroll_setter(self):
        patch = """+++ b/src/backends/native/meta-input-settings-native.c
@@ -307,0 +307,9 @@
+static void
+meta_input_settings_native_set_scroll_speed (MetaInputSettings  *settings,
+                                             ClutterInputDevice *device,
+                                             double              factor)
+{
+  meta_input_device_native_set_scroll_speed_in_impl (META_INPUT_DEVICE_NATIVE (device),
+                                                     factor);
+}
+
"""
        self.assertEqual(list(unchecked_calls(patch)),
                         ['meta_input_device_native_set_scroll_speed_in_impl'])

    def test_only_the_registered_task_can_call_impl(self):
        patch = """+++ b/src/backends/native/example.c
@@ -1,2 +1,14 @@
+static gboolean
+apply_speed (GTask *task)
+{
+  set_speed_in_impl (device);
+  return G_SOURCE_REMOVE;
+}
+
 void
 update (void)
+{
+  meta_seat_impl_run_input_task (seat, task, (GSourceFunc) apply_speed);
+  set_speed_in_impl
+    (other);
+}
"""
        self.assertEqual(list(unchecked_calls(patch)), ['set_speed_in_impl'])
