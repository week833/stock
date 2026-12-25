"""Pinned descriptors without read caps or duplicate copies, with a stronger pin binding (2026-10-05).

C1: a pin file is verified whatever its size (one streamed pass: SHA-256, size, file identity, strict JSON) and a
manifest's datasets must equal the restored catalog entry by entry (binding check).  D2: the v2 storage form keeps a
manifest entry once instead of twice, with descriptor_sha256 and the session digest unchanged.  D4: session and
calibration descriptor files are compact JSON.  D5: from_descriptor keeps one private copy and never mutates its
input.  Old (v1, indented) session files stay readable.
"""
import contextlib
import copy
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import stock_data_sources as sources
import published_single_stock_projection as projection


def reseal(descriptor):
    descriptor.pop('descriptor_sha256', None)
    descriptor['descriptor_sha256'] = sources._sha(sources._canonical(descriptor))
    return descriptor


class PinFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = (Path(temp.name) / 'shared_market_data').resolve()
        self.current = self.root / '_metadata' / 'stock_data_current.json'
        self.current.parent.mkdir(parents=True)
        (self.root / '_manifests').mkdir()
        canonical_root = patch.object(sources, '_CANONICAL_SHARED_MARKET_DATA_ROOT', self.root)
        canonical_root.start()
        self.addCleanup(canonical_root.stop)
        datasets = []
        for route, day in (('finmind_price_adj', '2026-09-29'), ('finmind_government_bank', '2026-09-29')):
            payload = json.dumps({'data': [{'stock_id': '2330', 'date': day, 'close': 100}]}).encode()
            (self.root / f'{route}.json').write_bytes(payload)
            receipts = [{'date': f'2026-09-{index % 28 + 1:02d}', 'row_count': index} for index in range(200)]
            datasets.append({'route_id': route, 'path': f'{route}.json', 'sha256': sources._sha(payload),
                             'size': len(payload), 'status': 'SUCCESS', 'record_count': 1,
                             'metadata': {'source_receipts': receipts,
                                          'last_attempt': {'status': 'SUCCESS', 'source_receipts': receipts}}})
        self.manifest = {'schema': 'stock-data-publication-v1', 'producer_id': 'fixture-producer',
                         'run_id': 'run-1', 'published_at': '2026-09-29T20:00:00+08:00', 'datasets': datasets}
        self.manifest_bytes = sources._canonical(self.manifest)
        self.current.write_bytes(self.manifest_bytes)
        self.archive = self.root / '_manifests' / (sources._sha(self.manifest_bytes) + '.json')
        self.archive.write_bytes(self.manifest_bytes)
        self.reader = sources.PublishedSources([
            sources.SourceSpec('manifest_json', self.root, self.current, 'shared_market_data')])
        self.snapshot = self.reader.snapshot_descriptor()


class DescriptorStorageTests(PinFixture):
    def test_storage_form_keeps_each_entry_once_and_the_same_hash(self):
        stored = sources.descriptor_storage(self.snapshot)
        self.assertEqual(stored['descriptor_storage'], sources.DESCRIPTOR_STORAGE_V2)
        self.assertEqual(stored['descriptor_sha256'], self.snapshot['descriptor_sha256'])
        pairs = stored['pinned_sources'][0]['entries']['finmind_price_adj']
        self.assertEqual([len(pair) for pair in pairs], [1])
        v1, v2 = sources._canonical(self.snapshot), sources._canonical(stored)
        self.assertLess(len(v2), 0.6 * len(v1))
        loaded = json.loads(v2)
        expanded = sources.descriptor_from_storage(loaded)
        self.assertEqual(sources._canonical(expanded), v1)
        pair = expanded['pinned_sources'][0]['entries']['finmind_price_adj'][0]
        self.assertIs(pair[0], pair[1])                                  # one object, not a copy
        self.assertIs(sources.descriptor_storage(stored), stored)
        self.assertIs(sources.descriptor_from_storage(self.snapshot), self.snapshot)
        for value in (loaded, expanded, self.snapshot):
            restored = sources.PublishedSources.from_descriptor(value)
            self.assertEqual(restored.fingerprint, self.reader.fingerprint)
            self.assertEqual(sources.verify_descriptor(value)['status'], 'verified')
            self.assertEqual(sources.snapshot_descriptor_reference(value),
                             sources.snapshot_descriptor_reference(self.snapshot))
        self.assertEqual(restored.validate_pinned_context(loaded)['status'], 'verified')

    def test_storage_form_is_integrity_checked_on_the_expanded_form(self):
        stored = json.loads(sources._canonical(sources.descriptor_storage(self.snapshot)))
        changed = copy.deepcopy(stored)
        changed['pinned_sources'][0]['entries']['finmind_price_adj'][0][0]['status'] = 'PARTIAL'
        with self.assertRaisesRegex(ValueError, 'descriptor hash/schema mismatch'):
            sources.PublishedSources.from_descriptor(changed)
        for damage, message in ((dict(stored, descriptor_storage='storage-v3'), 'unknown descriptor storage'),):
            with self.assertRaisesRegex(ValueError, message):
                sources.PublishedSources.from_descriptor(damage)
        broken = copy.deepcopy(stored)
        broken['pinned_sources'][0]['entries']['finmind_price_adj'] = [[]]
        with self.assertRaisesRegex(ValueError, 'invalid stored pinned catalog pair'):
            sources.PublishedSources.from_descriptor(broken)
        # a pair whose ref is not its metadata (generation sources) is stored as a pair
        distinct = copy.deepcopy(self.snapshot)
        pair = distinct['pinned_sources'][0]['entries']['finmind_price_adj'][0]
        distinct['pinned_sources'][0]['entries']['finmind_price_adj'][0] = (dict(pair[0], extra=1), pair[1])
        folded = sources.descriptor_storage(reseal(distinct))
        self.assertEqual(len(folded['pinned_sources'][0]['entries']['finmind_price_adj'][0]), 2)
        self.assertEqual(sources._canonical(sources.descriptor_from_storage(folded)), sources._canonical(distinct))

    def test_from_descriptor_keeps_one_private_copy_and_never_mutates_its_input(self):
        before = copy.deepcopy(self.snapshot)
        restored = sources.PublishedSources.from_descriptor(self.snapshot)
        self.assertEqual(self.snapshot, before)
        state = restored._sources[0]
        supplied = self.snapshot['pinned_sources'][0]
        self.assertEqual(state['entries'], supplied['entries'])
        self.assertIsNot(state['entries'], supplied['entries'])
        state['entries']['finmind_price_adj'][0][1]['metadata']['source_receipts'].append({'id': 2})
        restored._record_route_runtime_error(state, 'finmind_price_adj', 'boom')
        self.assertEqual(self.snapshot, before)
        with self.assertRaisesRegex(ValueError, 'hash/schema mismatch'):
            sources.PublishedSources.from_descriptor(dict(before, diagnostics=['x']))


class SelectedCatalogCloneTests(PinFixture):
    def test_fast_clone_preserves_native_aliases_tuples_and_cycles(self):
        labels = ('keep', -0.0, None)
        entry = {'values': [labels]}
        loop = []
        cycle = (loop,)
        loop.append(cycle)
        value = {'pair': (entry, entry), 'entries': [entry], 'cycle': cycle}
        with patch.object(sources.copy, 'deepcopy', side_effect=AssertionError('native clone fell back')):
            output = sources._clone_pinned_catalog(value)
        left, right = output['pair']
        self.assertIs(left, right)
        self.assertIs(left, output['entries'][0])
        self.assertIsNot(left, entry)
        self.assertIsNot(left['values'], entry['values'])
        self.assertIs(left['values'][0], labels)
        self.assertEqual(left['values'][0][1].hex(), (-0.0).hex())
        self.assertIs(output['cycle'][0][0], output['cycle'])
        self.assertIsNot(output['cycle'][0], loop)

    def test_unusual_container_falls_back_without_breaking_cross_branch_aliases(self):
        class CustomList(list):
            pass

        shared = {'value': [1]}
        original = {'first': shared, 'unusual': CustomList([shared])}
        standard = copy.deepcopy
        with patch.object(sources.copy, 'deepcopy', wraps=standard) as fallback:
            output = sources._clone_pinned_catalog(original)
        self.assertIs(fallback.call_args_list[0].args[0], original)
        self.assertIs(type(output['unusual']), CustomList)
        self.assertIs(output['first'], output['unusual'][0])
        self.assertIsNot(output['first'], shared)
        self.assertIsNot(output['first']['value'], shared['value'])

    def test_session_fast_clones_only_selected_export_and_private_pin_validation(self):
        from stock_daily_candidate_runtime import selected_read_session

        with patch.object(sources, '_clone_pinned_catalog', wraps=sources._clone_pinned_catalog) as fast:
            self.assertEqual(self.reader.snapshot_descriptor(), self.snapshot)
            self.assertEqual(fast.call_count, 0)
            with selected_read_session():
                snapshot = self.reader.snapshot_descriptor()
                self.assertEqual(snapshot, self.snapshot)
                self.assertEqual(fast.call_count, 1)
                proof = self.reader.validate_pinned_context(snapshot)
                self.assertEqual(proof['verified_pin_paths'], (str(self.archive),))
                self.assertEqual(proof['pin_bytes_read'], len(self.manifest_bytes))
                self.assertEqual(fast.call_count, 2)
                route = 'finmind_price_adj'
                exported_ref, exported = snapshot['pinned_sources'][0]['entries'][route][0]
                self.assertIs(exported_ref, exported)
                with sources.PublishedSources.from_descriptor(snapshot) as restored:
                    record = restored._sources[0]['entries'][route][0][1]
                    record['metadata']['source_receipts'][0]['row_count'] = 999
                    self.assertEqual(exported['metadata']['source_receipts'][0]['row_count'], 0)
                self.assertEqual(fast.call_count, 2)
                exported['metadata']['source_receipts'][0]['row_count'] = 123
                live_entry = self.reader._sources[0]['entries'][route][0][1]
                self.assertEqual(live_entry['metadata']['source_receipts'][0]['row_count'], 0)
                with self.assertRaisesRegex(ValueError, 'descriptor hash/schema mismatch'):
                    self.reader.validate_pinned_context(snapshot)
                self.assertEqual(fast.call_count, 2)

    def test_private_fast_clone_does_not_accept_resealed_catalog_edits(self):
        from stock_daily_candidate_runtime import selected_read_session

        changed = copy.deepcopy(self.snapshot)
        route = 'finmind_government_bank'
        changed['pinned_sources'][0]['entries'][route][0][1]['metadata']['source_receipts'][0]['row_count'] = 999
        reseal(changed)
        with selected_read_session(), sources.PublishedSources.from_descriptor(changed) as restored:
            with patch.object(sources, '_clone_pinned_catalog', wraps=sources._clone_pinned_catalog) as fast:
                with self.assertRaisesRegex(ValueError, 'published_context_pin_binding_mismatch:entry_changed'):
                    restored.validate_pinned_context(changed)
                self.assertEqual(fast.call_count, 1)


    def test_private_fast_clone_keeps_rechecking_the_archived_pin(self):
        from stock_daily_candidate_runtime import selected_read_session

        with selected_read_session():
            proof = self.reader.validate_pinned_context(self.snapshot)
            self.assertEqual(proof['pin_bytes_read'], len(self.manifest_bytes))
            self.archive.write_bytes(self.manifest_bytes.replace(b'run-1', b'run-2'))
            with self.assertRaisesRegex(ValueError, 'published_context_pin_hash_mismatch'):
                self.reader.validate_pinned_context(self.snapshot)


class SessionFileTests(PinFixture):
    def write_session(self, capsys_like=None):
        context = dict(source_mode='published', sources=self.reader, expected_asof='2026-09-29',
                       data_date='2026-09-29', fingerprint=self.reader.fingerprint,
                       snapshot_descriptor=self.snapshot)
        output = self.root.parent / 'published_session_descriptor.json'
        printed = io.StringIO()
        with patch.object(projection, 'pin_published_sources_context', lambda expected_asof=None: context), \
                patch.object(sys, 'argv', ['x', '--pin', '--descriptor-output', str(output)]), \
                patch('sys.stdout', printed):
            projection.main()
        return output, printed.getvalue().strip()

    def legacy_document(self):
        document = dict(schema='single-stock-published-session-v1', expected_asof='2026-09-29',
                        data_date='2026-09-29', snapshot_descriptor=self.snapshot)
        document['descriptor_sha256'] = projection._digest(document)
        return document

    def test_session_file_is_compact_v2_and_keeps_the_v1_digests(self):
        output, digest = self.write_session()
        raw = output.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        self.assertNotIn(b'\n  ', raw)
        self.assertTrue(raw.endswith(b'}\n'))
        stored = json.loads(raw)
        self.assertEqual(stored['snapshot_descriptor']['descriptor_storage'], sources.DESCRIPTOR_STORAGE_V2)
        legacy = self.legacy_document()
        self.assertEqual(stored['descriptor_sha256'], legacy['descriptor_sha256'])          # session digest unchanged
        self.assertEqual(stored['snapshot_descriptor']['descriptor_sha256'], self.snapshot['descriptor_sha256'])
        legacy_raw = (json.dumps(legacy, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')
        self.assertLess(len(raw), 0.5 * len(legacy_raw))
        context = projection.import_published_sources_context(output, digest, '2026-09-29')
        self.assertEqual(context['fingerprint'], self.reader.fingerprint)
        self.assertEqual(context['published_descriptor_sha256'], legacy['descriptor_sha256'])
        self.assertEqual(sources._canonical(context['snapshot_descriptor']), sources._canonical(self.snapshot))
        self.assertEqual(context['pin_validation']['status'], 'verified')

    def test_old_indented_v1_session_file_still_imports(self):
        legacy = self.legacy_document()
        raw = (json.dumps(legacy, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')
        path = self.root.parent / 'legacy_session.json'
        path.write_bytes(raw)
        context = projection.import_published_sources_context(path, hashlib.sha256(raw).hexdigest(), '2026-09-29')
        self.assertEqual(context['fingerprint'], self.reader.fingerprint)
        self.assertEqual(context['pin_validation']['status'], 'verified')

    def test_tampered_v2_session_is_rejected(self):
        output, _digest = self.write_session()
        stored = json.loads(output.read_bytes())
        stored['snapshot_descriptor']['pinned_sources'][0]['entries']['finmind_price_adj'][0][0]['status'] = 'X'
        raw = sources._canonical(stored)
        output.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, 'published_session_descriptor_invalid'):
            projection.import_published_sources_context(output, hashlib.sha256(raw).hexdigest(), '2026-09-29')


class CatalogComparisonTests(unittest.TestCase):
    @staticmethod
    def reader(metadata):
        source = dict(source_id='fixture', kind='manifest_json', root='root', snapshot_id='same', index=0,
                      identity={}, entries={'fixture': [({'sha256': 'a' * 64, 'size': 1}, metadata)]}, errors={})
        return SimpleNamespace(_sources=[source], _pinned_catalog_errors=[{}], _runtime_route_errors={}, fingerprint='same')

    def compare(self, left, right):
        return sources.PublishedSources._catalog_difference(self.reader(left), self.reader(right))

    def test_ordinary_equal_catalog_does_not_serialize(self):
        left = {'a': [False, 1, -0.0, None, '\u53f0'], 'b': {'inner': 2}}
        right = {'b': {'inner': 2}, 'a': (False, 1, -0.0, None, '\u53f0')}
        with patch.object(sources, '_canonical', side_effect=AssertionError('catalog hot path serialized')):
            self.assertIsNone(self.compare(left, right))

    def test_comparison_agrees_with_canonical_hash_equality(self):
        cases = [
            (True, 1), (1, 1.0), (False, 0), (0.0, -0.0), (-0.0, -0.0), (1e40, 1e40),
            ([1, 2], [2, 1]), ([1, None], (1, None)), ({'x': 1}, {'y': 1}),
            ({'a': 1, 'b': 2}, {'b': 2, 'a': 1}), ('\u00e9', 'e\u0301'),
            ({1: 'value'}, {'1': 'value'}), (1 << 2100, 1 << 2100),
        ]
        for left, right in cases:
            with self.subTest(left=left, right=right):
                expected = sources._sha(sources._canonical(left)) == sources._sha(sources._canonical(right))
                self.assertEqual(self.compare(left, right) is None, expected)

    def test_invalid_catalogs_are_rejected_even_after_an_earlier_difference(self):
        circular = []
        circular.append(circular)
        for value, exception in [(float('nan'), ValueError), (float('inf'), ValueError),
                                 (float('-inf'), ValueError), ('\ud800', UnicodeEncodeError),
                                 (object(), TypeError), (circular, ValueError), ({1: 0, 'a': 0}, TypeError)]:
            with self.subTest(exception=exception), self.assertRaises(exception):
                self.compare({'a': 1, 'z': value}, {'a': 2, 'z': value})

    def test_runtime_error_bookkeeping_gates_are_unchanged(self):
        reader, restored = self.reader({}), self.reader({})
        restored._runtime_route_errors[(True, 'fixture')] = 'invalid index type'
        self.assertEqual(sources.PublishedSources._catalog_difference(reader, restored),
                         'descriptor_runtime_route_error_invalid')
        reader._sources[0]['errors']['fixture'] = 'not recorded'
        with self.assertRaisesRegex(ValueError, 'published_context_catalog_mismatch'):
            sources.PublishedSources._catalog_difference(reader, restored)


class PinBindingTests(PinFixture):
    def resealed_session(self, change):
        """A self-consistent session whose catalog was edited after pinning (descriptor and session resealed)."""
        changed = copy.deepcopy(self.snapshot)
        change(changed)
        reseal(changed)
        document = dict(schema='single-stock-published-session-v1', expected_asof='2026-09-29',
                        data_date='2026-09-29', snapshot_descriptor=changed)
        document['descriptor_sha256'] = projection._digest(document)
        raw = sources._canonical(document)
        path = self.root.parent / 'resealed_session.json'
        path.write_bytes(raw)
        return changed, path, hashlib.sha256(raw).hexdigest()

    def test_resealed_catalog_edits_are_rejected_by_the_binding(self):
        def edit_metadata(descriptor):
            pair = descriptor['pinned_sources'][0]['entries']['finmind_government_bank'][0]
            pair[1]['metadata']['source_receipts'][0]['row_count'] = 9999      # pair shares one object

        def drop_route(descriptor):
            descriptor['pinned_sources'][0]['entries'].pop('finmind_government_bank')

        def add_entry(descriptor):
            entries = descriptor['pinned_sources'][0]['entries']['finmind_price_adj']
            entries.append(copy.deepcopy(entries[0]))

        def change_identity(descriptor):
            descriptor['pinned_sources'][0]['identity']['producer_id'] = 'other-producer'
            descriptor['sources'][0]['producer_id'] = 'other-producer'

        def change_ref_only(descriptor):
            pairs = descriptor['pinned_sources'][0]['entries']['finmind_price_adj']
            pairs[0] = (dict(pairs[0][0], status='PARTIAL'), pairs[0][1])

        for change, reason in ((edit_metadata, 'entry_changed'), (drop_route, 'unpinned_entry'),
                               (add_entry, 'pinned_entry_not_in_manifest'), (change_identity, 'identity_changed'),
                               (change_ref_only, 'ref_changed')):
            with self.subTest(change=change.__name__):
                changed, path, digest = self.resealed_session(change)
                restored = sources.PublishedSources.from_descriptor(changed)
                with self.assertRaisesRegex(ValueError, 'published_context_pin_binding_mismatch:' + reason):
                    restored.validate_pinned_context(changed)
                with self.assertRaises(ValueError) as caught:
                    projection.import_published_sources_context(path, digest, '2026-09-29')
                self.assertEqual(str(caught.exception), 'published_snapshot_pin_invalid')
                self.assertIn('published_context_pin_binding_mismatch', str(caught.exception.__cause__))

    def test_untouched_catalog_binds_on_the_archive_and_on_the_current_head(self):
        proof = self.reader.validate_pinned_context(self.snapshot)
        self.assertEqual(proof['verified_pin_paths'], (str(self.archive),))
        self.assertEqual(proof['pin_bytes_read'], len(self.manifest_bytes))
        self.archive.unlink()
        self.assertEqual(self.reader.validate_pinned_context(self.snapshot)['verified_pin_paths'],
                         (str(self.current),))

    def test_corrupt_json_with_a_matching_hash_is_rejected_after_the_hash_check(self):
        corrupt = self.manifest_bytes[:-1] + b',}'
        digest = sources._sha(corrupt)
        (self.root / '_manifests' / (digest + '.json')).write_bytes(corrupt)
        changed = copy.deepcopy(self.snapshot)
        state = changed['pinned_sources'][0]
        state['snapshot_id'] = state['identity']['manifest_sha256'] = digest
        changed['sources'][0].update(snapshot_id=digest, manifest_sha256=digest)
        changed['snapshot_fingerprint'] = sources._sha(json.dumps(
            [(state['source_id'], digest, state.get('error'))], ensure_ascii=True).encode())
        reseal(changed)
        restored = sources.PublishedSources.from_descriptor(changed)
        with self.assertRaisesRegex(ValueError, 'published_context_pin_json_invalid'):
            restored.validate_pinned_context(changed)

    def test_changed_file_still_reports_its_hash_mismatch_first(self):
        self.archive.write_bytes(self.manifest_bytes.replace(b'run-1', b'run-2'))
        with self.assertRaisesRegex(ValueError, 'published_context_pin_hash_mismatch'):
            self.reader.validate_pinned_context(self.snapshot)
        self.archive.write_bytes(b'not json at all')
        with self.assertRaisesRegex(ValueError, 'published_context_pin_hash_mismatch'):
            self.reader.validate_pinned_context(self.snapshot)


@dataclass(frozen=True)
class _FixturePartitionProof:
    logical_sha256: str
    row_count: int
    physical: tuple
    codec: str
    bytes_verified: bool = field(compare=False)


class SelectedPartitionReceiptTests(PinFixture):
    @contextlib.contextmanager
    def partition(self, route, *, helper=True):
        bridge = sources.market_daily_reader
        rows = [
            {'stock_id': '2330', 'date': '2026-09-18', 'nested': {'marks': [1]}},
            {'stock_id': '2317', 'date': '2026-09-19', 'nested': {'marks': [2]}},
            {'stock_id': '2330', 'date': '2026-09-28', 'nested': {'marks': [3]}},
        ]
        payload_refs = []
        for name, raw in (('market-days.json', b'descriptor'), ('market-base.bin', b'base'),
                          ('market-patch.bin', b'patch')):
            (self.root / name).write_bytes(raw)
            payload_refs.append(dict(path=name, sha256=sources._sha(raw), size=len(raw)))
        entry = dict(payload_refs[0], route_id=route, status='SUCCESS',
                     record_count=len(rows), body_format=bridge.BODY_FORMAT)
        raw_manifest = sources._canonical(dict(schema=sources.PUBLICATION_SCHEMA_V1, datasets=[entry]))
        archive = self.archive.parent / (sources._sha(raw_manifest) + '.json')
        archive.write_bytes(raw_manifest)
        logical = sources._sha(sources._canonical(rows))
        state = SimpleNamespace(events=[], codec='approved-v1', fail_decode=False,
                                drop_row=False, change_codec=False, invert_mode=None)

        def physical_refs(root, ref, *, route_id=None):
            self.assertEqual(root, self.root)
            self.assertEqual(ref['route_id'], route)
            return [dict(root=str(root), ref=dict(ref=item['path'], sha256=item['sha256'], size=item['size']),
                         expand=False) for item in payload_refs]

        def iter_rows(root, ref, *, route_id=None):
            self.assertEqual(root, self.root)
            self.assertEqual(ref['route_id'], route)
            self.assertIn(route_id, (None, route))
            state.events.append('decode')
            yield from copy.deepcopy(rows[:-1] if state.drop_row else rows)
            if state.fail_decode:
                raise ValueError('fixture invalid logical tail')
            if state.change_codec:
                state.codec = 'changed-during-decode'

        def verify(root, ref, *, route_id, before_decode=False):
            self.assertEqual((root, route_id, ref), (self.root, route, entry))
            mode = 'bind' if before_decode else 'hash'
            state.events.append(mode)
            bytes_verified = not before_decode
            if state.invert_mode == mode:
                bytes_verified = not bytes_verified
            physical = tuple((part['path'], part['sha256'], part['size'],
                             sources._file_identity((root / part['path']).stat()) if before_decode
                             else sources._verify_file(root, part)[2]) for part in payload_refs)
            return _FixturePartitionProof(logical, len(rows), physical, state.codec, bytes_verified)

        @contextlib.contextmanager
        def reader():
            with sources.PublishedSources([
                    sources.SourceSpec('manifest_json', self.root, archive, 'shared_market_data')]) as source:
                source.validate_pinned_context(source.snapshot_descriptor())
                yield source

        with patch.object(bridge, 'physical_refs', physical_refs), patch.object(bridge, 'iter_rows', iter_rows), \
                patch.object(bridge, 'SelectedPartitionProof', _FixturePartitionProof, create=True), \
                patch.object(bridge, 'verify_selected_partition', verify if helper else None, create=True):
            yield SimpleNamespace(state=state, reader=reader, rows=rows, entry=entry,
                                  logical=logical, patch_path=self.root / payload_refs[-1]['path'])

    def selected_rows(self, source, route, captured, *, receipt=None, end='2026-09-30'):
        item, = source.projection_artifacts(route)

        def collect(row):
            return row['stock_id'] == '2330'

        def selected(row):
            return collect(row) and row['date'] <= end

        result = []
        with contextlib.closing(source.iter_selected_session_artifact_rows(route, selected,
                item=item, collect=collect, reusable=receipt, captured=captured)) as artifacts:
            for artifact, rows in artifacts:
                with contextlib.closing(rows):
                    result.append((artifact, list(rows)))
        self.assertEqual(source._reader_owner.users, 0)
        return result

    def test_partition_uses_one_full_decode_and_independently_hashes_replay(self):
        from stock_daily_candidate_runtime import selected_read_session

        for route in ('finmind_price_adj', 'official_market_daily'):
            with self.subTest(route=route), selected_read_session(), self.partition(route) as case:
                captured = []
                with case.reader() as first:
                    [(artifact, rows)] = self.selected_rows(first, route, captured, end='2026-09-20')
                    self.assertEqual(case.state.events, ['bind', 'decode', 'hash'])
                    self.assertEqual(artifact.content_sha256, case.entry['sha256'])
                    self.assertEqual(rows, [case.rows[0]])
                    rows[0]['nested']['marks'].append(999)
                receipt, = captured
                self.assertEqual(receipt.count, len(case.rows))
                self.assertEqual(receipt.partition_proof.logical_sha256, case.logical)
                self.assertIs(receipt.partition_proof.bytes_verified, True)
                with case.reader() as second:
                    replayed = []
                    [(again, rows)] = self.selected_rows(second, route, replayed, receipt=receipt)
                    self.assertEqual((again, rows), (artifact, [case.rows[0], case.rows[2]]))
                    self.assertIs(replayed[0], receipt)
                self.assertEqual(case.state.events, ['bind', 'decode', 'hash', 'hash'])

    def test_cold_partition_failure_never_exposes_rows_or_publishes_receipt(self):
        from stock_daily_candidate_runtime import selected_read_session

        for change, diagnostic in (('fail_decode', 'invalid logical tail'),
                                   ('drop_row', 'partition record count mismatch'),
                                   ('change_codec', 'partition proof changed')):
            route = 'official_market_daily'
            with self.subTest(change=change), selected_read_session(), self.partition(route) as case:
                setattr(case.state, change, True)
                captured = []
                with case.reader() as reader:
                    self.assertEqual(self.selected_rows(reader, route, captured), [])
                    self.assertIn(diagnostic, reader.diagnostics[-1])
                self.assertEqual(captured, [])
                self.assertEqual(case.state.events, ['bind', 'decode'] if change == 'fail_decode'
                                 else ['bind', 'decode', 'hash'])

    def test_partition_replay_rejects_same_stat_patch_tamper_or_codec_change(self):
        from stock_daily_candidate_runtime import selected_read_session

        route = 'finmind_price_adj'
        for change, diagnostic in (('patch', 'artifact hash mismatch'), ('codec', 'partition proof changed')):
            with self.subTest(change=change), selected_read_session(), self.partition(route) as case:
                captured = []
                with case.reader() as first:
                    self.selected_rows(first, route, captured)
                if change == 'patch':
                    stamp = case.patch_path.stat()
                    case.patch_path.write_bytes(b'other')
                    os.utime(case.patch_path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                else:
                    case.state.codec = 'other-codec'
                replayed = []
                with case.reader() as second:
                    self.assertEqual(self.selected_rows(second, route, replayed, receipt=captured[0]), [])
                    self.assertIn(diagnostic, second.diagnostics[-1])
                self.assertEqual(replayed, [])
                self.assertEqual(case.state.events, ['bind', 'decode', 'hash', 'hash'])

    def test_partition_without_verify_helper_keeps_legacy_validation_and_stream(self):
        from stock_daily_candidate_runtime import selected_read_session

        route = 'official_market_daily'
        with selected_read_session(), self.partition(route, helper=False) as case, case.reader() as reader:
            captured = []
            [(_, rows)] = self.selected_rows(reader, route, captured)
            self.assertEqual(rows, [case.rows[0], case.rows[2]])
            self.assertEqual(captured, [])
            self.assertEqual(case.state.events, ['decode', 'decode'])


    def test_partition_proof_equality_cannot_substitute_for_byte_verification(self):
        from stock_daily_candidate_runtime import selected_read_session

        route = 'finmind_price_adj'
        for phase in ('bind', 'cold_hash', 'replay_hash'):
            with self.subTest(phase=phase), selected_read_session(), self.partition(route) as case:
                receipt = None
                if phase == 'replay_hash':
                    captured = []
                    with case.reader() as first:
                        self.selected_rows(first, route, captured)
                    receipt, = captured
                    proof = receipt.partition_proof
                    self.assertEqual(proof, _FixturePartitionProof(
                        proof.logical_sha256, proof.row_count, proof.physical, proof.codec, False))
                case.state.invert_mode = 'bind' if phase == 'bind' else 'hash'
                rejected = []
                with case.reader() as reader:
                    self.assertEqual(self.selected_rows(reader, route, rejected, receipt=receipt), [])
                    self.assertIn('partition byte verification mode mismatch', reader.diagnostics[-1])
                self.assertEqual(rejected, [])
                self.assertEqual(case.state.events, {
                    'bind': ['bind'], 'cold_hash': ['bind', 'decode', 'hash'],
                    'replay_hash': ['bind', 'decode', 'hash', 'hash']}[phase])


class SelectedJSONReceiptTests(PinFixture):
    def publication(self, raw, declared, *, route='finmind_price_adj', digest=None, size=None):
        path = self.root / 'selected-payload.json'
        path.write_bytes(raw)
        entry = dict(path=path.name, sha256=sources._sha(raw) if digest is None else digest,
                     size=len(raw) if size is None else size, route_id=route,
                     status='SUCCESS', record_count=declared)
        manifest = sources._canonical(dict(schema=sources.PUBLICATION_SCHEMA_V1, datasets=[entry]))
        archive = self.archive.parent / (sources._sha(manifest) + '.json')
        archive.write_bytes(manifest)

        @contextlib.contextmanager
        def reader():
            with sources.PublishedSources([
                    sources.SourceSpec('manifest_json', self.root, archive, 'shared_market_data')]) as source:
                source.validate_pinned_context(source.snapshot_descriptor())
                yield source

        return SimpleNamespace(path=path, archive=archive, entry=entry, reader=reader)

    @staticmethod
    def collect(row):
        return isinstance(row, dict) and row.get('stock_id') == '2330'

    def artifacts(self, reader, captured, *, route='finmind_price_adj',
                  collect=None, predicate=None, reusable=None):
        item, = reader.projection_artifacts(route)
        return reader.iter_selected_session_artifact_rows(route,
            predicate=self.collect if predicate is None else predicate,
            item=item, collect=self.collect if collect is None else collect,
            reusable=reusable, captured=captured)

    def read(self, reader, captured, **kwargs):
        result = []
        with contextlib.closing(self.artifacts(reader, captured, **kwargs)) as artifacts:
            for artifact, rows in artifacts:
                with contextlib.closing(rows):
                    result.append((artifact, list(rows)))
        self.assertEqual(reader._reader_owner.users, 0)
        return result

    def test_cold_filters_and_freezes_rows_replay_hashes_without_decoding(self):
        from stock_daily_candidate_runtime import selected_read_session

        selected = [
            {'stock_id': '2330', 'date': '2026-09-18', 'nested': {'marks': [1]}},
            {'stock_id': '2330', 'date': '2026-09-28', 'nested': {'marks': [3]}},
        ]
        data = [selected[0], {'stock_id': '2317'}, selected[1], 12]
        raw = json.dumps({'records': [{'stock_id': '2330', 'other_array': True}],
                          'data': data, 'rows': [{'ignored': True}], 'fetched_at': 'fixture'}).encode('utf-8')
        case = self.publication(raw, len(data))
        captured, calls = [], []

        def collect(row):
            calls.append(row)
            return self.collect(row)

        def first_window(row):
            row['nested']['marks'].append(8)
            return row['date'] <= '2026-09-20'

        with selected_read_session():
            with case.reader() as first, \
                    patch.object(sources, '_validate_rows_impl', wraps=sources._validate_rows_impl) as validate, \
                    patch.object(sources, '_verify_file', wraps=sources._verify_file) as rehash:
                [(artifact, rows)] = self.read(first, captured, collect=collect, predicate=first_window)
                self.assertEqual((validate.call_count, rehash.call_count), (1, 0))
                self.assertEqual(artifact.content_sha256, case.entry['sha256'])
                self.assertEqual(artifact.metadata['payload_metadata'], {'fetched_at': 'fixture'})
                self.assertEqual(rows[0]['nested']['marks'], [1, 8])
                self.assertEqual(len(rows), 1)
                rows[0]['nested']['marks'].append(9)
            receipt, = captured
            self.assertEqual((receipt.array, receipt.count), ('data', len(data)))
            self.assertEqual(len(calls), len(data) + 1)
            self.assertEqual(len(receipt.rows), 2)
            with self.assertRaises(TypeError):
                receipt.rows[0]['nested']['marks'] = ()
            replayed = []
            with case.reader() as second, \
                    patch.object(sources, '_validate_rows_impl', wraps=sources._validate_rows_impl) as validate, \
                    patch.object(sources, '_verify_file', wraps=sources._verify_file) as rehash:
                [(again, rows)] = self.read(second, replayed, reusable=receipt, collect=collect)
                self.assertEqual((validate.call_count, rehash.call_count), (0, 1))
                self.assertEqual((again, rows), (artifact, selected))
            self.assertEqual(len(calls), len(data) + 1)
            self.assertIs(replayed[0], receipt)

    def test_scalar_container_utf8_and_number_boundaries(self):
        from stock_daily_candidate_runtime import selected_read_session

        raw = ('[ \r\n {"z":"\u53f0\u7063","stock_id":"2330",'
               '"int":9007199254740993123456789,"neg":-0.0,"exp":1.25e-7,'
               '"nested":[{"\\u0061":true},null,[],{}]},\t0.125e+3 \n] ').encode('utf-8')
        expected = json.loads(raw)[0]
        for chunk in (1, 7, 29, 1024):
            with self.subTest(chunk=chunk), selected_read_session():
                case = self.publication(raw, 2)
                captured = []
                with case.reader() as reader, patch.object(sources, '_CHUNK_SIZE', chunk):
                    [(_, rows)] = self.read(reader, captured)
                self.assertEqual(rows, [expected])
                self.assertEqual(list(rows[0]), list(expected))
                self.assertEqual(list(rows[0]['nested'][0]), ['a'])
                self.assertEqual(sources.math.copysign(1, rows[0]['neg']), -1)
                self.assertEqual(captured[0].count, 2)

    def test_invalid_content_never_exposes_artifact_or_receipt(self):
        from stock_daily_candidate_runtime import selected_read_session

        prefix = b'{"data":[{"stock_id":"2330"}]'
        for tail, diagnostic in (
                (b',"ignored":[{"extra":{"a":1,"\\u0061":2}}]}', 'duplicate JSON key'),
                (b',"\\u0064ata":[]}', 'duplicate or invalid JSON key'),
                (b',"ignored":["\xff"]}', 'utf-8'),
                (b',"ignored":[{"value":NaN}]}', 'nonstandard JSON number'),
                (b',"ignored":[Infinity]}', 'nonstandard JSON number'),
                (b',"ignored":[-Infinity]}', 'nonstandard JSON number'),
                (b',"ignored":[{"value":1e9999}]}', 'nonstandard JSON number'),
                (b',"ignored":[1,]}', 'invalid or truncated JSON value'),
                (b',"ignored":[1 2]}', 'invalid or truncated JSON delimiter'),
                (b',"ignored":[1', 'invalid or truncated JSON delimiter'),
                (b',"ignored":[01]}', 'invalid JSON value suffix'),
                (b'} {}', 'trailing JSON content')):
            with self.subTest(tail=tail), selected_read_session():
                case = self.publication(prefix + tail, 1)
                rejected = []
                with case.reader() as reader, patch.object(sources, '_CHUNK_SIZE', 11):
                    self.assertEqual(self.read(reader, rejected), [])
                    self.assertIn(diagnostic, reader.diagnostics[-1])
                self.assertEqual(rejected, [])

    def test_selected_array_precedence_counts_empty_and_rejects_bad_declarations(self):
        from stock_daily_candidate_runtime import selected_read_session

        raw = b'{"rows":[{"stock_id":"2330"}],"data":[],"records":[1,2]}'
        for route in ('finmind_price_adj', 'official_market_daily'):
            for declared in (0, None, 1, False, '0'):
                with self.subTest(route=route, declared=declared), selected_read_session():
                    case = self.publication(raw, declared, route=route)
                    captured = []
                    with case.reader() as reader:
                        result = self.read(reader, captured, route=route)
                        if declared is not None and (type(declared) is not int or declared != 0):
                            self.assertEqual((result, captured), ([], []))
                            self.assertIn('record count mismatch', reader.diagnostics[-1])
                        else:
                            [(_, rows)] = result
                            self.assertEqual(rows, [])
                            self.assertEqual((captured[0].array, captured[0].count), ('data', 0))

    def test_filter_failure_defers_to_legacy_reader_after_validation(self):
        from stock_daily_candidate_runtime import selected_read_session

        def collect(row):
            raise KeyError('collect fallback')

        with selected_read_session():
            case = self.publication(b'[{"stock_id":"2330"},{"stock_id":"2317"}]', 2)
            captured = []
            with case.reader() as reader, \
                    patch.object(sources, '_stream_rows', wraps=sources._stream_rows) as stream:
                [(_, rows)] = self.read(reader, captured, collect=collect)
                self.assertEqual(stream.call_count, 1)
            self.assertEqual(rows, [{'stock_id': '2330'}])
            self.assertEqual(captured, [])

    def test_replay_rejects_same_stat_content_tamper(self):
        from stock_daily_candidate_runtime import selected_read_session

        raw = b'[{"stock_id":"2330","x":1}]'
        with selected_read_session():
            case = self.publication(raw, 1)
            captured = []
            with case.reader() as reader:
                self.read(reader, captured)
            stamp = case.path.stat()
            case.path.write_bytes(raw.replace(b'1', b'2'))
            os.utime(case.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(sources._file_identity(case.path.stat()), captured[0].identity)
            rejected = []
            with case.reader() as reader:
                self.assertEqual(self.read(reader, rejected, reusable=captured[0]), [])
                self.assertIn('artifact hash mismatch', reader.diagnostics[-1])
            self.assertEqual(rejected, [])

    def test_cold_hash_or_size_mismatch_never_captures(self):
        from stock_daily_candidate_runtime import selected_read_session

        raw = b'[{"stock_id":"2330"}]'
        for kwargs, diagnostic in (({'digest': '0' * 64}, 'hash'), ({'size': len(raw) + 1}, 'size')):
            with self.subTest(diagnostic=diagnostic), selected_read_session():
                case = self.publication(raw, 1, **kwargs)
                captured = []
                with case.reader() as reader:
                    self.assertEqual(self.read(reader, captured), [])
                    self.assertIn('artifact ' + diagnostic + ' mismatch', reader.diagnostics[-1])
                self.assertEqual(captured, [])

    def test_unfinished_read_or_pin_change_never_captures(self):
        from stock_daily_candidate_runtime import selected_read_session

        raw = b'[{"stock_id":"2330"}]'
        for changed in (False, True):
            with self.subTest(changed=changed), selected_read_session():
                case = self.publication(raw, 1)
                captured = []
                with case.reader() as reader, contextlib.closing(self.artifacts(reader, captured)) as artifacts:
                    _, rows = next(artifacts)
                    with contextlib.closing(rows):
                        self.assertEqual(next(rows), {'stock_id': '2330'})
                        if changed:
                            case.archive.write_bytes(case.archive.read_bytes() + b' ')
                            with self.assertRaisesRegex(sources.PublishedArtifactValidationError, 'manifest changed'):
                                next(rows)
                self.assertEqual(captured, [])
                self.assertEqual(reader._reader_owner.users, 0)

    def test_without_selected_session_the_old_reader_is_unchanged(self):
        raw = b'[{"stock_id":"2330"}]'
        case = self.publication(raw, 5)
        captured = []
        with case.reader() as reader, \
                patch.object(sources._JSONStream, '_selected_array', side_effect=AssertionError('selected parser')):
            [(_, rows)] = self.read(reader, captured)
        self.assertEqual(rows, [{'stock_id': '2330'}])
        self.assertEqual(captured, [])


class PinWithoutByteCapTests(unittest.TestCase):
    """The pinned head is verified whatever its size, by one streamed pass (C1; formerly 64 MiB)."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = (Path(temp.name) / 'shared_market_data').resolve()
        self.current = self.root / '_metadata' / 'stock_data_current.json'
        self.current.parent.mkdir(parents=True)
        (self.root / '_manifests').mkdir()
        canonical_root = patch.object(sources, '_CANONICAL_SHARED_MARKET_DATA_ROOT', self.root)
        canonical_root.start()
        self.addCleanup(canonical_root.stop)
        payload = b'{"data":[{"stock_id":"2330","date":"2026-09-29","close":100}]}'
        (self.root / 'payload.json').write_bytes(payload)
        # one dataset entry larger than the former 64 MiB cap (its receipts), plus insignificant whitespace
        receipts = 'r' * (65 * 1024 * 1024)
        manifest = sources._canonical({
            'schema': 'stock-data-publication-v1', 'producer_id': 'fixture-producer', 'run_id': 'run-big',
            'datasets': [{'route_id': 'finmind_price_adj', 'path': 'payload.json', 'sha256': sources._sha(payload),
                          'size': len(payload), 'status': 'SUCCESS',
                          'metadata': {'source_receipts': [receipts]}}]})
        self.manifest_bytes = manifest + b' ' * 4096
        self.current.write_bytes(self.manifest_bytes)
        self.archive = self.root / '_manifests' / (sources._sha(self.manifest_bytes) + '.json')
        self.archive.write_bytes(self.manifest_bytes)
        self.reader = sources.PublishedSources([
            sources.SourceSpec('manifest_json', self.root, self.current, 'shared_market_data')])
        self.snapshot = self.reader.snapshot_descriptor()

    def test_pin_larger_than_64_mib_is_verified_in_bounded_blocks(self):
        requests = []
        real_open = Path.open

        def recording_open(path, *args, **kwargs):
            handle = real_open(path, *args, **kwargs)
            if path.name.endswith('.json') and path.parent.name == '_manifests':
                real_read = handle.read

                def read(size=-1):
                    requests.append(size)
                    return real_read(size)
                handle.read = read
            return handle

        with patch.object(Path, 'open', recording_open):
            proof = self.reader.validate_pinned_context(self.snapshot)
        self.assertEqual(proof['status'], 'verified')
        self.assertEqual(proof['pin_bytes_read'], len(self.manifest_bytes))
        self.assertTrue(requests)
        self.assertTrue(all(0 < size <= sources._CHUNK_SIZE for size in requests), requests[:5])

    def test_changed_large_pin_is_still_rejected(self):
        self.archive.write_bytes(self.manifest_bytes[:-1] + b'\t')
        with self.assertRaisesRegex(ValueError, 'published_context_pin_hash_mismatch'):
            self.reader.validate_pinned_context(self.snapshot)


class StreamGrowthTests(unittest.TestCase):
    def test_compact_selected_array_avoids_per_row_peeks(self):
        raw = b'[' + b','.join([b'{"i":1,"nested":{"x":[2]}}'] * 500) + b']'
        legacy, selected = (sources._JSONStream(io.BytesIO(raw), selected_json=mode)
                            for mode in (False, True))
        with patch.object(legacy, 'peek', wraps=legacy.peek) as old_peek, \
                patch.object(selected, 'peek', wraps=selected.peek) as new_peek, \
                patch.object(selected.decoder, 'raw_decode', wraps=selected.decoder.raw_decode) as decode:
            expected = list(legacy.array())
            self.assertEqual(list(selected._selected_array()), expected)
            self.assertEqual(decode.call_count, len(expected))
            self.assertEqual(new_peek.call_count, 2)
            self.assertGreater(old_peek.call_count, 2 * len(expected))

    def test_a_large_value_is_decoded_a_logarithmic_number_of_times(self):
        value = 'x' * (24 * sources._CHUNK_SIZE)
        raw = json.dumps([value, 1, {'k': [value]}]).encode()
        stream = sources._JSONStream(io.BytesIO(raw))
        calls = []
        decode = stream.decoder.raw_decode

        def counting(text, index=0):
            calls.append(index)
            return decode(text, index)
        stream.decoder.raw_decode = counting
        self.assertEqual(list(stream.array()), [value, 1, {'k': [value]}])
        self.assertLess(len(calls), 30)                     # about 2 x log2(24) + 3, formerly about 2 x 24


if __name__ == '__main__':
    unittest.main()
