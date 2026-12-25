"""Verify compiler cache and nproc parallelism wiring."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

try:
    import yaml
except ImportError:  # pragma: no cover - optional on minimal CI runners
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
PKGBUILD = ROOT / 'packages/linux-aurora/PKGBUILD'
CI_BUILD = ROOT / 'scripts/ci-build-package'
WORKFLOW = ROOT / '.github/workflows/packages.yml'
CACHE_SHA = '0057852bfaa89a56745cba8c7296529d2fc39830'


def _section(text, header):
    return text.split(f'\n{header}() {{\n', 1)[1].split('\n}\n', 1)[0]


class KernelBuildCacheTests(unittest.TestCase):
    def test_pkgbuild_uses_stable_dir_nproc_and_parallel_phases(self):
        text = PKGBUILD.read_text()
        makedeps = re.search(r'(?ms)^makedepends=\((.*?)\)', text)
        self.assertIsNotNone(makedeps)
        self.assertIn('ccache', makedeps.group(1).split())

        # No hardcoded -j10 fallback anywhere in PKGBUILD.
        self.assertNotIn('OMARCHY_BUILD_JOBS:-10', text)
        self.assertIn('OMARCHY_BUILD_JOBS:-$(nproc)', text)
        self.assertIn('Kernel build parallelism: $_jobs jobs (nproc=$(nproc))', text)

        # Stable commit-invariant directory name (moved, not symlinked, so
        # Kbuild's realpath-based abs_srctree stays invariant across commits).
        prepare = _section(text, 'prepare')
        self.assertIn('mv "$srcdir/$_srcname" "$srcdir/linux-aurora"', prepare)
        self.assertNotIn('cd $_srcname', text)
        for fn in ('prepare', 'build', '_package', '_package-headers', 'package_aurora-userpages'):
            self.assertIn('cd "$srcdir/linux-aurora"', _section(text, fn), fn)

        # Parallel flags on prepare, build (Image modules dtbs + apfs), and modules_install.
        self.assertIn('_make O="$PWD/build/base" -j"$_jobs" prepare', prepare)
        build = _section(text, 'build')
        self.assertIn('_make O="$PWD/build/base" -j"$_jobs" Image modules dtbs', build)
        self.assertRegex(build, r'_make -C "\$srcdir/apfs-\$_apfs_commit/kmod" KDIR="\$PWD/build/base" \\\s+-j"\$_jobs" modules')
        pkg = _section(text, '_package_kernel')
        self.assertIn('_make O="$O" -j"$_jobs" INSTALL_MOD_PATH="$pkgdir/usr" INSTALL_MOD_STRIP=1 modules_install', pkg)
        self.assertIn('-j"$_jobs" INSTALL_MOD_PATH="$pkgdir/usr"', pkg)

    def test_pkgbuild_make_helper_uses_single_word_ccache_wrappers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fakebin = root / 'bin'
            fakebin.mkdir()
            srcdir = root / 'src'
            srcdir.mkdir()
            ccache_dir = root / 'ccache'
            ccache_dir.mkdir()
            log = root / 'make.args'

            (fakebin / 'make').write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > "{log}"\n')
            (fakebin / 'rustup').write_text('#!/bin/bash\necho /usr/bin/rustfmt\n')
            (fakebin / 'ccache').write_text('#!/bin/bash\nexit 0\n')
            for name in ('make', 'rustup', 'ccache'):
                (fakebin / name).chmod(0o755)

            env = {
                'PATH': f'{fakebin}:{os.environ["PATH"]}',
                'srcdir': str(srcdir),
                'CCACHE_DIR': str(ccache_dir),
            }
            res = subprocess.run(
                ['bash', '-euo', 'pipefail', '-c', 'source "$1" && _make O=out prepare', 'test', str(PKGBUILD)],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertEqual(res.returncode, 0)
            args = log.read_text().splitlines()
            expected_clang = str(srcdir / 'ccache-bin/clang')
            expected_clangxx = str(srcdir / 'ccache-bin/clang++')
            self.assertIn(f'CC={expected_clang}', args)
            self.assertIn(f'HOSTCC={expected_clang}', args)
            self.assertIn(f'HOSTCXX={expected_clangxx}', args)
            # Single-word paths (no spaces that break rust/Makefile -Clinker=$(HOSTCC)).
            for item in (expected_clang, expected_clangxx):
                self.assertNotIn(' ', item)
                self.assertTrue(Path(item).is_symlink())
                self.assertEqual(os.readlink(item), str(fakebin / 'ccache'))

            # Without CCACHE_DIR, CC/HOSTCC/HOSTCXX are not overridden.
            log.unlink()
            env.pop('CCACHE_DIR')
            subprocess.run(
                ['bash', '-euo', 'pipefail', '-c', 'source "$1" && _make O=out prepare', 'test', str(PKGBUILD)],
                env=env, capture_output=True, text=True, check=True,
            )
            args_no_cache = log.read_text().splitlines()
            self.assertFalse(any(a.startswith(('CC=', 'HOSTCC=', 'HOSTCXX=')) for a in args_no_cache))

    def test_ci_build_package_forwards_jobs_and_ccache(self):
        text = CI_BUILD.read_text()
        self.assertIn('jobs="${OMARCHY_BUILD_JOBS:-${AURORA_BUILD_JOBS:-$(nproc)}}"', text)
        self.assertIn('Package build parallelism: $jobs jobs (nproc=$(nproc))', text)
        self.assertIn('chown -R builder:builder "$CCACHE_DIR"', text)
        self.assertIn('chmod -R u+rwX "$CCACHE_DIR"', text)
        for var in (
            'OMARCHY_BUILD_JOBS=$jobs',
            'MAKEFLAGS=-j$jobs',
            'CCACHE_DIR=$CCACHE_DIR',
            'CCACHE_MAXSIZE=',
            'CCACHE_COMPRESSION=',
            'CCACHE_COMPRESSIONLEVEL=',
            'CCACHE_COMPILERCHECK=',
            'CCACHE_NOHASHDIR=',
            'CCACHE_BASEDIR=/tmp/package-build/src',
            'CCACHE_SLOPPINESS=',
        ):
            self.assertIn(var, text)
        self.assertIn('runuser -u builder -- env "${build_env[@]}" ccache --zero-stats', text)
        self.assertIn('runuser -u builder -- env "${build_env[@]}" makepkg --syncdeps --noconfirm', text)
        self.assertIn('runuser -u builder -- env "${build_env[@]}" ccache --show-stats', text)

    def test_packages_workflow_wires_nproc_and_main_only_ccache(self):
        text = WORKFLOW.read_text()
        self.assertIn(f'actions/cache/restore@{CACHE_SHA}', text)
        self.assertIn(f'actions/cache/save@{CACHE_SHA}', text)
        key = "alarm-ccache-v1-${{ matrix.package }}-${{ runner.arch }}-${{ hashFiles(format('packages/{0}/**', matrix.package), 'images/base.json') }}"
        self.assertEqual(text.count(f'key: {key}'), 2)
        self.assertIn('alarm-ccache-v1-${{ matrix.package }}-${{ runner.arch }}-\n', text)
        self.assertIn("success() && steps.ccache.outcome == 'success' &&", text)
        self.assertIn("steps.ccache.outputs.cache-hit != 'true'", text)
        self.assertIn("github.ref == 'refs/heads/main' && github.event_name != 'pull_request'", text)
        self.assertIn('linux-aurora) ccache_size=5G ;;', text)
        self.assertIn('mesa-aurora) ccache_size=2G ;;', text)
        self.assertIn('-e OMARCHY_BUILD_JOBS="$jobs"', text)
        self.assertIn('Runner parallelism: nproc=$(nproc) OMARCHY_BUILD_JOBS=$jobs', text)
        for env_flag in (
            '-e CCACHE_DIR=/src/cache/ccache',
            '-e CCACHE_MAXSIZE="$ccache_size"',
            '-e CCACHE_COMPRESSION=true',
            '-e CCACHE_COMPRESSIONLEVEL=6',
            '-e CCACHE_COMPILERCHECK=content',
            '-e CCACHE_NOHASHDIR=true',
            '-e "CCACHE_SLOPPINESS=time_macros,file_macro,locale,pch_defines,include_file_ctime,include_file_mtime,random_seed"',
        ):
            self.assertIn(env_flag, text)

    def test_docker_gets_ccache_arguments_for_exactly_the_cached_packages(self):
        text = WORKFLOW.read_text()
        cached = json.loads(re.search(r"fromJSON\('(\[[^']+\])'\), matrix\.package", text).group(1))
        script = text.split('          ccache_args=()\n', 1)[1].split('          docker run ', 1)[0]
        script = 'ccache_args=()\n' + script.replace("'${{ matrix.package }}'", '"$1"') + 'printf "%s\\n" "${ccache_args[@]}"\n'
        for package in (*cached, 'libinput'):
            with self.subTest(package=package), tempfile.TemporaryDirectory() as tmpdir:
                args = subprocess.run(['bash', '-euo', 'pipefail', '-c', script, 'test', package], cwd=tmpdir,
                                      capture_output=True, text=True, check=True).stdout.split('\n')
                self.assertEqual('CCACHE_DIR=/src/cache/ccache' in args, package in cached)
                links = any(arg.startswith('PATH=/usr/lib/ccache/bin:') for arg in args)
                self.assertEqual(links, package in cached and package not in ('linux-aurora', 'mesa-aurora'))

    def test_packages_workflow_yaml_and_shell_syntax(self):
        subprocess.run(['bash', '-n', str(PKGBUILD)], check=True)
        subprocess.run(['bash', '-n', str(CI_BUILD)], check=True)
        if yaml is None:
            self.skipTest('PyYAML not installed')
        data = yaml.safe_load(WORKFLOW.read_text())
        self.assertIn('kernel', data['jobs'])
        step_names = [s.get('name') for s in data['jobs']['kernel']['steps']]
        self.assertIn('Restore compiler cache', step_names)
        self.assertIn('Save compiler cache', step_names)


if __name__ == '__main__':
    unittest.main()
