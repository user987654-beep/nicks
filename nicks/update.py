"""Optional release notices and explicit updates of the public Git installation.

No provider calls or third-party packages. Automatic invocations only read the
cache and reserve a detached, bounded check; installation is always explicit.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.request
import uuid

REPOSITORY = 'https://github.com/user987654-beep/nicks.git'
API = 'https://api.github.com/repos/user987654-beep/nicks/git/matching-refs/tags/v'
TTL = 86400
TIMEOUT = 10.0
BACKOFF = 3600
MAX_RESPONSE = 4 * 1024 * 1024
INSTRUCTIONS = 'Run `nicks update` to update a clean public Git installation; see docs/UPDATES.md for other installations.'
SEMVER = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
                    r'(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?'
                    r'(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?')


class UpdateError(ValueError):
    pass


def version(value):
    """SemVer precedence, including installed prereleases; build metadata is neutral."""
    match = SEMVER.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError('invalid semantic version')
    pre = match[4]
    parts = pre.split('.') if pre else []
    if any(p.isdigit() and len(p) > 1 and p[0] == '0' for p in parts):
        raise ValueError('invalid prerelease identifier')
    return (*map(int, match.group(1, 2, 3)), not bool(pre),
            tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts))


def _release(value):
    if not isinstance(value, dict):
        raise ValueError('invalid release')
    tag = value['tag']
    if tag != 'v' + value['version'] or not version(value['version'])[3]:
        raise ValueError('not a stable release')
    if (value['type'] not in ('tag', 'commit')
            or not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', value['sha'])):
        raise ValueError('invalid release identity')
    return {k: value[k] for k in ('tag', 'version', 'type', 'sha')}


def fetch_latest():
    # This project publishes annotated tags, not GitHub Release objects.
    request = urllib.request.Request(API, headers={
        'Accept': 'application/vnd.github+json', 'User-Agent': 'Council-of-Nicks-update'})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise UpdateError('release index exceeds the response limit')
    refs = json.loads(raw)
    if not isinstance(refs, list):
        raise UpdateError('invalid release index')
    releases = []
    for ref in refs:
        try:
            tag = ref['ref'].removeprefix('refs/tags/')
            if not ref['ref'].startswith('refs/tags/v'):
                continue
            releases.append(_release(dict(tag=tag, version=tag[1:], **ref['object'])))
        except (ValueError, KeyError, TypeError):
            continue
    if not releases:
        raise UpdateError('no stable releases found')
    return max(releases, key=lambda r: (version(r['version']), '+' not in r['version'], r['tag']))


def _bounded_fetch():
    # Socket timeouts alone do not bound DNS or a slowly trickling response.
    results = queue.Queue()
    def run():
        try:
            results.put((fetch_latest(), None))
        except Exception as exc:
            results.put((None, exc))
    threading.Thread(target=run, daemon=True).start()
    try:
        result, error = results.get(timeout=TIMEOUT)
    except queue.Empty:
        raise UpdateError('release check timed out') from None
    if error:
        raise UpdateError('release check unavailable') from error
    return _release(result)


def cache_dir():
    base = Path(os.environ.get('XDG_CACHE_HOME', ''))
    if not base.is_absolute():
        base = Path.home() / '.cache'
    return base / 'nicks'


@contextmanager
def _lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            try:
                yield True
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)


def _read():
    try:
        path = cache_dir() / 'updates.json'
        if path.stat().st_size > 65536:
            return {}
        value = json.loads(path.read_text())
        if value.get('schema') != 1:
            return {}
        for field in ('next_check', 'checked_at', 'failures', 'lease_until'):
            number = value.get(field, 0)
            if not isinstance(number, (int, float)) or not math.isfinite(number) or number < 0:
                return {}
        if value.get('latest'):
            value['latest'] = _release(value['latest'])
            if not value.get('checked_at'):
                return {}
        return value
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _write(value):
    root = cache_dir()
    temp = root / ('updates.' + uuid.uuid4().hex + '.tmp')
    try:
        temp.write_text(json.dumps(dict(value, schema=1)) + '\n')
        os.replace(temp, root / 'updates.json')
    finally:
        temp.unlink(missing_ok=True)


def _refresh(value):
    value = dict(value)
    value.pop('lease', None)
    value.pop('lease_until', None)
    try:
        value.update(latest=_bounded_fetch(), checked_at=time.time(), failures=0)
        value['next_check'] = value['checked_at'] + TTL
    except UpdateError:
        value['failures'] = min(6, int(value.get('failures', 0)) + 1)
        value['next_check'] = time.time() + min(TTL, BACKOFF * 2 ** (value['failures'] - 1))
    _write(value)
    return value


def refresh_worker(token):
    try:
        with _lock(cache_dir() / 'updates.lock') as acquired:
            value = _read()
            if acquired and value.get('lease') == token:
                _refresh(value)
    except (OSError, ValueError):
        pass  # Notifications must never break the invoking workflow.


def automatic(argv):
    if (os.environ.get('NICKS_NO_UPDATE_CHECK') == '1'
            or os.environ.get('_NICKS_UPDATE_CHECKED') == '1'
            or os.environ.get('NICKS_DELIVERY_HOST') == '1'
            or (argv and argv[0] == 'update')):
        return
    os.environ['_NICKS_UPDATE_CHECKED'] = '1'
    try:
        from . import __version__
        visible = sys.stderr.isatty() or os.environ.get('NICKS_HOST') in ('claude', 'codex', 'antigravity')
        token, notice = None, None
        with _lock(cache_dir() / 'updates.lock') as acquired:
            value = _read()
            if acquired:
                now, latest = time.time(), value.get('latest')
                previous = value.get('notice')
                previous = previous if isinstance(previous, dict) else {}
                notified = previous.get('at', 0)
                if not isinstance(notified, (int, float)) or not math.isfinite(notified):
                    notified = 0
                changed = False
                if (latest and visible and '--json' not in argv
                        and version(latest['version']) > version(__version__)
                        and (previous.get('installed') != __version__ or previous.get('available') != latest['version']
                             or now - notified >= TTL)):
                    notice = f"[nicks] Update available: {__version__} → {latest['version']}. Run `nicks update`."
                    value['notice'] = dict(installed=__version__, available=latest['version'], at=now)
                    changed = True
                if now >= value.get('next_check', 0):
                    token = uuid.uuid4().hex
                    value.update(lease=token, lease_until=now + TIMEOUT + 5, next_check=now + BACKOFF)
                    changed = True
                if changed:
                    _write(value)
        if token:
            try:
                subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--refresh', token],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 close_fds=True, start_new_session=True)
            except OSError:
                with _lock(cache_dir() / 'updates.lock') as acquired:
                    failed = _read()
                    if acquired and failed.get('lease') == token:
                        failed.pop('lease'); failed.pop('lease_until', None)
                        failed['failures'] = max(1, int(failed.get('failures', 0)))
                        _write(failed)
        if notice:
            print(notice, file=sys.stderr)
    except (OSError, ValueError):
        pass


def check(installed, *, force=False):
    """Explicit checks may retry failures, but never duplicate a live checker."""
    with _lock(cache_dir() / 'updates.lock') as acquired:
        if not acquired:
            raise UpdateError('Release check already active; retry when it finishes.')
        value = _read()
        # A starting detached child has not acquired the lock yet. Old caches
        # recorded only next_check; infer the same short startup window for them.
        lease_until = value.get('lease_until', value.get('next_check', 0) - BACKOFF + TIMEOUT + 5)
        if value.get('lease') and time.time() < lease_until:
            raise UpdateError('Release check already pending; retry when it finishes.')
        if force or value.get('failures') or value.get('lease') or time.time() >= value.get('next_check', 0):
            value = _refresh(value)
    latest = value.get('latest')
    if not latest or value.get('failures') or value.get('lease'):
        raise UpdateError('Release check unavailable or already pending; retry later. ' + INSTRUCTIONS)
    return dict(installed=installed, available=latest['version'],
                update_available=version(latest['version']) > version(installed),
                checked_at=value['checked_at'], instructions=INSTRUCTIONS, release=latest)


def _git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null')
    try:
        result = subprocess.run(['git', '-C', str(root), '-c', 'core.hooksPath=/dev/null',
                                 '-c', 'submodule.recurse=false', *args], env=env,
                                capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError('Git update command failed or timed out; inspect the installation before retrying.') from exc
    if result.returncode:
        raise UpdateError('Git refused the update: ' + result.stderr.strip()[:1200])
    return result.stdout.strip()


def installation():
    """Resolve the imported package, never the caller's current working directory."""
    return Path(__file__).resolve().parent.parent


def _clean(root):
    if _git(root, 'status', '--porcelain', '--untracked-files=no', '--ignore-submodules=none'):
        raise UpdateError('The Nicks installation has local changes. Commit or save them yourself before updating.')


def install(latest, installed):
    latest = _release(latest)
    root = installation()
    unsupported = ('Automatic update is unsupported for this installation. Install a separate public clone: '
                   'git clone ' + REPOSITORY + ' ~/nicks && cd ~/nicks && ./install.sh. '
                   'For a package-manager installation, use that package manager.')
    if ((root / '.git').is_symlink() or not (root / '.git').is_dir()
            or not (root / '.nicks-release.json').is_file()):
        raise UpdateError(unsupported)
    if Path(_git(root, 'rev-parse', '--show-toplevel')).resolve() != root:
        raise UpdateError(unsupported)
    with _lock(root / '.git' / 'nicks-update.lock') as acquired:
        if not acquired:
            raise UpdateError('Another Nicks update is in progress.')
        origin = _git(root, 'remote', 'get-url', 'origin').removesuffix('.git').rstrip('/')
        if origin not in ('https://github.com/user987654-beep/nicks',
                          'git@github.com:user987654-beep/nicks',
                          'ssh://git@github.com/user987654-beep/nicks'):
            raise UpdateError(unsupported)
        try:
            manifest = json.loads((root / '.nicks-release.json').read_text())
        except (OSError, ValueError) as exc:
            raise UpdateError(unsupported) from exc
        if manifest.get('schema') != 1 or manifest.get('version') != 'v' + installed:
            raise UpdateError(unsupported)
        _clean(root)
        head = _git(root, 'rev-parse', 'HEAD')
        if head != _git(root, 'rev-parse', 'refs/tags/v' + installed + '^{commit}'):
            raise UpdateError('The Nicks installation contains unreleased commits. ' + unsupported)
        if version(latest['version']) <= version(installed):
            return root
        # Fetch the fixed public origin, not a local remote URL or caller's repo.
        _git(root, 'fetch', '--no-tags', '--no-recurse-submodules', REPOSITORY,
             'refs/tags/' + latest['tag'])
        if _git(root, 'rev-parse', 'FETCH_HEAD') != latest['sha']:
            raise UpdateError('Release identity changed during the check; refusing to install it.')
        target = _git(root, 'rev-parse', 'FETCH_HEAD^{commit}')
        try:
            new_manifest = json.loads(_git(root, 'show', target + ':.nicks-release.json'))
        except ValueError as exc:
            raise UpdateError('Release manifest is invalid.') from exc
        if new_manifest.get('schema') != 1 or new_manifest.get('version') != latest['tag']:
            raise UpdateError('Release manifest version does not match the stable tag.')
        _git(root, 'merge-base', '--is-ancestor', head, target)
        _clean(root)
        if _git(root, 'rev-parse', 'HEAD') != head:
            raise UpdateError('Installation HEAD changed during the update; retry after other Git operations finish.')
        existing_tag = _git(root, 'tag', '--list', latest['tag'], '--format=%(objectname)')
        if existing_tag and existing_tag != latest['sha']:
            raise UpdateError('A local release tag has a different identity; refusing to overwrite it.')
        if not existing_tag:
            _git(root, 'update-ref', 'refs/tags/' + latest['tag'], latest['sha'], '0' * len(latest['sha']))
        # Git protects both tracked edits and untracked/ignored path collisions.
        _git(root, 'merge', '--ff-only', '--no-edit', '--no-overwrite-ignore', target)
    return root


def command(args):
    from . import __version__
    try:
        result = check(__version__, force=getattr(args, 'force', False))
        if not args.check:
            result['installation'] = str(install(result['release'], __version__))
            result['updated'] = result['update_available']
            result['previous_version'] = __version__
            result['installed'] = result['available'] if result['updated'] else __version__
            result['update_available'] = version(result['available']) > version(result['installed'])
        result.pop('release')
    except (OSError, UpdateError) as exc:
        if args.json:
            print(json.dumps({'error': str(exc), 'installed': __version__}))
        else:
            print('nicks update: ' + str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result))
    elif result.get('updated'):
        print(f"Updated Nicks {__version__} → {result['available']} in {result['installation']}.")
    else:
        print(f"Nicks {__version__}; latest stable {result['available']}. "
              + (INSTRUCTIONS if result['update_available'] else 'Up to date.'))
    return 0


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--refresh':
    refresh_worker(sys.argv[2])
