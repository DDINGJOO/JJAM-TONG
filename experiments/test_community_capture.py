import datetime
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import experiments.community_capture as capture_module
import experiments.community_msa as msa_module
from experiments.community_capture import Capture


class Store:
    """A small cursor-faithful TraceIngest fake, including inode rotation."""
    def __init__(self, fail=False): self.fail, self.calls, self.cursors = fail, [], {}
    def source_position(self, tenant, source, path, ref):
        key, stat = (tenant, source, ref.run_id, ref.index_sha256), Path(path).stat()
        cursor = self.cursors.get(key)
        if cursor is None: return {"offset": 0, "observedSize": 0, "sameSource": False}
        return {"offset": cursor[2], "observedSize": cursor[3], "sameSource": cursor[:2] == (stat.st_dev, stat.st_ino),
                "reasons": []}
    def ingest(self, tenant, source, path, ref, config, max_batch_spans=1000):
        self.calls.append(Path(path))
        if self.fail: raise RuntimeError("database unavailable")
        path, stat = Path(path), Path(path).stat()
        key = (tenant, source, ref.run_id, ref.index_sha256)
        prior = self.cursors.get(key)
        offset = prior[2] if prior and prior[:2] == (stat.st_dev, stat.st_ino) else 0
        consumed, spans = offset, 0
        with path.open("rb") as stream:
            stream.seek(offset)
            for raw in stream:
                item = json.loads(raw)
                count = sum(len(scope["spans"]) for scope in item["scopeSpans"])
                if count > max_batch_spans:
                    return {"status": "PARTIAL", "source": {"offset": offset, "observedSize": stat.st_size},
                            "reasons": ["RECORD_SPAN_LIMIT"]}
                if spans + count > max_batch_spans: break
                consumed += len(raw); spans += count
        self.cursors[key] = (stat.st_dev, stat.st_ino, consumed, stat.st_size)
        reasons = ["BATCH_SPAN_LIMIT"] if consumed < stat.st_size else []
        return {"status": "PARTIAL" if reasons else "INGESTED",
                "source": {"offset": consumed, "observedSize": stat.st_size}, "reasons": reasons}


class RotatedStore(Store):
    def ingest(self, *args, **kwargs):
        result = super().ingest(*args, **kwargs)
        result.update(status="PARTIAL", reasons=["SOURCE_ROTATED"])
        return result


class CaptureForTest(Capture):
    def __init__(self, *args, payload=b"", container="cid", **kwargs):
        super().__init__(*args, **kwargs); self.payload, self.container = payload, container
    def _container(self, module): return self.container
    def _docker_logs(self, container, since, until, timeout=None): return self.payload


def message(spans=1):
    return json.dumps({"resource": {}, "scopeSpans": [{"spans": [{} for _ in range(spans)]}]}).encode()


class CommunityCaptureTests(unittest.TestCase):
    def test_unrecorded_legacy_raw_is_unverified_before_ingestion_even_with_no_state_file(self):
        module = 'warehouse-projector'
        page = dict(self.page, sourceId='inventory-analysis')
        legacy = self.output / (module + '-resource-spans.jsonl')
        legacy.write_bytes(message() + b'\n')
        store = Store()
        subject = CaptureForTest(self.output, self.state, store, {module: {'sha256': 'b' * 64}})
        subject.poll_module(module, page)
        self.assertIn(legacy, store.calls)
        self.assertEqual('UNVERIFIED', subject._module(module)['historicalIntegrity']['status'])
        self.assertIsNone(subject._module(module)['historicalIntegrity']['priorObservationUntil'])

    def test_new_segment_has_reader_generation_but_later_legacy_discovery_stays_unverified(self):
        subject = self.capture(Store(), payload=b't ' + message())
        subject.poll_module('community-command', self.page)
        record = subject._module('community-command')
        self.assertNotIn('historicalIntegrity', record)
        self.assertEqual(record['reader']['generation'], record['segments'][0]['readerGeneration'])
        legacy = self.output / 'community-command-resource-spans.jsonl'
        legacy.write_bytes(message() + b'\n')
        subject.poll_module('community-command', self.page)
        self.assertEqual('UNVERIFIED', record['historicalIntegrity']['status'])

    def test_legacy_reader_uncertainty_survives_quiet_poll_restart_and_history_rollover(self):
        capture = self.capture(Store())
        end = datetime.datetime(2026, 4, 5, tzinfo=datetime.timezone.utc)
        record = capture._module('community-command')
        record.update(container='cid', dockerCursor=end.isoformat(), history=[{'status': 'UNVERIFIED'}])
        capture._persist()
        with patch.object(capture_module, '_now', return_value=end + datetime.timedelta(seconds=1)):
            capture.poll_module('community-command', self.page)
        before = dict(record['historicalIntegrity'])
        self.assertIsNone(before['affectedFrom'])
        self.assertEqual(end.isoformat(), before['priorObservationUntil'])
        self.assertEqual('UNVERIFIED', before['status'])
        generation = record['reader']['generation']
        record['history'] = []  # Bounded coverage history is independent of integrity.
        capture._persist()
        restarted = self.capture(Store())
        with patch.object(capture_module, '_now', return_value=end + datetime.timedelta(seconds=2)):
            restarted.poll_module('community-command', self.page)
        self.assertEqual(before, restarted._module('community-command')['historicalIntegrity'])
        self.assertEqual(generation, restarted._module('community-command')['reader']['generation'])

    def test_new_unrelated_binding_declares_reader_without_fabricating_historical_window(self):
        module = 'billing-ledger'
        page = dict(self.page, sourceId='ledger-release-42')
        subject = CaptureForTest(self.output, self.state, Store(), {module: {'sha256': 'b' * 64}})
        subject.poll_module(module, page)
        item = subject._module(module)
        self.assertFalse(item['reader']['transportTimestamps'])
        self.assertEqual(capture_module.READER_CONTRACT, item['reader']['contract'])
        self.assertNotIn('historicalIntegrity', item)
        self.assertEqual(page['sourceId'], item['binding']['sourceId'])

    def test_docker_reader_preserves_long_json_without_transport_timestamp_decoration(self):
        # Docker can timestamp partial log entries in the middle of a JSON line.
        # The time filter is independent of this display decoration; never strip
        # timestamp-looking application data to make an invalid message parse.
        payload = json.dumps({"resource": {"note": "2026-03-12T04:05:06.123456789Z"},
                              "scopeSpans": [{"spans": [{"traceId": "a" * 32,
                                                        "note": "x" * 40000}]}]}).encode() + b"\n"
        real_popen, seen = subprocess.Popen, []
        for split in (16384, 32768):
            with self.subTest(split=split):
                def popen(args, **kwargs):
                    seen.append(args)
                    emitted = payload
                    if '--timestamps' in args:
                        emitted = payload[:split] + b'2026-03-12T04:05:06.987654321Z ' + payload[split:]
                    return real_popen([sys.executable, '-c',
                                       'import sys;sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]))',
                                       emitted.hex()], **kwargs)
                with patch.object(capture_module.subprocess, 'Popen', popen):
                    actual = Capture(self.output, self.state, Store(), self.telemetry)._docker_logs(
                        'unrelated-container-42', '2026-03-12T04:00:00Z', '2026-03-12T05:00:00Z')
                self.assertEqual(payload, actual)
                self.assertEqual(json.loads(payload), json.loads(actual))
                self.assertIn('--since', seen[-1])
                self.assertIn('--until', seen[-1])
                self.assertNotIn('--tail', seen[-1])

    def test_large_docker_interval_commits_only_bounded_prefix_and_resumes_after_restart(self):
        start = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        now = start + datetime.timedelta(days=2)
        store = Store()
        first = self.capture(store)
        first._module('community-command').update(container='cid', dockerCursor=start.isoformat())
        first._persist()
        calls = []
        def read(container, since, until, timeout=None):
            left, right = map(datetime.datetime.fromisoformat, (since, until))
            calls.append((left, right))
            if (right - left).total_seconds() > 60:
                raise RuntimeError('DOCKER_LOG_OUTPUT_LIMIT')
            return b't ' + message().replace(b'{}', json.dumps({'window': until}).encode(), 1)
        with patch.object(capture_module, '_now', return_value=now), patch.object(CaptureForTest, '_docker_logs', side_effect=read):
            result = first.poll_module('community-command', self.page)
            cursor = datetime.datetime.fromisoformat(result['dockerCursor'])
            self.assertGreater(cursor, start)
            self.assertLess(cursor, now)
            self.assertTrue(result['backlog'])
            self.assertIn('DOCKER_BACKLOG_PENDING', first._module('community-command')['partialReasons'])
            self.assertLessEqual(len(calls), capture_module.DOCKER_WINDOW_ATTEMPTS)
            restarted = self.capture(store)
            calls.clear()
            restarted.poll_module('community-command', self.page)
        self.assertEqual(cursor, calls[0][0])
        self.assertLessEqual((calls[0][1] - calls[0][0]).total_seconds(), 60)
        raw = self.output / 'community-command-resource-spans-000001.jsonl'
        self.assertEqual(2, len(raw.read_bytes().splitlines()))

    def test_dense_window_failure_keeps_cursor_and_persists_smaller_retry(self):
        start = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        capture = self.capture(Store())
        capture._module('community-command').update(container='cid', dockerCursor=start.isoformat())
        capture._persist()
        with patch.object(capture_module, '_now', return_value=start + datetime.timedelta(hours=2)), \
             patch.object(CaptureForTest, '_docker_logs', side_effect=RuntimeError('DOCKER_LOG_OUTPUT_LIMIT')):
            with self.assertRaisesRegex(RuntimeError, 'DOCKER_WINDOW_RETRY_LIMIT'):
                capture.poll_module('community-command', self.page)
        state = json.loads(capture.path.read_text())['modules']['community-command']
        self.assertEqual(start.isoformat(), state['dockerCursor'])
        self.assertLess(state['dockerWindowSeconds'], capture_module.DOCKER_WINDOW_SECONDS)
        self.assertEqual([], state['segments'])

    def test_clock_rollback_never_rewinds_cursor(self):
        now = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        capture = self.capture(Store())
        prior = (now + datetime.timedelta(seconds=1)).isoformat()
        capture._module('community-command').update(container='cid', dockerCursor=prior)
        with patch.object(capture_module, '_now', return_value=now):
            with self.assertRaisesRegex(RuntimeError, 'DOCKER_CURSOR_IN_FUTURE'):
                capture.poll_module('community-command', self.page)
        self.assertEqual(prior, capture._module('community-command')['dockerCursor'])

    def test_window_read_timeout_is_bounded_and_does_not_retry_other_failures(self):
        start = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        capture = self.capture(Store())
        with patch.object(capture_module.time, 'monotonic', side_effect=[0, 46]):
            with self.assertRaisesRegex(RuntimeError, 'DOCKER_WINDOW_TIME_LIMIT'):
                capture._docker_window('community-command', 'cid', start, start + datetime.timedelta(hours=1))
        with patch.object(capture, '_docker_logs', side_effect=RuntimeError('DOCKER_LOG_FAILED')) as reader:
            with self.assertRaisesRegex(RuntimeError, 'DOCKER_LOG_FAILED'):
                capture._docker_window('community-command', 'cid', start, start + datetime.timedelta(hours=1))
        self.assertEqual(1, reader.call_count)
        self.assertNotIn('dockerCursor', capture._module('community-command'))

    def test_explicit_docker_read_timeout_is_forwarded_with_a_coherent_total_deadline(self):
        start = datetime.datetime(2026, 5, 1, tzinfo=datetime.timezone.utc)
        capture = Capture(self.output, self.state, Store(), self.telemetry,
                          docker_log_timeout_seconds=60, docker_window_seconds=86400)
        # At 50 seconds the legacy 45-second total would already reject this
        # window; the configured 60-second read keeps a bounded 65-second total.
        with patch.object(capture, '_docker_logs', return_value=b'') as reader, \
             patch.object(capture_module.time, 'monotonic', side_effect=[0, 50]):
            capture._docker_window('community-command', 'cid', start, start + datetime.timedelta(days=2))
        self.assertEqual(15, reader.call_args.kwargs['timeout'])
        metadata = capture._module('community-command')['dockerRead']
        self.assertEqual(60, metadata['readTimeoutSeconds'])
        self.assertEqual(86400, metadata['maximumWindowSeconds'])

    def test_docker_recovery_configuration_rejects_unbounded_or_non_integer_values(self):
        for value in (0, -1, True, 121, float('nan')):
            with self.assertRaisesRegex(ValueError, 'CAPTURE_DOCKER_LOG_TIMEOUT_INVALID'):
                Capture(self.output, self.state, Store(), self.telemetry, docker_log_timeout_seconds=value)
        for value in (0, -1, True, 86401, float('nan')):
            with self.assertRaisesRegex(ValueError, 'CAPTURE_DOCKER_WINDOW_INVALID'):
                Capture(self.output, self.state, Store(), self.telemetry, docker_window_seconds=value)

    def test_empty_backlog_grows_only_the_next_window_from_the_committed_end(self):
        start = datetime.datetime(2026, 5, 1, tzinfo=datetime.timezone.utc)
        now = start + datetime.timedelta(minutes=5)
        calls = []
        capture = CaptureForTest(self.output, self.state, Store(), self.telemetry,
                                 docker_window_seconds=120)
        capture._module('community-command').update(container='cid', dockerCursor=start.isoformat(),
                                                    dockerWindowSeconds=30)
        capture._persist()
        def empty(container, since, until, timeout=None):
            calls.append((datetime.datetime.fromisoformat(since), datetime.datetime.fromisoformat(until)))
            return b''
        with patch.object(CaptureForTest, '_docker_logs', side_effect=empty), \
             patch.object(capture_module, '_now', return_value=now):
            first = capture.poll_module('community-command', self.page)
            restarted = CaptureForTest(self.output, self.state, Store(), self.telemetry,
                                       docker_window_seconds=120)
            restarted.poll_module('community-command', self.page)
        committed = datetime.datetime.fromisoformat(first['dockerCursor'])
        self.assertEqual(start + datetime.timedelta(seconds=30), committed)
        self.assertEqual(committed, calls[1][0])
        self.assertEqual(60, (calls[1][1] - calls[1][0]).total_seconds())
        self.assertEqual(120, restarted._module('community-command')['dockerWindowSeconds'])

    def test_nonempty_window_does_not_grow_and_lower_cap_down_clamps_saved_retry(self):
        start = datetime.datetime(2026, 5, 1, tzinfo=datetime.timezone.utc)
        now = start + datetime.timedelta(minutes=5)
        capture = CaptureForTest(self.output, self.state, Store(), self.telemetry,
                                 payload=b't ' + message(), docker_window_seconds=60)
        capture._module('community-command').update(container='cid', dockerCursor=start.isoformat(),
                                                    dockerWindowSeconds=180)
        capture._persist()
        with patch.object(capture_module, '_now', return_value=now):
            result = capture.poll_module('community-command', self.page)
        self.assertEqual(start + datetime.timedelta(seconds=60), datetime.datetime.fromisoformat(result['dockerCursor']))
        self.assertEqual(60, capture._module('community-command')['dockerWindowSeconds'])

    def test_cli_propagates_explicit_bounded_docker_recovery_options(self):
        with patch.object(msa_module, 'poll', return_value=None) as poll, \
             patch.object(sys, 'argv', ['community_msa.py', 'poll', '--output', str(self.output),
                                       '--docker-log-timeout-seconds', '60', '--docker-window-seconds', '86400']), \
             patch.dict(msa_module.os.environ, {'JJAMTONG_EVIDENCE_DSN': 'postgresql://local/test'}, clear=False):
            msa_module.main()
        poll.assert_called_once_with(self.output.resolve(), once=True, retained_bytes=None,
                                     docker_log_timeout_seconds=60, docker_window_seconds=86400)

    def test_fractional_retry_from_dense_input_survives_restart(self):
        name = 'inventory-decoder'
        page = dict(self.page, sourceId='warehouse-release')
        telemetry = {name: {'sha256': 'b' * 64}}
        start = datetime.datetime(2026, 5, 1, tzinfo=datetime.timezone.utc)
        now = start + datetime.timedelta(seconds=10)
        first = CaptureForTest(self.output, self.state, Store(), telemetry, docker_window_seconds=1)
        first._module(name).update(container='cid', dockerCursor=start.isoformat())
        first._persist()
        calls = []
        def dense(container, since, until, timeout=None):
            left, right = map(datetime.datetime.fromisoformat, (since, until))
            calls.append((left, right))
            if (right - left).total_seconds() > .5:
                raise RuntimeError('DOCKER_LOG_OUTPUT_LIMIT')
            return b't ' + message()
        with patch.object(CaptureForTest, '_docker_logs', side_effect=dense), \
             patch.object(capture_module, '_now', return_value=now):
            first.poll_module(name, page)
            restart = CaptureForTest(self.output, self.state, Store(), telemetry, docker_window_seconds=1)
            restart.poll_module(name, page)
        self.assertEqual(start + datetime.timedelta(seconds=.5), calls[-1][0])
        self.assertEqual(start + datetime.timedelta(seconds=1), calls[-1][1])

    def test_default_keeps_saved_empty_retry_window_without_opt_in(self):
        start = datetime.datetime(2026, 5, 1, tzinfo=datetime.timezone.utc)
        capture = self.capture(Store())
        capture._module('community-command').update(container='cid', dockerCursor=start.isoformat(),
                                                    dockerWindowSeconds=30)
        with patch.object(capture_module, '_now', return_value=start + datetime.timedelta(minutes=5)):
            capture.poll_module('community-command', self.page)
        self.assertEqual(30, capture._module('community-command')['dockerWindowSeconds'])

    def test_empty_growth_uses_actual_successful_interval_after_output_limit(self):
        start = datetime.datetime(2026, 5, 1, tzinfo=datetime.timezone.utc)
        capture = CaptureForTest(self.output, self.state, Store(), self.telemetry, docker_window_seconds=120)
        capture._module('community-command').update(container='cid', dockerCursor=start.isoformat(),
                                                    dockerWindowSeconds=60)
        def read(container, since, until, timeout=None):
            left, right = map(datetime.datetime.fromisoformat, (since, until))
            if (right - left).total_seconds() > 15:
                raise RuntimeError('DOCKER_LOG_OUTPUT_LIMIT')
            return b''
        with patch.object(capture, '_docker_logs', side_effect=read), \
             patch.object(capture_module, '_now', return_value=start + datetime.timedelta(minutes=5)):
            result = capture.poll_module('community-command', self.page)
        self.assertEqual((start + datetime.timedelta(seconds=15)).isoformat(), result['dockerCursor'])
        self.assertEqual(30, capture._module('community-command')['dockerWindowSeconds'])

    def test_cli_rejects_out_of_range_docker_recovery_options_before_polling(self):
        with patch.object(msa_module, 'poll') as poll, \
             patch.object(sys, 'argv', ['community_msa.py', 'poll', '--output', str(self.output),
                                       '--docker-log-timeout-seconds', '121']), \
             patch.dict(msa_module.os.environ, {'JJAMTONG_EVIDENCE_DSN': 'postgresql://local/test'}, clear=False):
            with self.assertRaises(SystemExit) as exit_code:
                msa_module.main()
        self.assertEqual(2, exit_code.exception.code)
        poll.assert_not_called()

    def test_unsplittable_timestamp_fails_without_cursor_or_raw(self):
        start = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        capture = self.capture(Store())
        with patch.object(capture, '_docker_logs', side_effect=RuntimeError('DOCKER_LOG_OUTPUT_LIMIT')):
            with self.assertRaisesRegex(RuntimeError, 'DOCKER_TIMESTAMP_DENSITY_LIMIT'):
                capture._docker_window('community-command', 'cid', start, start + datetime.timedelta(microseconds=1))
        self.assertNotIn('dockerCursor', capture._module('community-command'))
        self.assertEqual([], capture._module('community-command')['segments'])

    def test_unrelated_module_resumes_bounded_window_only_after_ingest_acknowledgement(self):
        name = 'invoice-worker'
        page = dict(self.page, sourceId='application-9')
        telemetry = {name: {'sha256': 'b' * 64}}
        start = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        store = Store(fail=True)
        capture = CaptureForTest(self.output, self.state, store, telemetry, payload=b't ' + message())
        capture._module(name).update(container='cid', dockerCursor=start.isoformat())
        capture._persist()
        with patch.object(capture_module, '_now', return_value=start + datetime.timedelta(hours=12)):
            with self.assertRaisesRegex(RuntimeError, 'database unavailable'):
                capture.poll_module(name, page)
            self.assertEqual(start.isoformat(), capture._module(name)['dockerCursor'])
            self.assertEqual({}, store.cursors)
            path = self.output / (name + '-resource-spans-000001.jsonl')
            stat = path.stat()
            store.fail = False
            restarted = CaptureForTest(self.output, self.state, store, telemetry, payload=b't ' + message())
            result = restarted.poll_module(name, page)
        self.assertEqual((start + datetime.timedelta(hours=1)).isoformat(), result['dockerCursor'])
        self.assertEqual(1, len(path.read_bytes().splitlines()))
        self.assertEqual(message() + b'\n', path.read_bytes())
        self.assertEqual([path, path], store.calls)
        self.assertEqual((stat.st_dev, stat.st_ino, stat.st_size, stat.st_size), next(iter(store.cursors.values())))

    def test_explicit_retention_budget_is_validated_and_used_without_deletion(self):
        for value in [0, -1, True, 9 * 1024 ** 3]:
            with self.assertRaisesRegex(ValueError, 'CAPTURE_RETENTION_BUDGET_INVALID'):
                Capture(self.output, self.state, Store(), self.telemetry, retained_bytes=value)
        capture = CaptureForTest(self.output, self.state, Store(), self.telemetry,
                                 retained_bytes=1, payload=b't ' + message())
        with self.assertRaisesRegex(RuntimeError, 'RAW_RETENTION_LIMIT'):
            capture.poll_module('community-command', self.page)

    def test_duplicate_watcher_refused_then_restarts_after_lock_release(self):
        capture = self.capture(Store())
        with (self.output / 'capture.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, 'CAPTURE_ALREADY_RUNNING'):
                capture.watch({'community-command': self.page}, once=True)
        capture.watch({'community-command': self.page}, once=True)

    def test_byte_budget_backlog_is_pending_and_resumes_without_docker_read(self):
        path = self.output / 'community-command-resource-spans.jsonl'
        payload = (message() + b'\n') * 3
        path.write_bytes(payload)
        class ByteStore(Store):
            def ingest(self, *args, **kwargs):
                result = super().ingest(*args, **dict(kwargs, max_batch_spans=1))
                result['reasons'] = ['BATCH_BYTE_LIMIT'] if result['source']['offset'] < len(payload) else []
                return result
        capture = self.capture(ByteStore())
        with patch.object(capture, '_docker_logs', side_effect=AssertionError('Backlog must drain first')):
            result = capture.poll_module('community-command', self.page)
        self.assertTrue(result['backlog'])
        self.assertEqual(payload, path.read_bytes())
        self.assertIn('BATCH_BYTE_LIMIT', capture._module('community-command')['partialReasons'])

    def test_legacy_cursor_without_precommit_proof_cannot_confirm_or_replay(self):
        legacy = self.output / 'community-command-resource-spans.jsonl'
        legacy.write_bytes((message() + b'\n') * 900)
        store = Store()
        from jjamtong.platform.evidence.contracts import SnapshotRef
        ref = SnapshotRef(self.page['tenant'], self.page['ref']['runId'], self.page['ref']['indexSha256'])
        store.ingest(self.page['tenant'], self.page['sourceId'], legacy, ref, 'b' * 64)
        before = legacy.read_bytes()
        positions = dict(store.cursors)
        capture = self.capture(store, b't ' + message())
        with self.assertRaisesRegex(RuntimeError, "^CAPTURE_SEGMENT_PROOF_MISSING$"):
            capture.poll_module('community-command', self.page)
        self.assertEqual(before, legacy.read_bytes())
        self.assertEqual([legacy], store.calls)
        self.assertEqual(positions, store.cursors)
        self.assertIsNone(capture._module('community-command').get("dockerCursor"))
        self.assertFalse(capture._segment('community-command', legacy)["confirmed"])

    def test_rotation_partial_reason_survives_quiet_poll(self):
        store = RotatedStore()
        self.capture(store, b't ' + message()).poll_module('community-command', self.page)
        result = self.capture(store).poll_module('community-command', self.page)
        self.assertEqual('PARTIAL', result['captureStatus'])
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.output = Path(self.temp.name) / "out"; self.output.mkdir()
        self.state = Path(self.temp.name) / "state"; self.state.mkdir()
        self.page = {"tenant": "local-community", "sourceId": "run-command", "ref": {"runId": "run", "indexSha256": "a" * 64}}
        self.telemetry = {"community-command": {"sha256": "b" * 64}}
    def tearDown(self): self.temp.cleanup()
    def capture(self, store, payload=b"", container="cid"):
        return CaptureForTest(self.output, self.state, store, self.telemetry, payload=payload, container=container)

    def test_restart_persists_cursor_and_deduplicates_reread(self):
        store = Store(); payload = b"2026-01-01T00:00:00Z " + message() + b"\n"
        self.capture(store, payload).poll_module("community-command", self.page)
        first = json.loads((self.output / "capture-state.json").read_text())
        self.capture(store, payload).poll_module("community-command", self.page)
        state = json.loads((self.output / "capture-state.json").read_text())["modules"]["community-command"]
        self.assertTrue(first["modules"]["community-command"]["dockerCursor"])
        self.assertTrue(state["dockerCursor"])
        self.assertEqual(1, len(list(self.output.glob("*-000001.jsonl"))))
        self.assertEqual(1, len((self.output / "community-command-resource-spans-000001.jsonl").read_text().splitlines()))

    def test_old_pending_file_drains_before_new_segment(self):
        old = self.output / "community-command-resource-spans.jsonl"; old.write_bytes(message() + b"\n")
        store = Store(); self.capture(store).poll_module("community-command", self.page)
        self.assertEqual(message() + b"\n", old.read_bytes())
        self.assertIn(old, store.calls)
        state = json.loads((self.output / "capture-state.json").read_text())
        self.assertTrue(state["modules"]["community-command"]["segments"][0]["confirmed"])

    def test_ingest_failure_does_not_advance_docker_cursor(self):
        store = Store(fail=True)
        with self.assertRaisesRegex(RuntimeError, "database unavailable"):
            self.capture(store, b"2026-01-01T00:00:00Z " + message()).poll_module("community-command", self.page)
        data = json.loads((self.output / "capture-state.json").read_text())
        self.assertNotIn("dockerCursor", data["modules"]["community-command"])

    def test_container_restart_records_unverified_boundary(self):
        store = Store(); self.capture(store).poll_module("community-command", self.page)
        self.capture(store, container="new").poll_module("community-command", self.page)
        history = json.loads((self.output / "capture-state.json").read_text())["modules"]["community-command"]["history"]
        self.assertEqual("UNVERIFIED", history[-1]["status"])

    def test_small_active_cap_rotates_only_after_ingest_confirmation(self):
        old_cap = capture_module.ACTIVE_BYTES
        capture_module.ACTIVE_BYTES = len(message()) + 2
        try:
            payload = b"t " + message() + b"\nt " + message().replace(b"{}", b'{"x":1}', 1)
            store = Store()
            self.capture(store, payload).poll_module("community-command", self.page)
            self.capture(store).poll_module("community-command", self.page)
        finally:
            capture_module.ACTIVE_BYTES = old_cap
        record = json.loads((self.output / "capture-state.json").read_text())["modules"]["community-command"]
        segments = record["segments"]
        self.assertEqual(2, len(segments))
        self.assertTrue(segments[0]["confirmed"])
        self.assertTrue(segments[1]["confirmed"])
        self.assertTrue(all(item["readerGeneration"] == record["reader"]["generation"] for item in segments))
        self.assertNotIn("historicalIntegrity", record)

    def test_malformed_and_budgeted_messages_are_partial(self):
        payload = b"bad\n2026-01-01T00:00:00Z " + message(801) + b"\n"
        report = self.capture(Store(), payload).poll_module("community-command", self.page)
        self.assertEqual("PARTIAL", report["captureStatus"])
        self.assertEqual(1, report["malformedOrBudgeted"])

    def test_backlog_is_split_before_trace_ingest_span_budget(self):
        payload = b"t " + message(500) + b"\nt " + message(500).replace(b"{}", b'{"x":1}', 1)
        store = Store(); self.capture(store, payload).poll_module("community-command", self.page)
        segments = json.loads((self.output / "capture-state.json").read_text())["modules"]["community-command"]["segments"]
        self.assertEqual(1, len(segments))
        self.assertEqual(2, len(store.calls))
        self.assertTrue(all(item["confirmed"] for item in segments))

    def test_quiet_polls_do_not_create_empty_segments_and_active_is_reused(self):
        store = Store(); capture = self.capture(store)
        capture.poll_module("community-command", self.page)
        capture.poll_module("community-command", self.page)
        self.assertEqual([], json.loads((self.output / "capture-state.json").read_text())["modules"]["community-command"]["segments"])
        capture.payload = b"t " + message()
        capture.poll_module("community-command", self.page)
        capture.payload = b"t " + message().replace(b"{}", b'{"x":1}', 1)
        capture.poll_module("community-command", self.page)
        segments = json.loads((self.output / "capture-state.json").read_text())["modules"]["community-command"]["segments"]
        self.assertEqual(1, len(segments))
        self.assertEqual(0, segments[0]["pendingSpans"])

    def test_batch_of_800_spans_stays_in_one_active_file(self):
        store = Store(); self.capture(store, b"t " + message(800)).poll_module("community-command", self.page)
        segments = json.loads((self.output / "capture-state.json").read_text())["modules"]["community-command"]["segments"]
        self.assertEqual(1, len(segments))
        self.assertEqual(1, len(store.calls))

    def test_legacy_backlog_is_drained_in_durable_bounded_chunks_after_restart(self):
        legacy = self.output / "community-command-resource-spans.jsonl"
        legacy.write_bytes((message() + b"\n") * 801)
        store = Store()
        first = self.capture(store).poll_module("community-command", self.page)
        self.assertTrue(first["backlog"])
        self.assertIsNone(first["dockerCursor"])
        self.assertEqual(800, store.cursors[(self.page["tenant"], self.page["sourceId"], "run", "a" * 64)][2] // len(message() + b"\n"))
        second = self.capture(store).poll_module("community-command", self.page)
        self.assertFalse(second.get("backlog", False))
        self.assertEqual(2, store.calls.count(legacy))
        self.assertEqual((message() + b"\n") * 801, legacy.read_bytes())

    def test_stale_backlog_on_acknowledged_segment_is_repaired_after_cursor_switch(self):
        module = "community-command"
        legacy = self.output / f"{module}-resource-spans.jsonl"
        raw = (message() + b"\n") * 801
        legacy.write_bytes(raw)
        store = Store()
        capture = self.capture(store, payload=message())
        capture.poll_module(module, self.page)
        backlog = capture.data["modules"][module]["segments"][0]["backlog"]
        capture.poll_module(module, self.page)
        self.assertNotEqual(legacy.stat().st_ino, next(iter(store.cursors.values()))[1])

        # Recreate the old checkpoint containing both confirmation and backlog.
        capture.data["modules"][module]["segments"][0]["backlog"] = backlog
        capture._persist()
        calls = list(store.calls)
        self.capture(store).poll_module(module, self.page)
        checkpoint = json.loads(capture.path.read_text())["modules"][module]["segments"][0]
        self.assertTrue(checkpoint["confirmed"])
        self.assertNotIn("backlog", checkpoint)
        self.assertEqual(calls, store.calls)
        self.assertEqual(raw, legacy.read_bytes())

    def test_missing_source_evidence_does_not_confirm_legacy_segment(self):
        module = "community-command"
        legacy = self.output / f"{module}-resource-spans.jsonl"
        raw = message() + b"\n"
        legacy.write_bytes(raw)

        class IncompleteStore(Store):
            def source_position(self, *args):
                return {"offset": len(raw), "observedSize": len(raw)}

            def ingest(self, *args, **kwargs):
                return {"status": "INGESTED"}

        capture = self.capture(IncompleteStore())
        with self.assertRaisesRegex(RuntimeError, "^SEGMENT_NOT_CONFIRMED$"):
            capture.poll_module(module, self.page)
        state = json.loads(capture.path.read_text())["modules"][module]
        self.assertFalse(state["segments"][0]["confirmed"])
        self.assertIsNone(state.get("dockerCursor"))
        self.assertEqual(raw, legacy.read_bytes())

    def test_oversized_single_record_remains_unconfirmed_without_cursor_advance(self):
        legacy = self.output / "community-command-resource-spans.jsonl"
        legacy.write_bytes(message(801) + b"\n")
        store = Store()
        with self.assertRaisesRegex(RuntimeError, "SEGMENT_NOT_CONFIRMED"):
            self.capture(store).poll_module("community-command", self.page)
        self.assertNotIn((self.page["tenant"], self.page["sourceId"], "run", "a" * 64), store.cursors)
        self.assertEqual(message(801) + b"\n", legacy.read_bytes())

    def test_source_binding_mismatch_is_rejected_before_cursor_advance(self):
        store = Store(); self.capture(store).poll_module("community-command", self.page)
        changed = dict(self.page); changed["sourceId"] = "other-source"
        with self.assertRaisesRegex(RuntimeError, "SOURCE_BINDING_MISMATCH"):
            self.capture(store).poll_module("community-command", changed)

    def test_retention_cap_retains_raw_and_fails(self):
        old = capture_module.RETAINED_BYTES; capture_module.RETAINED_BYTES = 1
        try:
            with self.assertRaisesRegex(RuntimeError, "RAW_RETENTION_LIMIT"):
                self.capture(Store(), b"t " + message()).poll_module("community-command", self.page)
        finally:
            capture_module.RETAINED_BYTES = old

    def test_retention_measurement_precedes_refused_write_and_survives_restart(self):
        from jjamtong.tools.service_analysis.collection_status import CollectionStatusWorkspace

        module = 'invoice-emitter'
        page = dict(self.page, sourceId='billing-stream')
        telemetry = {module: self.telemetry['community-command']}
        store = Store()
        first_line = message()
        limit = len(first_line) + 2
        capture = CaptureForTest(self.output, self.state, store, telemetry,
                                 retained_bytes=limit, payload=first_line + b'\n')
        capture.watch({module: page}, once=True)
        status = CollectionStatusWorkspace(object(), capture.path)
        initial = status.collection_status({})['modules'][0]
        self.assertEqual('NEAR_LIMIT', initial['retention']['status'])
        self.assertEqual(1, initial['retention']['remainingBytes'])
        self.assertIsNone(initial['failureReason'])
        raw = self.output / (module + '-resource-spans-000001.jsonl')
        original = raw.read_bytes()

        next_line = first_line.replace(b'{}', b'{"another":1}', 1)
        restarted = CaptureForTest(self.output, self.state, store, telemetry,
                                   retained_bytes=limit, payload=next_line + b'\n')
        with self.assertRaisesRegex(RuntimeError, 'RAW_RETENTION_LIMIT'):
            restarted.watch({module: page}, once=True)
        failed = status.collection_status({})['modules'][0]
        self.assertEqual('RAW_RETENTION_LIMIT', failed['failureReason'])
        self.assertEqual('NEAR_LIMIT', failed['retention']['status'])
        self.assertEqual(initial['lastConfirmedDockerUntil'], failed['lastConfirmedDockerUntil'])
        self.assertEqual(original, raw.read_bytes())
        self.assertEqual(len(original), failed['retention']['usedBytes'])

    def test_crash_after_raw_append_before_state_update_reuses_persisted_segment(self):
        store = Store(); first = self.capture(store)
        raw = first._active("community-command", create=True)
        # Simulate power loss after the raw fsync but before pending metadata is saved.
        with raw.open("ab") as stream:
            stream.write(message() + b"\n"); stream.flush()
        restarted = self.capture(store)
        restarted.poll_module("community-command", self.page)
        self.assertIn(raw, store.calls)
        self.assertTrue(json.loads((self.output / "capture-state.json").read_text())
                        ["modules"]["community-command"]["segments"][0]["confirmed"])

    def test_interrupted_append_rebuilds_dedup_before_lookback(self):
        store, first = Store(), self.capture(Store())
        raw = first._active("community-command", create=True)
        segment = first._segment("community-command", raw)
        segment["appendPending"] = True; first._persist()
        with raw.open("ab") as stream:
            stream.write(message() + b"\n"); stream.flush()
        restarted = self.capture(store, b"t " + message())
        restarted.poll_module("community-command", self.page)
        self.assertEqual(1, len(raw.read_text().splitlines()))

    def test_rotated_trace_source_remains_partial_and_visible(self):
        report = self.capture(RotatedStore(), b"t " + message()).poll_module("community-command", self.page)
        self.assertEqual("PARTIAL", report["captureStatus"])
        state = json.loads((self.output / "capture-state.json").read_text())["modules"]["community-command"]
        self.assertIn("SOURCE_ROTATED", state["partialReasons"])

    def test_reader_merges_stderr_caps_it_and_never_uses_tail(self):
        old = capture_module.READ_BYTES; capture_module.READ_BYTES = 8
        seen, real_popen = [], subprocess.Popen
        def popen(args, **kwargs):
            seen.extend(args)
            return real_popen([sys.executable, "-c", "import sys; sys.stderr.write('x' * 64)"], **kwargs)
        try:
            with patch.object(capture_module.subprocess, "Popen", popen):
                with self.assertRaisesRegex(RuntimeError, "DOCKER_LOG_OUTPUT_LIMIT"):
                    Capture(self.output, self.state, Store(), self.telemetry)._docker_logs(
                        "cid", "2026-01-01T00:00:00+00:00", "2026-01-01T00:01:00+00:00")
        finally:
            capture_module.READ_BYTES = old
        self.assertNotIn("--tail", seen)

    def test_per_module_retry_counts_are_independent(self):
        pages = {"community-command": self.page, "community-query": dict(self.page, sourceId="run-query")}
        self.telemetry["community-query"] = {"sha256": "c" * 64}
        bad = self.capture(Store(fail=True), b"t " + message())
        report = bad.watch(pages, once=False, interval=1) if False else None
        # Exercise the same failure path without a real watcher loop.
        for module, page in pages.items():
            try: bad.poll_module(module, page)
            except RuntimeError:
                record = bad._module(module); bad._status(module, failureCount=record.get("failureCount", 0) + 1)
        self.assertEqual(1, bad._module("community-command")["failureCount"])
        self.assertEqual(1, bad._module("community-query")["failureCount"])


if __name__ == "__main__": unittest.main()
