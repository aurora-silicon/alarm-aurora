"""The ALARM Edge channel: an `[aurora-edge]` overlay ahead of `[aurora]`.

ALARM is rolling: [core], [extra] and [alarm] move every day, and Aurora's
Testing userspace moves with them. The Edge overlay therefore carries only the
kernel and Mesa built from one qualified aurora-edge pair; every other package
comes from [aurora] (Testing), exactly as Testing users get it. The overlay
moves only when the aurora-distributions Edge train that names it is adopted.
"""
import re

TAG = re.compile(r'edge-[0-9]{8}\.[1-9][0-9]*')
TESTING_TAG = re.compile(r'testing-[0-9]{8}\.[1-9][0-9]*')
REVISION = re.compile(r'[0-9a-f]{40}')
SHA256 = re.compile(r'[0-9a-f]{64}')
BASE_FIELDS = ('tag', 'packaging_commit', 'manifest_sha256', 'database_sha256', 'provenance_sha256')
SOURCE_BRANCHES = {'linux': 'main', 'mesa': 'aurora-wip'}
FEED = 'https://aurorasilicon.org/alarm-aurora/edge/aarch64'
TESTING_FEED = 'https://aurorasilicon.org/alarm-aurora/testing/aarch64'
RELEASES = 'https://github.com/aurora-silicon/alarm-aurora/releases/download/'
DATABASE = 'aurora-edge'
# Recipes (pkgbase) built from the pair, by family; each family has one version.
FAMILIES = {'kernel': ('linux-aurora',),
            'mesa': ('mesa-aurora', 'mesa-aurora-fex-guest', 'aurora-flatpak-gl')}
STAGING_PATHS = ('sources.json',) + tuple('packages/' + base + '/' for bases in FAMILIES.values() for base in bases)
SECTION = '[{name}]\nSigLevel = Required DatabaseRequired\nServer = {server}\n\n'


def snapshot(tag):
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        raise ValueError('invalid immutable Edge snapshot tag: %r' % (tag,))
    return tag


def testing_snapshot(tag):
    if not isinstance(tag, str) or not TESTING_TAG.fullmatch(tag):
        raise ValueError('invalid immutable Testing base tag: %r' % (tag,))
    return tag


def family(pkgbase):
    return next((key for key, bases in FAMILIES.items() if pkgbase in bases), None)


def select(rows):
    """(pkgbase, pkgname, version) rows of an Edge build: the overlay's package names."""
    versions, builds, names = {}, {}, []
    for pkgbase, pkgname, version in rows:
        kind = family(pkgbase)
        if kind is None:
            raise ValueError('not a kernel or Mesa package: ' + pkgname)
        # One recipe builds one full version; the recipes of a family share pkgver.
        builds.setdefault(pkgbase, set()).add(version)
        versions.setdefault(kind, set()).add(version.rsplit('-', 1)[0])
        names.append(pkgname)
    if (set(versions) != set(FAMILIES) or any(len(found) != 1 for found in versions.values())
            or any(len(found) != 1 for found in builds.values())):
        raise ValueError('the Edge build must carry one version of the kernel and one of Mesa')
    if len(set(names)) != len(names):
        raise ValueError('duplicate Edge package')
    return sorted(names)


def _array_items(value):
    """Words of a bash array or scalar assignment, without comments or quotes."""
    if value.startswith('('):
        value = value[1:-1]
    words = []
    for line in value.splitlines():
        words += line.split('#', 1)[0].split()
    return [word.strip('\'"') for word in words if word.strip('\'"')]


def _expand(item, pkgbuild):
    base = re.findall(r'(?m)^pkgbase=([A-Za-z0-9@._+-]+)\s*$', pkgbuild)
    if base:
        item = item.replace('${pkgbase}', base[-1]).replace('$pkgbase', base[-1])
    return item


def pkgnames(pkgbuild):
    """The split packages a recipe declares: its last `pkgname=` assignment, read as text.

    Only `$pkgbase`/`${pkgbase}` is expanded; anything else is refused rather than run.
    """
    values = re.findall(r'(?m)^pkgname=(\([^)]*\)|\S+)', pkgbuild)
    if not values:
        raise ValueError('the recipe declares no pkgname')
    result = []
    for item in _array_items(values[-1]):
        item = _expand(item, pkgbuild)
        if not re.fullmatch(r'[A-Za-z0-9@._+-]+', item):
            raise ValueError('cannot read pkgname entry %r without running the recipe' % item)
        result.append(item)
    return result


def provided_names(pkgbuild):
    """Names in a recipe's `provides=` arrays that are literal text (versions dropped).

    A computed name (any other variable) is left to the databases the recipe's
    packages were published in, which carry every provide as built.
    """
    result = []
    for value in re.findall(r'(?m)^\s*provides\+?=(\([^)]*\)|\S+)', pkgbuild):
        for item in _array_items(value):
            name = re.split(r'[<>=]', _expand(item, pkgbuild), maxsplit=1)[0]
            if re.fullmatch(r'[A-Za-z0-9@._+-]+', name) and name not in result:
                result.append(name)
    return result


def check_complete(names, expected):
    """The overlay must carry every split package of its recipes, and nothing else."""
    missing = sorted(set(expected) - set(names))
    extra = sorted(set(names) - set(expected))
    if missing or extra:
        raise ValueError('Edge overlay split packages differ from the recipes: missing %s, extra %s'
                         % (', '.join(missing) or 'none', ', '.join(extra) or 'none'))


def check_staging_files(paths):
    """An edge-staging branch differs from main only in the pair pins and their recipes."""
    outside = [path for path in paths if path != 'sources.json'
               and not any(path.startswith(prefix) for prefix in STAGING_PATHS[1:])]
    if outside:
        raise ValueError('edge staging changes files outside the kernel and Mesa recipes: ' + ', '.join(outside))


def source(name, revision, tree):
    if not REVISION.fullmatch(revision or '') or not REVISION.fullmatch(tree or ''):
        raise ValueError('invalid %s revision or tree' % name)
    return {'repository': 'aurora-silicon/' + name, 'branch': SOURCE_BRANCHES[name],
            'revision': revision, 'tree': tree}


def packaged_sources(sources, trees):
    mesa = {sources[name]['commit'] for name in ('mesa-aurora', 'mesa-aurora-fex-guest', 'aurora-flatpak-gl')
            if name in sources}
    if len(mesa) != 1:
        raise ValueError('the Edge build must package one Mesa revision')
    return {'linux': source('linux', sources['kernel-aurora']['commit'], trees['linux']),
            'mesa': source('mesa', mesa.pop(), trees['mesa'])}


def edge_base(sources):
    """Validate `edge-sources.json` and return its `base` record, or None for legacy overlays."""
    if not isinstance(sources, dict) or sources.get('schema') != 1 or sources.get('channel') != 'edge':
        raise ValueError('not an Edge snapshot record')
    if 'base' not in sources:
        return None
    base = sources['base']
    if not isinstance(base, dict) or set(base) != set(BASE_FIELDS):
        raise ValueError('invalid Edge base record')
    testing_snapshot(base['tag'])
    if not isinstance(base['packaging_commit'], str) or not REVISION.fullmatch(base['packaging_commit']):
        raise ValueError('invalid Edge base packaging commit')
    for field in ('manifest_sha256', 'database_sha256', 'provenance_sha256'):
        if not isinstance(base[field], str) or not SHA256.fullmatch(base[field]):
            raise ValueError(f'invalid Edge base {field}')
    return base


def image_base(sources, release_tag):
    """Require an Edge image's Testing tag to match the overlay's recorded base, if any."""
    base = edge_base(sources)
    if base is None:
        return None
    if release_tag != base['tag']:
        raise ValueError(f'Edge overlay requires base {base["tag"]}, got {release_tag!r}')
    return base


def edge_gate(record, tag, sources):
    """Serve on Edge only the overlay the adopted aurora-distributions Edge train names."""
    entry = ((record or {}).get('distributions') or {}).get('arch') or {}
    if (not record or record.get('schema_version') not in (1, 2, 3)
            or entry.get('repository') != 'aurora-silicon/alarm-aurora' or entry.get('snapshot') != snapshot(tag)):
        raise ValueError(f'{tag} is not the ALARM snapshot of the adopted Edge train')
    if (sources or {}).get('schema') != 1 or sources.get('channel') != 'edge' \
            or sources.get('packaged_sources') != record.get('pair'):
        raise ValueError(f'{tag} packaged another Linux/Mesa pair than the adopted Edge train')


def add_sections(text, testing_tag, edge_tag=None):
    """Build-time pacman.conf: Aurora's immutable releases ahead of [core]."""
    at = text.index('[core]')
    sections = ''
    if edge_tag is not None:
        sections += SECTION.format(name=DATABASE, server=RELEASES + snapshot(edge_tag))
    sections += SECTION.format(name='aurora', server=RELEASES + testing_tag)
    sections += '[asahi-alarm]\nServer = https://github.com/asahi-alarm/asahi-alarm/releases/download/$arch\n\n'
    return text[:at] + sections + text[at:]


def seal(text, testing_tag, edge_tag=None, channel='testing'):
    """After assembly the installed system follows the feeds, never the build releases."""
    text = text.replace(RELEASES + testing_tag + '\n',
                        f'https://aurorasilicon.org/alarm-aurora/{"testing" if edge_tag else channel}/aarch64\n')
    if edge_tag is not None:
        text = text.replace(RELEASES + snapshot(edge_tag) + '\n', FEED + '\n')
    return text
