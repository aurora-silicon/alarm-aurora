#!/usr/bin/env python3
"""Verify every Edge package before the overlay enters the signing environment."""
import json
import os
from pathlib import Path
import sys

import pkg_provenance


def verify(metadata, directory, repository, edge_revision):
    # The publisher already checked the staging diff, source pair and run.
    # Only the kernel artifact from an explicitly admitted revision can use GCP.
    invocations = pkg_provenance.gcp_build_invocations(
        metadata, repository, 'linux-aurora', edge_revision=edge_revision)
    for path in sorted(directory.rglob('*.pkg.tar.*')):
        if path.name.endswith('.sig'):
            continue
        kernel = path.relative_to(directory).parts[0] == 'linux-aurora'
        pkg_provenance.verify_package(
            path, repository, metadata['head_sha'], invocations if kernel else {},
            source_ref='refs/heads/' + metadata['head_branch'])


if __name__ == '__main__':
    verify(json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2]),
           os.environ['GITHUB_REPOSITORY'], os.environ.get('AURORA_ALARM_GCP_EDGE_REVISION', ''))
