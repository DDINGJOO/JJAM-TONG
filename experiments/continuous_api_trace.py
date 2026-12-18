"""Bounded local Git/Boot/OTel demonstration for the trusted public Playground only.

This executes the fixture's build script, never arbitrary connected repositories.
It retains immutable checkouts and publishes a new workspace only after validation.
The process is local and stops at its time budget; it is not a production service.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time

from experiments.execution_agent_smoke import AGENT_SHA, BUILD_KEYS, command, digest, file_digest, request, wait_for
from jjamtong.tools.boot_evidence import publish
from jjamtong.platform.evidence.contracts import SnapshotRef
from jjamtong.tools.service_analysis.live import publish_workspace

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/DDINGJOO/JJAM-TONG-playground"
PROJECT = "jjamtong-continuous"
PORT = 28480
MAX_GENERATIONS = 5
MAX_OUTPUT_BYTES = 2 * 1024 * 1024 * 1024
MAX_JSON_BYTES = 64 * 1024


def _inside(path, root):
    """Return *path* only when it is contained in root without symlinks."""
    root = Path(root)
    lexical_root = root.absolute()
    path = Path(path).absolute()
    root = root.resolve()
    try:
        resolved = path.resolve(strict=False)
        resolved.relative_to(root)
    except ValueError as error:
        raise ValueError('Path escapes owned continuous-trace output') from error
    cursor = path
    while cursor != lexical_root and cursor != cursor.parent:
        if cursor.exists() and cursor.is_symlink():
            raise ValueError('Symlink is not allowed in continuous-trace output')
        cursor = cursor.parent
    return resolved


def _regular(path, root):
    path = _inside(path, root)
    if not path.is_file() or path.is_symlink():
        raise ValueError('Expected a regular owned file')
    return path


def _read_json(path, root):
    path = _regular(path, root)
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError('Owned JSON exceeds byte budget')
    try:
        value = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError('Invalid owned JSON') from error
    if not isinstance(value, dict):
        raise ValueError('Owned JSON must be an object')
    return value


def _generation_name(revision):
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Revision must be a full lowercase Git SHA')
    # A failed immutable generation remains evidence; a new suffix makes restart safe.
    return 'git-' + revision[:16] + '-' + str(time.time_ns())


def _owned_generations(output):
    return sorted((path for path in output.glob('git-*') if path.is_dir() and not path.is_symlink()),
                  key=lambda path: path.stat().st_mtime)


def _output_size(output):
    total = 0
    for path in output.rglob('*'):
        _inside(path, output)
        if path.is_symlink():
            raise ValueError('Symlink is not allowed in continuous-trace output')
        if path.is_file():
            total += path.stat().st_size
            if total > MAX_OUTPUT_BYTES:
                return total
    return total


def _check_capacity(output):
    if len(_owned_generations(output)) >= MAX_GENERATIONS:
        raise ValueError('Continuous trace generation budget exhausted')
    _check_output_bytes(output)


def _check_output_bytes(output):
    if _output_size(output) >= MAX_OUTPUT_BYTES:
        raise ValueError('Continuous trace aggregate byte budget exhausted')


def _compose(directory):
    """Reconstruct the only Compose argv this controller is permitted to run."""
    compose_file = _regular(directory / 'compose.json', directory)
    model = _read_json(compose_file, directory)
    services = model.get('services')
    if model.get('name') != PROJECT or not isinstance(services, dict) or not {'board-api', 'activity-worker'} <= set(services):
        raise ValueError('Owned Compose configuration identity differs')
    return ['docker', 'compose', '-p', PROJECT, '-f', str(compose_file)]


def _claim(directory, output, revision):
    claim = {'schema': 'jjamtong.continuous-owner.v1', 'project': PROJECT,
             'generation': directory.name, 'revision': revision, 'output': str(output.resolve()),
             'state': 'PREPARING', 'claimedAt': time.time()}
    write_json(directory / 'owner-claim.json', claim)


def _validate_receipt(receipt, directory, output):
    """Validate all persisted identities; never return persisted command arguments."""
    generation = directory.name
    revision = receipt.get('revision')
    claim_file = directory / 'owner-claim.json'
    if claim_file.exists():
        claim = _read_json(claim_file, directory)
        if (claim.get('schema') != 'jjamtong.continuous-owner.v1' or claim.get('project') != PROJECT
                or claim.get('generation') != generation or claim.get('revision') != revision
                or claim.get('output') != str(output.resolve())):
            raise ValueError('Owner claim identity differs')
    if (not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}', revision)
            or receipt.get('generation') != generation
            # Pre-claim receipts used the deterministic name; retain them only after
            # the same strict path/config validation as new claimed generations.
            or not re.fullmatch(r'git-' + re.escape(revision[:16]) + r'(?:-[0-9]+)?', generation)
            or receipt.get('httpPort') != PORT
            or not isinstance(receipt.get('publishedAt'), (int, float))
            or not isinstance(receipt.get('configSha256'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', receipt['configSha256'])):
        raise ValueError('Receipt identity is malformed')
    binding = receipt.get('binding')
    if not isinstance(binding, dict) or binding.get('version') != 'current' or binding.get('repository') != REPOSITORY:
        raise ValueError('Receipt binding identity differs')
    expected = {'revision': revision, 'module': 'board-api', 'tenant': binding.get('tenant'), 'sourceId': generation}
    if any(binding.get(key) != value for key, value in expected.items()):
        raise ValueError('Receipt binding identity differs')
    paths = {'sourceRoot': directory / 'target', 'index': directory / 'index' / (generation + '.json'),
             'manifest': directory / 'index' / 'build-manifest.json',
             'artifact': directory / 'target' / '.local' / 'artifacts' / generation / 'board-api.jar'}
    for key, expected_path in paths.items():
        stored = binding.get(key)
        if not isinstance(stored, str) or Path(stored).resolve(strict=False) != expected_path.resolve(strict=False):
            raise ValueError('Receipt path identity differs')
    _inside(paths['sourceRoot'], directory)
    if not paths['sourceRoot'].is_dir() or paths['sourceRoot'].is_symlink():
        raise ValueError('Receipt source workspace identity differs')
    for path in paths.values():
        if path != paths['sourceRoot']:
            _regular(path, directory)
    ref = binding.get('ref')
    if not isinstance(ref, dict) or not isinstance(ref.get('runId'), str) or not re.fullmatch(r'[0-9a-f]{64}', ref.get('indexSha256', '')):
        raise ValueError('Receipt index reference is malformed')
    raw = receipt.get('rawLog')
    if not isinstance(raw, str) or Path(raw).resolve(strict=False) != (directory / 'board-private.log').resolve(strict=False):
        raise ValueError('Receipt log path identity differs')
    _regular(raw, directory)
    _compose(directory)
    return receipt


def _validate_generation(receipt, directory, tenant):
    """Check the actual source, artifact and index before resuming this receipt."""
    from jjamtong.tools.service_analysis.runtime import SourceRuntimeWorkspace
    from jjamtong.tools.service_analysis.workspace import SourceWorkspace
    source = _regular(directory / 'source.json', directory)
    runtime = _regular(directory / 'runtime.json', directory)
    workspace = SourceRuntimeWorkspace(SourceWorkspace(source), runtime)
    binding = receipt['binding']
    if binding.get('tenant') != tenant or workspace.bindings.get('current') != binding:
        raise ValueError('Receipt differs from immutable runtime binding')
    verified, _reasons = workspace._verify('current')
    if (verified is None or verified['ref'].run_id != receipt['generation']
            or verified['identity']['build'] != receipt['generation']):
        raise ValueError('Receipt source, artifact or index identity differs')


def _down_owned(directory):
    """Remove only the named project after its local owner configuration is verified."""
    command(_compose(directory) + ['down'], timeout=180)


def _running_project_is_owned(directory):
    """Docker's config-files label binds a live project to our canonical file."""
    expected = str(_regular(directory / 'compose.json', directory))
    result = command(['docker', 'ps', '-aq', '--filter', 'label=com.docker.compose.project=' + PROJECT]).stdout.split()
    if not result:
        return False
    for container in result:
        label = command(['docker', 'inspect', '--format', '{{ index .Config.Labels "com.docker.compose.project.config_files" }}', container]).stdout.strip()
        if label != expected:
            raise ValueError('Existing Compose project is not owned by this generation')
    return True


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    os.replace(temporary, path)


def deploy(target, identity, agent, directory):
    artifact = target / '.local/artifacts' / identity['build'] / 'board-api.jar'
    if file_digest(agent) != AGENT_SHA or file_digest(artifact) != identity['artifactSha256']:
        raise ValueError('Pinned agent or deployment artifact differs')
    settings = {'otel.traces.sampler': 'always_on', 'otel.traces.exporter': 'logging-otlp',
                'otel.metrics.exporter': 'none', 'otel.logs.exporter': 'none',
                'otel.bsp.schedule.delay': '100', 'otel.bsp.max.queue.size': '2048',
                'otel.bsp.max.export.batch.size': '512', 'otel.service.name': 'continuous-board-api',
                'otel.instrumentation.methods.include': 'io.jjamtong.sandbox.board.BoardController[create,summary];io.jjamtong.sandbox.board.PostWriteService[create,normalizeTitle,validate,appendEvent]',
                'otel.instrumentation.jdbc.query-sanitization.enabled': 'true',
                'otel.instrumentation.jdbc.experimental.capture-query-parameters': 'false'}
    config = digest({'agentSha256': AGENT_SHA, 'settings': settings})
    resource = {BUILD_KEYS[k]: v for k, v in identity.items()}
    resource['jjamtong.config.sha256'] = config
    options = '-javaagent:/otel/agent.jar ' + ' '.join('-D' + k + '=' + v for k, v in sorted(settings.items()))
    options += ' -Dotel.resource.attributes=' + ','.join(k + '=' + v for k, v in resource.items())
    model = json.loads(command(['docker', 'compose', '-f', target / 'compose.yaml', 'config', '--format', 'json']).stdout)
    model['name'] = PROJECT
    for module, port in (('board-api', PORT), ('activity-worker', PORT + 1)):
        service = model['services'][module]
        service['image'] = PROJECT + '/' + module + ':' + identity['build']
        service['build']['args']['BUILD_ID'] = identity['build']
        service['ports'] = [{'target': 8080, 'published': str(port), 'host_ip': '127.0.0.1', 'protocol': 'tcp'}]
        if module == 'board-api':
            service['environment']['JAVA_TOOL_OPTIONS'] = options
            service['volumes'] = [{'type': 'bind', 'source': str(agent), 'target': '/otel/agent.jar', 'read_only': True}]
            service['mem_limit'] = '768m'
    for key, volume in model['volumes'].items():
        volume['name'] = PROJECT + '_' + key
    for key, network in model.get('networks', {}).items():
        network['name'] = PROJECT + '_' + key
    compose_file = directory / 'compose.json'
    write_json(compose_file, model)
    compose = _compose(directory)
    up_attempted = False
    try:
        command(compose + ['config', '--quiet'])
        command(compose + ['build', 'board-api', 'activity-worker'])
        up_attempted = True
        command(compose + ['up', '-d'], timeout=180)
        runtime = wait_for(lambda: request(PORT, '/evidence/build')[1], seconds=120)
        if runtime.get('build') != identity or runtime.get('artifactDigestVerified') is not True:
            raise ValueError('Runtime deployment identity did not match')
    except BaseException:
        if up_attempted:
            _down_owned(directory)
        raise
    return config, compose


def prepare(manifest, output, revision):
    _check_capacity(output)
    generation = _generation_name(revision)
    directory = output / generation
    directory.mkdir(mode=0o700)
    _claim(directory, output, revision)
    target = directory / 'target'
    command(['git', 'clone', '--no-hardlinks', '--quiet', manifest['localSeed'], target])
    command(['git', '-C', target, 'remote', 'set-url', 'origin', REPOSITORY + '.git'])
    command(['git', '-C', target, 'fetch', '--quiet', 'origin', manifest['branch']])
    command(['git', '-C', target, 'checkout', '--quiet', '--detach', revision])
    if command(['git', '-C', target, 'rev-parse', 'HEAD']).stdout.strip() != revision:
        raise ValueError('Checkout identity differs')
    _check_output_bytes(output)
    cache = target / '.local/m2'
    cache.parent.mkdir()
    shutil.copytree(manifest['mavenCache'], cache)
    _check_output_bytes(output)
    with (directory / 'build.log').open('w') as log:
        subprocess.run(['python3', str(target / 'scripts/build.py'), '--library', manifest['library'], '--build-id', generation],
                       check=True, stdout=log, stderr=subprocess.STDOUT, timeout=180)
    _check_output_bytes(output)
    source = directory / 'source.json'
    command(['python3', '-m', 'jjamtong.tools.service_analysis.collect', '--source', target, '--output', source,
             '--label', 'public-continuous-playground', '--java-home', manifest['javaHome']])
    index_dir = directory / 'index'
    publish(target, 'board-api', generation, 'io.jjamtong.sandbox.board', Path(manifest['javaHome']), generation, index_dir)
    index_file = index_dir / (generation + '.json')
    index = json.loads(index_file.read_text())
    identity = index['buildIdentity']
    from jjamtong.platform.evidence.postgres import PostgresEvidenceStore
    store = PostgresEvidenceStore(os.environ['JJAMTONG_EVIDENCE_DSN'])
    store.initialize(); store.publish(manifest['tenant'], index)
    config, compose = deploy(target, identity, Path(manifest['agent']).resolve(), directory)
    logger = logger_output = None
    try:
        binding = {'version': 'current', 'sourceRoot': str(target), 'repository': REPOSITORY,
                   'revision': revision, 'module': 'board-api', 'index': str(index_file),
                   'manifest': str(index_dir / 'build-manifest.json'),
                   'artifact': str(target / '.local/artifacts' / generation / 'board-api.jar'),
                   'tenant': manifest['tenant'], 'sourceId': generation,
                   'ref': {'runId': index['analysisRunId'], 'indexSha256': index['indexSha256']}}
        bindings = [binding, {**manifest['baselineBinding'], 'version': 'baseline'}]
        runtime = directory / 'runtime.json'
        write_json(runtime, {'schema': 'jjamtong.service-runtime-binding.v1', 'bindings': bindings})
        raw = directory / 'board-private.log'
        raw.touch(mode=0o600)
        logger_output = raw.open('ab', buffering=0)
        logger = subprocess.Popen([str(p) for p in compose + ['logs', '--follow', '--no-color', '--no-log-prefix', 'board-api']],
                                  stdout=logger_output, stderr=subprocess.STDOUT, start_new_session=True)
        publish_workspace(output / 'workspace.json', generation=generation, current=source,
                          baseline=Path(manifest['baselineSource']), runtime=runtime)
        receipt = {'revision': revision, 'generation': generation, 'binding': binding,
                   'configSha256': config, 'rawLog': str(raw), 'httpPort': PORT,
                   'publishedAt': time.time()}
        write_json(directory / 'receipt.json', receipt)
    except BaseException:
        if logger:
            logger.terminate(); logger.wait(timeout=5)
        if logger_output:
            logger_output.close()
        _down_owned(directory)
        raise
    return receipt, logger, logger_output


def run(manifest_file, duration, interval):
    if manifest_file.is_symlink() or not manifest_file.is_file() or manifest_file.stat().st_size > MAX_JSON_BYTES:
        raise ValueError('Fixture manifest exceeds byte budget')
    try:
        manifest = json.loads(manifest_file.read_text())
    except json.JSONDecodeError as error:
        raise ValueError('Fixture manifest is not JSON') from error
    if not isinstance(manifest, dict):
        raise ValueError('Fixture manifest must be an object')
    if manifest['repository'] != REPOSITORY or not re.fullmatch(r'validation/[A-Za-z0-9_.-]+', manifest['branch']):
        raise ValueError('Only the named synthetic validation branch is supported')
    output = Path(manifest['output']).resolve()
    if not output.is_relative_to((ROOT / '.local').resolve()):
        raise ValueError('Raw demo evidence must stay under ignored .local')
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (output / 'watch.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Reusing a project needs a validated receipt and the matching canonical file label.
        receipts = [directory / 'receipt.json' for directory in _owned_generations(output)
                    if (directory / 'receipt.json').exists()]
        receipts.sort(key=lambda path: path.stat().st_mtime)
        receipt = _validate_receipt(_read_json(receipts[-1], output), receipts[-1].parent, output) if receipts else None
        existing = command(['docker', 'ps', '-aq', '--filter', 'label=com.docker.compose.project=' + PROJECT]).stdout.strip()
        if existing and not receipts:
            raise ValueError('A fixture project exists without this run owner receipt')
        if existing:
            _running_project_is_owned(receipts[-1].parent)
        selected = receipt['revision'] if receipt else manifest['baselineBinding']['revision']
        if receipt:
            _validate_generation(receipt, receipts[-1].parent, manifest['tenant'])
        from jjamtong.collectors.trace_ingest.ingest import TraceIngest
        ingest = TraceIngest(os.environ['JJAMTONG_EVIDENCE_DSN']); ingest.initialize()
        logger = logger_output = None
        prior_status = json.loads((output / 'watch-status.json').read_text()) if (output / 'watch-status.json').exists() else {}
        last_checked = prior_status.get('observedAt') or (receipt['publishedAt'] if receipt else time.time())
        if not isinstance(last_checked, (int, float)) or not 0 < last_checked <= time.time() + 60:
            raise ValueError('Invalid collector resume timestamp')
        deadline = time.monotonic() + duration
        try:
            if receipt:
                raw_log = _regular(receipt['rawLog'], receipts[-1].parent)
                logger_output = raw_log.open('ab', buffering=0)
                logger = subprocess.Popen(_compose(receipts[-1].parent) + ['logs', '--follow', '--since', str(max(0, int(last_checked) - interval - 2)), '--no-color', '--no-log-prefix', 'board-api'],
                                          stdout=logger_output, stderr=subprocess.STDOUT, start_new_session=True)
            while time.monotonic() < deadline:
                remote = command(['git', 'ls-remote', '--exit-code', REPOSITORY + '.git', 'refs/heads/' + manifest['branch']], timeout=30).stdout.split()
                if not remote or not re.fullmatch(r'[0-9a-f]{40}', remote[0]):
                    raise ValueError('Remote revision unavailable')
                revision = remote[0]
                if revision != selected:
                    if logger:
                        logger.terminate(); logger.wait(timeout=5); logger_output.close()
                    receipt, logger, logger_output = prepare(manifest, output, revision)
                    selected = revision
                result = None
                if receipt:
                    directory = output / receipt['generation']
                    _validate_receipt(receipt, directory, output)
                    _check_output_bytes(output)
                    path = _regular(receipt['rawLog'], directory)
                    if path.stat().st_size > 64 * 1024 * 1024:
                        raise ValueError('Raw log byte budget exhausted')
                    ref = receipt['binding']['ref']
                    result = ingest.ingest(manifest['tenant'], receipt['generation'], path,
                                           SnapshotRef(manifest['tenant'], ref['runId'], ref['indexSha256']), receipt['configSha256'])
                last_checked = time.time()
                write_json(output / 'watch-status.json', {'state': 'WATCHING', 'revision': selected,
                           'observedAt': last_checked, 'ingest': result, 'remainingSeconds': round(deadline-time.monotonic())})
                time.sleep(interval)
        except BaseException as error:
            write_json(output / 'watch-status.json', {'state': 'STOPPED_ERROR', 'errorType': type(error).__name__, 'revision': selected, 'observedAt': last_checked})
            raise
        finally:
            if logger:
                logger.terminate(); logger.wait(timeout=5); logger_output.close()
        write_json(output / 'watch-status.json', {'state': 'BUDGET_EXHAUSTED', 'revision': selected, 'observedAt': time.time()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--duration', type=int, default=1800)
    parser.add_argument('--interval', type=int, default=5)
    args = parser.parse_args()
    if not 10 <= args.duration <= 3600 or not 2 <= args.interval <= 60:
        parser.error('Duration must be 10..3600 seconds; interval 2..60')
    def stop(_signum, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    run(args.manifest, args.duration, args.interval)


if __name__ == '__main__':
    main()
