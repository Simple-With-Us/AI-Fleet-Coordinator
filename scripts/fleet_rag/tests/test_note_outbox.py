"""Crash, outage and replacement fixtures for private Notes delivery intent."""
from dataclasses import asdict
import fcntl
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from fleet_rag import note_outbox as box, note_upsert, sources


def document(text='A durable operational note body with enough content.', name='p1'):
    return sources.Doc('note/ABC/ICNote/'+name,'Note',text,'apple-note','fleet','note','CODEX')


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'outbox'

    def pending(self,receipt):
        return json.loads((self.root/(receipt['key']+'.json')).read_text())

    def test_durable_private_queue_and_outage_backoff(self):
        receipt=box.enqueue_id(document().doc_id,root=self.root,now=100)
        self.assertEqual(self.root.stat().st_mode&0o777,0o700)
        self.assertEqual((self.root/(receipt['key']+'.json')).stat().st_mode&0o777,0o600)
        def unavailable(_record):raise RuntimeError('provider-private-sentinel')
        result=box.drain(unavailable,root=self.root,now=100)
        self.assertEqual(result['pending'],1)
        self.assertEqual(self.pending(receipt)['next_attempt'],130)
        self.assertNotIn('provider-private-sentinel',json.dumps(self.pending(receipt)))
        self.assertNotIn('text_markdown',json.dumps(self.pending(receipt)))
        self.assertNotIn(document().text_markdown,json.dumps(self.pending(receipt)))
        delivery=mock.Mock(return_value=True)
        box.drain(delivery,root=self.root,now=110);delivery.assert_not_called()

    def test_persist_failure_and_full_spool_do_not_claim_queued(self):
        with mock.patch.object(box.os,'replace',side_effect=PermissionError('fixture')):
            with self.assertRaises(PermissionError):box.enqueue_id(document().doc_id,root=self.root)
        self.assertFalse(list(self.root.glob('*.json')))
        self.assertFalse(list(self.root.glob('.pending-*')))
        first=box.enqueue_id(document().doc_id,root=self.root)
        with mock.patch.object(box,'MAX_PENDING',1):
            with self.assertRaisesRegex(box.OutboxError,'outbox-full'):
                box.enqueue_id(document(name='p2').doc_id,root=self.root)
        self.assertTrue(self.pending(first))

    def test_old_ack_cannot_remove_newer_version(self):
        old=box.enqueue_id(document().doc_id,root=self.root)
        newer={}
        def deliver(_record):
            newer.update(box.enqueue_id(document().doc_id,root=self.root))
            return True
        result=box.drain(deliver,root=self.root)
        self.assertEqual(result['superseded'],1)
        self.assertNotEqual(old['version'],newer['version'])
        self.assertEqual(self.pending(newer)['version'],newer['version'])

    def test_crash_between_receipt_and_unlink_retries_idempotently(self):
        receipt=box.enqueue_id(document().doc_id,root=self.root)
        atomic=box._atomic
        def crash(directory,name,record):
            atomic(directory,name,record)
            if name.startswith('receipt-'):raise OSError('fixture crash')
        with mock.patch.object(box,'_atomic',side_effect=crash):
            self.assertEqual(box.drain(lambda _record:True,root=self.root,now=100)['item_failed'], 1)
        self.assertTrue(self.pending(receipt))
        # The attempt was counted before delivery (AFC-939), so the retry waits out its backoff.
        self.assertEqual(box.drain(lambda _record:True,root=self.root,now=100)['verified'],0)
        result=box.drain(lambda _record:True,root=self.root,now=131)
        self.assertEqual(result['verified'],1)
        self.assertFalse((self.root/(receipt['key']+'.json')).exists())

    def test_explicit_source_delete_cancels_old_body(self):
        receipt=box.enqueue_id(document().doc_id,root=self.root)
        box.cancel(document().doc_id,root=self.root)
        callback=mock.Mock(return_value=True)
        box.drain(callback,root=self.root);callback.assert_not_called()
        self.assertFalse((self.root/(receipt['key']+'.json')).exists())
        with mock.patch.object(box, 'MAX_PENDING', 1):
            box.enqueue_id(document(name='p2').doc_id, root=self.root)

    def test_symlink_spool_or_pending_record_is_refused(self):
        self.root.symlink_to(Path(self.temp.name))
        with self.assertRaises(OSError):box.enqueue_id(document().doc_id,root=self.root)

    def test_malformed_record_is_quarantined_without_blocking_other_notes(self):
        box.enqueue_id(document().doc_id,root=self.root)
        malformed=self.root/('0'*64+'.json')
        malformed.write_text('{malformed-private-sentinel');malformed.chmod(0o600)
        result=box.drain(lambda _record:True,root=self.root)
        self.assertEqual((result['quarantined'],result['verified']),(1,1))
        self.assertFalse(malformed.exists())
        receipt=json.loads((self.root/('quarantine-'+'0'*64+'.json')).read_text())
        self.assertNotIn('private-sentinel',json.dumps(receipt))
        self.assertTrue((self.root/receipt['preserved_as']).exists())

    def test_duplicate_drainer_cannot_enter_provider_or_ack_while_note_lock_held(self):
        queued=box.enqueue_id(document().doc_id,root=self.root)
        with box._delivery_lock(self.root,queued['key']):
            deliver=mock.Mock(return_value=True)
            result=box.drain(deliver,root=self.root)
        deliver.assert_not_called();self.assertEqual(result['pending'],1)

    def test_coding_metadata_baseline_then_native_edit_queue_contains_no_title_or_body(self):
        row={'id':'x-coredata://ABC/ICNote/p1','name':'A private Coding title','modified':'first','created':'original'}
        first=box.reconcile_coding(root=self.root,metadata_reader=lambda:[row])
        self.assertTrue(first['baseline_only']);self.assertEqual(first['queued'],0)
        self.assertFalse(list(self.root.glob('[a-f0-9]'*64+'.json')))
        changed=box.reconcile_coding(root=self.root,metadata_reader=lambda:[{**row,'modified':'newer'}])
        self.assertEqual(changed['queued'],1)
        stored=(self.root/'coding-metadata.json').read_text()
        self.assertNotIn(row['name'],stored)
        self.assertNotIn('text_markdown',stored)
        before=stored
        with self.assertRaises(RuntimeError):
            box.reconcile_coding(root=self.root,metadata_reader=mock.Mock(side_effect=RuntimeError('provider-outage')))
        self.assertEqual((self.root/'coding-metadata.json').read_text(),before)

    def test_orphaned_cancel_temp_sentinels_are_cleaned_on_enqueue(self):
        box.enqueue_id(document(name='p1').doc_id,root=self.root)
        orphan=self.root/'cancelled-deadbeef.tmp-0123456789abcdef'
        orphan.write_text('')
        box.enqueue_id(document(name='p2').doc_id,root=self.root)
        self.assertFalse(orphan.exists())

    def test_permanent_delivery_does_not_block_a_later_coding_update(self):
        row={'id':'x-coredata://ABC/ICNote/p1','name':'Title','modified':'first','created':'original'}
        box.reconcile_coding(root=self.root,metadata_reader=lambda:[row])
        changed=box.reconcile_coding(root=self.root,metadata_reader=lambda:[{**row,'modified':'newer'}])
        self.assertEqual(changed['queued'],1)
        # Mark the queued record permanently failed, then change the note again.
        queued_files=[p for p in self.root.glob('*.json') if p.name!='coding-metadata.json']
        self.assertEqual(len(queued_files),1)
        record=json.loads(queued_files[0].read_text())
        record['delivery_state']='permanent'
        queued_files[0].write_text(json.dumps(record))
        again=box.reconcile_coding(root=self.root,metadata_reader=lambda:[{**row,'modified':'third'}])
        self.assertEqual(again['queued'],1)


class ReceiverTests(unittest.TestCase):
    setUp = OutboxTests.setUp
    pending = OutboxTests.pending
    def test_corrupt_hash_wrong_id_and_missing_chunk_never_ack(self):
        doc=document()
        rows,_=note_upsert.ingest.doc_rows(doc,'fixture')
        payload=rows[0]['payload']
        qd=mock.Mock()
        for bad in (None,{'id':'point','payload':{**payload,'text':'corrupted'}},{'id':'point','payload':{**payload,'doc_id':'note/OTHER'}},{'id':'point','payload':{**payload,'title':'outdated title'}}):
            qd.retrieve.return_value=bad
            self.assertFalse(note_upsert.receiver_verified(doc,qd,['point']))
        qd.retrieve.return_value={'id':'point','payload':payload}
        self.assertTrue(note_upsert.receiver_verified(doc,qd,['point']))

    def test_newer_provider_write_during_old_delivery_remains_pending_then_wins(self):
        from fleet_rag.tests.test_ingest import FakeQdrant
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/'outbox';state=Path(temporary)/'state.json'
            current={'id':'x-coredata://ABC/ICNote/p1','name':'Note','text':'The first committed Coding note body.','modified':'2026-11-13T10:00:00','revision':'first'}
            box.enqueue_id('note/ABC/ICNote/p1',root=root)
            class Receiver(FakeQdrant):
                changed=False
                def upsert(self,points,wait=True):
                    result=super().upsert(points,wait)
                    if not self.changed:
                        self.changed=True
                        current.update(text='The newer committed Coding note body.',revision='newer')
                        box.enqueue_id('note/ABC/ICNote/p1',root=root)
                    return result
                def retrieve(self,point_id,**kwargs):
                    point=self.points.get(point_id)
                    return {'id':point_id,'payload':point['payload']} if point else None
            qd=Receiver()
            def read(_doc_id):return dict(current)
            with mock.patch.object(note_upsert,'STATE_PATH',state),mock.patch.object(note_upsert.core,'load_config',return_value={'fixture':True}),mock.patch.object(note_upsert.core,'Qdrant',return_value=qd),mock.patch.object(box,'prepare_document',side_effect=lambda doc:asdict(doc)),mock.patch.object(note_upsert.ingest,'embed',side_effect=lambda cfg,texts:[[0.1]*4 for _ in texts]),mock.patch.object(note_upsert.ingest,'gitleaks_gate',return_value=set()),mock.patch.object(note_upsert.ingest,'EMBED_RATE',1e9):
                deliver=lambda record:note_upsert.deliver_queued_note(record,root=root,read_current=read)
                first=box.drain(deliver,root=root)
                self.assertEqual(first['superseded'],1)
                self.assertTrue(list(root.glob('[a-f0-9]'*64+'.json')))
                second=box.drain(deliver,root=root)
            self.assertEqual(second['verified'],1)
            self.assertEqual(len(qd.points),1)
            payload=next(iter(qd.points.values()))['payload']
            self.assertEqual(payload['doc_id'],'note/ABC/ICNote/p1')
            self.assertIn('newer committed',payload['text'])

    def test_provider_read_failure_is_pending_without_loading_credentials(self):
        with mock.patch.object(note_upsert.core,'load_config') as config:
            with self.assertRaisesRegex(box.DeliveryError, '^delivery-outcome-unknown$'):
                note_upsert.deliver_queued_note({'schema':2,'doc_id':'note/ABC/ICNote/p1'},read_current=mock.Mock(side_effect=RuntimeError('private provider diagnostic')))
        config.assert_not_called()

    def test_original_secret_gate_runs_before_scrub_or_staging(self):
        from simple_tools import secretscan
        original = document()
        original.text_markdown = 'Original multiline field.\nStill the original field.'
        with mock.patch.object(secretscan, 'scan', side_effect=lambda text: 'detected' if text == original.text_markdown else None) as scanner, mock.patch('fleet_rag.scrub.scrub') as scrubber, mock.patch.object(box.tempfile, 'TemporaryDirectory') as staging:
            with self.assertRaisesRegex(box.DeliveryError, '^note-secret-gate-refused$'):
                box.prepare_document(original)
        self.assertEqual(original.text_markdown, scanner.call_args.args[0])
        scrubber.assert_not_called(); staging.assert_not_called()

    def test_item_filesystem_failure_does_not_block_later_record(self):
        receipts = [box.enqueue_id(document(name=name).doc_id, root=self.root) for name in ('p1', 'p2')]
        ordered = sorted(receipts, key=lambda receipt: receipt['key'])
        current = box.current
        def fault(root, key, version):
            if key == ordered[0]['key']:
                raise OSError('private-path-sentinel')
            return current(root, key, version)
        with mock.patch.object(box, 'current', side_effect=fault):
            result = box.drain(lambda record: True, root=self.root, limit=2)
        self.assertEqual((result['item_failed'], result['verified']), (1, 1))
        self.assertTrue(self.pending(ordered[0]))
        self.assertNotIn('private-path-sentinel', json.dumps(result))

    def test_delivery_failures_have_fixed_classification_and_permanent_hold(self):
        for status, category in ((408, 'retryable'), (429, 'retryable'), (503, 'retryable'), (403, 'permanent'), (None, 'outcome-unknown')):
            with self.subTest(status=status):
                queued = box.enqueue_id(document().doc_id, root=self.root, now=100)
                failure = RuntimeError('private-provider-sentinel')
                failure.status = status
                result = box.drain(mock.Mock(side_effect=failure), root=self.root, now=100)
                self.assertEqual(result[category], 1)
                self.assertEqual(self.pending(queued)['delivery_state'], category)
                self.assertNotIn('private-provider-sentinel', json.dumps(self.pending(queued)))
                if category == 'permanent':
                    callback = mock.Mock(return_value=True)
                    box.drain(callback, root=self.root, now=999999)
                    callback.assert_not_called()

    def test_actual_http_wrapper_preserves_typed_status_context_without_body_reflection(self):
        import io
        import urllib.error
        from fleet_rag import core
        for status, category in ((403, 'permanent'), (429, 'retryable'), (503, 'retryable')):
            with self.subTest(status=status):
                provider = urllib.error.HTTPError('https://fixture.invalid/points', status, 'private-diagnostic', {}, io.BytesIO(b'private-body-sentinel'))
                with mock.patch.object(core.urllib.request, 'urlopen', side_effect=provider):
                    try:
                        core.http_json('https://fixture.invalid/points', retries=0)
                    except core.FleetRagError as error:
                        failure = box.delivery_failure(error)
                    else:
                        self.fail('HTTP wrapper did not propagate failure')
                self.assertEqual(failure.category, category)
                self.assertNotIn('private', str(failure))
                self.assertIsNone(failure.__context__)

    def test_malformed_provider_snapshot_fails_before_credentials(self):
        for snapshot in (None, {}, {'id': 3}, {'id':'x-coredata://ABC/ICNote/p1','name':'Note','text':None,'revision':'r'},
                         {'id':'', 'name':'Note', 'text':'Body', 'revision':'r'},
                         {'id':'   ', 'name':'Note', 'text':'Body', 'revision':'r'}):
            with self.subTest(snapshot=snapshot), mock.patch.object(note_upsert.core, 'load_config') as config:
                with self.assertRaisesRegex(box.DeliveryError, '^provider-contract-invalid$'):
                    note_upsert.deliver_queued_note({'schema':2,'doc_id':'note/ABC/ICNote/p1'}, read_current=lambda _id: snapshot)
                config.assert_not_called()

    def test_child_timeout_and_missing_executable_are_fixed_statuses(self):
        import subprocess
        from simple_tools import notes
        for error, status in ((subprocess.TimeoutExpired('private-command', 1),124), (FileNotFoundError('private-path'),127)):
            with mock.patch.object(notes.subprocess, 'run', side_effect=error):
                result = notes.retry_rag_outbox({})
            self.assertEqual(result['exit_status'], status)
            self.assertNotIn('private', json.dumps(result))
            with mock.patch.object(box, 'enqueue_id', return_value={'key':'0' * 64}), mock.patch.object(notes.subprocess, 'run', side_effect=error):
                result = notes._fleet_rag_upsert({'action':'create'}, 'x-coredata://ABC/ICNote/p1', {})
            self.assertEqual(result['exit_status'], status)
            self.assertEqual(result['state'], 'queued')
            self.assertNotIn('private', json.dumps(result))

    def test_revision_change_without_a_new_event_holds_pending(self):
        from fleet_rag.core import content_hash
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/'outbox';state=Path(temporary)/'state.json'
            doc=document();doc.seat='FLEET'
            queued=box.enqueue_id(doc.doc_id,root=root,now=100)
            state.write_text(json.dumps({doc.doc_id:{'doc_hash':content_hash(doc.text_markdown),'chunk_ids':['point'],'source':'apple-note'}}))
            row=note_upsert.ingest.doc_rows(doc,'fixture')[0][0]
            qd=mock.Mock();qd.retrieve.return_value={'id':'point','payload':row['payload']}
            snapshot={'id':'x-coredata://ABC/ICNote/p1','name':'Note','text':doc.text_markdown,'modified':'2026-11-13T10:00:00','revision':'before'}
            reader=mock.Mock(side_effect=[snapshot,{**snapshot,'revision':'after'}])
            with mock.patch.object(note_upsert,'STATE_PATH',state),mock.patch.object(note_upsert.core,'load_config',return_value={'fixture':True}),mock.patch.object(note_upsert.core,'Qdrant',return_value=qd),mock.patch.object(box,'prepare_document',side_effect=lambda doc:asdict(doc)):
                result=box.drain(lambda record:note_upsert.deliver_queued_note(record,root=root,read_current=reader),root=root,now=100)
            self.assertEqual(result['pending'],1)
            self.assertEqual(json.loads((root/(queued['key']+'.json')).read_text())['attempts'],1)


class BatchedReceiverProofTests(unittest.TestCase):
    """AFC-939:  the receiver proof reads points in batches, so a large note fits the runner's 30 s child."""

    def receiver(self, rows, drop=None, alter=None):
        from fleet_rag import core
        stored = {}
        for row in rows:
            payload = dict(row['payload'])
            if alter and row['id'] == alter:
                payload['title'] = 'outdated title'
            if row['id'] != drop:
                stored[row['id']] = {'id': row['id'], 'payload': payload}
        qd = core.Qdrant.__new__(core.Qdrant)
        qd.collection = 'fixture'
        calls = []

        def call(path, body=None, **_kwargs):
            calls.append(len(body['ids']))
            self.assertEqual(path, '/collections/fixture/points')
            return {'result': [stored[i] for i in body['ids'] if i in stored]}

        qd._call = call
        qd.retrieve = mock.Mock(side_effect=AssertionError('point-by-point read'))
        return qd, calls

    def test_a_large_note_is_proved_in_batches_and_a_gap_or_mismatch_still_fails(self):
        paragraphs = ['Section %d of a long living Coding note. ' % i + ' '.join('detail%d-%d' % (i, j) for j in range(170)) for i in range(300)]
        doc = document(text='\n\n'.join(paragraphs))
        rows, _ = note_upsert.ingest.doc_rows(doc, 'fixture')
        ids = [row['id'] for row in rows]
        self.assertGreater(len(set(ids)), 256)
        qd, calls = self.receiver(rows)
        self.assertTrue(note_upsert.receiver_verified(doc, qd, ids))
        self.assertEqual(calls, [256, len(set(ids)) - 256])
        for kwargs in ({'drop': ids[5]}, {'alter': ids[-1]}):
            with self.subTest(**kwargs):
                qd, _calls = self.receiver(rows, **kwargs)
                self.assertFalse(note_upsert.receiver_verified(doc, qd, ids))


class InterruptedDeliveryTests(unittest.TestCase):
    """AFC-939:  a delivery cut short keeps what it embedded and never loops on the same record."""

    setUp = OutboxTests.setUp
    pending = OutboxTests.pending

    def test_killed_delivery_backs_off_and_unblocks_the_next_record(self):
        receipts = [box.enqueue_id(document(name=name).doc_id, root=self.root, now=100) for name in ('p1', 'p2')]
        first, second = sorted(receipts, key=lambda receipt: receipt['key'])

        class Killed(BaseException):
            """Stands in for SIGKILL:  nothing in drain runs after it."""

        with self.assertRaises(Killed):
            box.drain(mock.Mock(side_effect=Killed()), root=self.root, now=100, limit=1)
        record = self.pending(first)
        self.assertEqual((record['attempts'], record['next_attempt']), (1, 130))
        second_doc = self.pending(second)['doc_id']
        delivered = []
        result = box.drain(lambda record: delivered.append(record['doc_id']) or True, root=self.root, now=101, limit=1)
        self.assertEqual(result['verified'], 1)
        self.assertEqual(delivered, [second_doc])
        self.assertFalse((self.root / (second['key'] + '.json')).exists())
        self.assertTrue((self.root / (first['key'] + '.json')).exists())

    def test_delivery_in_progress_is_due_again_without_counting_a_failure(self):
        queued = box.enqueue_id(document().doc_id, root=self.root, now=100)
        result = box.drain(mock.Mock(side_effect=box.DeliveryInProgress()), root=self.root, now=100)
        self.assertEqual((result['in_progress'], result['pending']), (1, 1))
        record = self.pending(queued)
        self.assertEqual((record['attempts'], record['next_attempt']), (0, 0))
        self.assertNotIn('delivery_state', record)
        self.assertEqual(box.drain(lambda _record: True, root=self.root, now=100)['verified'], 1)

    def test_interrupted_delivery_resumes_without_reembedding(self):
        from fleet_rag import ingest
        from fleet_rag.tests.test_ingest import FakeQdrant
        paragraphs = ['Section %d of a long living Coding note. ' % i + ' '.join('detail%d-%d' % (i, j) for j in range(170)) for i in range(30)]
        current = {'id': 'x-coredata://ABC/ICNote/p1', 'name': 'Long Living Note', 'text': '\n\n'.join(paragraphs), 'modified': '2026-12-02T01:00:00', 'revision': 'r1'}
        clock = [0.0]
        embedded = []

        def embed(_cfg, texts):
            embedded.extend(texts)
            clock[0] += 5.0
            return [[0.1] * 4 for _ in texts]

        class Receiver(FakeQdrant):
            def retrieve(self, point_id, **kwargs):
                point = self.points.get(point_id)
                return {'id': point_id, 'payload': point['payload']} if point else None

        qd = Receiver()
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / 'state.json'
            box.enqueue_id('note/ABC/ICNote/p1', root=self.root, now=100)
            with mock.patch.object(note_upsert, 'STATE_PATH', state), \
                    mock.patch.object(note_upsert.core, 'load_config', return_value={'fixture': True}), \
                    mock.patch.object(note_upsert.core, 'Qdrant', return_value=qd), \
                    mock.patch.object(box, 'prepare_document', side_effect=lambda doc: asdict(doc)), \
                    mock.patch.object(ingest, 'embed', side_effect=embed), \
                    mock.patch.object(ingest, 'gitleaks_gate', return_value=set()), \
                    mock.patch.object(ingest, 'EMBED_RATE', 1e9), \
                    mock.patch.object(ingest.time, 'monotonic', side_effect=lambda: clock[0]):
                read = lambda _doc_id: dict(current)
                stopped = box.drain(lambda record: note_upsert.deliver_queued_note(record, root=self.root, read_current=read, deadline=12.0), root=self.root, now=100)
                self.assertEqual(stopped['in_progress'], 1)
                chunk_count = len(ingest.doc_rows(sources.Doc('note/ABC/ICNote/p1', 'Long Living Note', current['text'], 'apple-note', 'fleet', 'note', 'FLEET'), 'probe')[0])
                self.assertGreater(chunk_count, 24)
                # Stopped at a batch boundary after three batches of eight, each already upserted.
                self.assertEqual(len(embedded), 24)
                self.assertEqual(len(qd.points), 24)
                self.assertTrue(all(len(batch) <= 8 for batch in qd.upserts))
                finished = box.drain(lambda record: note_upsert.deliver_queued_note(record, root=self.root, read_current=read), root=self.root, now=100)
            self.assertEqual(finished['verified'], 1)
            self.assertEqual(len(embedded), chunk_count)
            self.assertEqual(len(set(embedded)), chunk_count)
            self.assertEqual(len(qd.points), chunk_count)

    def test_budget_exhausted_before_any_batch_backs_off(self):
        from fleet_rag import ingest
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / 'state.json'
            current = {'id': 'x-coredata://ABC/ICNote/p1', 'name': 'Note', 'text': 'A durable operational note body with enough content.', 'modified': '2026-12-02T01:00:00', 'revision': 'r1'}
            queued = box.enqueue_id('note/ABC/ICNote/p1', root=self.root, now=100)
            embed = mock.Mock()
            with mock.patch.object(note_upsert, 'STATE_PATH', state), \
                    mock.patch.object(note_upsert.core, 'load_config', return_value={'fixture': True}), \
                    mock.patch.object(note_upsert.core, 'Qdrant', return_value=__import__('fleet_rag.tests.test_ingest', fromlist=['FakeQdrant']).FakeQdrant()), \
                    mock.patch.object(box, 'prepare_document', side_effect=lambda doc: asdict(doc)), \
                    mock.patch.object(ingest, 'embed', embed), \
                    mock.patch.object(ingest, 'gitleaks_gate', return_value=set()):
                result = box.drain(lambda record: note_upsert.deliver_queued_note(record, root=self.root, read_current=lambda _id: dict(current), deadline=0.0), root=self.root, now=100)
        embed.assert_not_called()
        self.assertEqual(result['retryable'], 1)
        record = self.pending(queued)
        self.assertEqual((record['attempts'], record['next_attempt'], record['failure_code']), (1, 130, 'delivery-budget-exhausted'))


class ProviderReadTests(unittest.TestCase):
    def test_coding_metadata_cap_precedes_provider_property_reads_and_refuses_overcap_before_enqueue(self):
        from fleet_rag import notes_export
        row=notes_export.US.join(('x-coredata://ABC/ICNote/p1','Title','modified','created'))+notes_export.RS
        with tempfile.TemporaryDirectory() as temporary,mock.patch.object(notes_export,'_osascript',return_value=row) as run:
            result=notes_export.list_current_coding_metadata()
            self.assertEqual(len(result),1)
            script=run.call_args.args[0]
            self.assertIn('folder "Coding" of account "iCloud"',script)
            self.assertIn('set metadataLimit to 10000',script)
            self.assertIn('set outputLimit to 2097152',script)
            self.assertLess(script.index('if (count of notes of f) > metadataLimit'),script.index('set ids to id of every note of f'))
            self.assertNotIn('body of',script)
            self.assertEqual(run.call_args.kwargs,{'timeout':15,'isolated_env':True})
            run.return_value=row*(notes_export.MAX_CODING_NOTES+1)
            with mock.patch.object(box,'enqueue_id') as enqueue,mock.patch.object(notes_export,'read_current_coding_note') as body_reader:
                with self.assertRaisesRegex(notes_export.NotesUnavailable,'coding-metadata-too-large'):
                    box.reconcile_coding(root=Path(temporary)/'outbox')
            enqueue.assert_not_called();body_reader.assert_not_called()
            self.assertFalse((Path(temporary)/'outbox').exists())

    def test_read_is_coding_only_bounded_and_revision_includes_content(self):
        from fleet_rag import notes_export
        raw_id='x-coredata://ABC/ICNote/p1'
        reply=notes_export.US.join((raw_id,'Title','2026-11-13T10:00:00','<div>Title</div><div>Body lesson.</div>'))
        with mock.patch.object(notes_export,'_osascript',return_value=reply) as run:
            first=notes_export.read_current_coding_note('note/ABC/ICNote/p1')
        self.assertIn('folder "Coding"',run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs,{'timeout':30,'isolated_env':True})
        self.assertNotIn('Title',first['text'])
        with mock.patch.object(notes_export,'_osascript',return_value=reply.replace('Body lesson.','Updated lesson.')):
            second=notes_export.read_current_coding_note('note/ABC/ICNote/p1')
        self.assertNotEqual(first['revision'],second['revision'])


class StuckRecordTests(unittest.TestCase):
    """AFC-940:  gone, secret-flagged and undated notes no longer loop in the outbox."""

    setUp = OutboxTests.setUp
    pending = OutboxTests.pending

    def test_read_takes_a_note_without_dates(self):
        from fleet_rag import notes_export
        raw_id = 'x-coredata://ABC/ICNote/p1'
        reply = notes_export.US.join((raw_id, 'Title', '', '<div>Title</div><div>Body lesson.</div>'))
        with mock.patch.object(notes_export, '_osascript', return_value=reply) as run:
            snapshot = notes_export.read_current_coding_note('note/ABC/ICNote/p1')
        self.assertEqual(snapshot['modified'], '')
        self.assertIn('Body lesson.', snapshot['text'])
        script = run.call_args.args[0]
        self.assertIn('if m is missing value then set m to creation date of n', script)
        self.assertNotIn('(modification date of n) as', script)

    def test_read_names_a_note_gone_from_coding(self):
        from fleet_rag import notes_export
        gone = notes_export.NotesUnavailable(
            'osascript error: /tmp/x.applescript:1:2: execution error: coding-note-unavailable (-2700)')
        with mock.patch.object(notes_export, '_osascript', side_effect=gone):
            with self.assertRaisesRegex(notes_export.NotesUnavailable, '^coding-note-not-in-coding$'):
                notes_export.read_current_coding_note('note/ABC/ICNote/p1')
        other = notes_export.NotesUnavailable('osascript error: execution error: coding-note-changed (-2700)')
        with mock.patch.object(notes_export, '_osascript', side_effect=other):
            with self.assertRaisesRegex(notes_export.NotesUnavailable, '^coding-note-read-unavailable$'):
                notes_export.read_current_coding_note('note/ABC/ICNote/p1')

    def _gone_reader(self):
        from fleet_rag import notes_export
        return mock.Mock(side_effect=notes_export.NotesUnavailable('coding-note-not-in-coding'))

    def test_gone_note_is_a_retryable_failure_whatever_its_attempts(self):
        with mock.patch.object(note_upsert.core, 'load_config') as config:
            for attempts in (0, 50):
                record = {'schema': 2, 'doc_id': 'note/ABC/ICNote/p1', 'attempts': attempts}
                with self.assertRaises(box.DeliveryError) as raised:
                    note_upsert.deliver_queued_note(record, read_current=self._gone_reader())
                self.assertEqual((raised.exception.category, raised.exception.code), ('retryable', 'note-not-in-coding'))
        config.assert_not_called()

    def _drain_once(self, deliver, now):
        return box.drain(deliver, root=self.root, now=now, limit=1)

    def test_only_gone_reads_in_a_row_retire_a_record(self):
        queued = box.enqueue_id(document().doc_id, root=self.root, now=100)
        gone = mock.Mock(side_effect=box.DeliveryError('retryable', 'note-not-in-coding'))
        locked = mock.Mock(side_effect=box.DeliveryError('retryable', 'delivery-http-retryable'))
        now = 100
        # Many earlier failures of another kind never count toward retiring the note.
        for _ in range(6):
            self._drain_once(locked, now); now += 4000
        self._drain_once(gone, now); now += 4000
        self.assertEqual((self.pending(queued)['gone_reads'], self.pending(queued)['attempts']), (1, 7))
        # Another outcome resets the run.
        self._drain_once(locked, now); now += 4000
        self.assertNotIn('gone_reads', self.pending(queued))
        for _ in range(box.GONE_AFTER_READS - 1):
            self._drain_once(gone, now); now += 4000
        self.assertEqual(self.pending(queued)['gone_reads'], box.GONE_AFTER_READS - 1)
        result = self._drain_once(gone, now)
        self.assertEqual((result['source_gone'], result['pending']), (1, 0))
        self.assertFalse((self.root / (queued['key'] + '.json')).exists())
        receipt = json.loads((self.root / ('receipt-' + queued['key'] + '.json')).read_text())
        self.assertEqual((receipt['state'], receipt['doc_id']), ('source-gone', document().doc_id))

    def test_a_retired_note_that_returns_unchanged_is_queued_again(self):
        row = {'id': 'x-coredata://ABC/ICNote/p1', 'name': 'Note', 'modified': '2026-12-01T10:00:00', 'created': ''}
        other = dict(row, id='x-coredata://ABC/ICNote/p2')
        self.assertTrue(box.reconcile_coding(root=self.root, metadata_reader=lambda: [row, other])['baseline_only'])
        queued = box.enqueue_id(document().doc_id, root=self.root, now=100)
        gone = mock.Mock(side_effect=box.DeliveryError('retryable', 'note-not-in-coding'))
        now = 100
        for _ in range(box.GONE_AFTER_READS):
            self._drain_once(gone, now); now += 4000
        self.assertFalse((self.root / (queued['key'] + '.json')).exists())
        result = box.reconcile_coding(root=self.root, metadata_reader=lambda: [row, other])
        self.assertEqual((result['changed'], result['queued']), (1, 1))
        self.assertEqual(self.pending(queued)['doc_id'], document().doc_id)

    def test_secret_gate_refusal_is_permanent_and_stops_retrying(self):
        from fleet_rag import scrub
        from simple_tools import secretscan
        with mock.patch.object(secretscan, 'scan', return_value=None), \
                mock.patch.object(box.shutil, 'which', return_value='/usr/bin/gitleaks'), \
                mock.patch.object(scrub, 'gitleaks_flagged', return_value=True):
            with self.assertRaises(box.DeliveryError) as raised:
                box.prepare_document(document())
        self.assertEqual((raised.exception.category, raised.exception.code), ('permanent', 'note-secret-gate-refused'))
        queued = box.enqueue_id(document().doc_id, root=self.root, now=100)
        box.drain(mock.Mock(side_effect=raised.exception), root=self.root, now=100)
        self.assertEqual(self.pending(queued)['delivery_state'], 'permanent')
        later = mock.Mock(return_value=True)
        result = box.drain(later, root=self.root, now=10 ** 9)
        later.assert_not_called()
        self.assertEqual(result['permanent'], 1)

    def test_missing_gitleaks_is_retryable(self):
        from simple_tools import secretscan
        with mock.patch.object(secretscan, 'scan', return_value=None), \
                mock.patch.object(box.shutil, 'which', return_value=None):
            with self.assertRaises(box.DeliveryError) as raised:
                box.prepare_document(document())
        self.assertEqual((raised.exception.category, raised.exception.code), ('retryable', 'note-secret-gate-unavailable'))


class EndlessRetryTests(unittest.TestCase):
    """AFC-942:  a record nothing can change stops retrying until the note itself changes."""

    setUp = OutboxTests.setUp
    pending = OutboxTests.pending

    ID = 'note/ABC/ICNote/p1'

    def current(self, **fields):
        base = {'id': 'x-coredata://ABC/ICNote/p1', 'name': 'Note', 'text': 'A durable operational note body.', 'modified': '2026-12-02T01:00:00', 'revision': 'r1'}
        return dict(base, **fields)

    def _deliver(self, reader):
        queued = box.enqueue_id(self.ID, root=self.root, now=100)
        with mock.patch.object(note_upsert.core, 'load_config', return_value={'fixture': True}):
            box.drain(lambda record: note_upsert.deliver_queued_note(record, root=self.root, read_current=reader), root=self.root, now=100)
        return queued

    def assertParked(self, queued, code):
        record = self.pending(queued)
        self.assertEqual((record['delivery_state'], record['failure_code']), ('permanent', code))
        again = mock.Mock(return_value=True)
        box.drain(again, root=self.root, now=10 ** 10)
        again.assert_not_called()

    def test_read_names_a_too_large_note_and_keeps_a_mid_read_edit_retryable(self):
        from fleet_rag import notes_export
        big = notes_export.NotesUnavailable('osascript error: execution error: coding-note-too-large (-2700)')
        with mock.patch.object(notes_export, '_osascript', side_effect=big):
            with self.assertRaisesRegex(notes_export.NotesUnavailable, '^coding-note-too-large$'):
                notes_export.read_current_coding_note(self.ID)
        edited = notes_export.NotesUnavailable('osascript error: execution error: coding-note-changed (-2700)')
        with mock.patch.object(notes_export, '_osascript', side_effect=edited):
            with self.assertRaisesRegex(notes_export.NotesUnavailable, '^coding-note-read-unavailable$'):
                notes_export.read_current_coding_note(self.ID)

    def test_a_note_that_grows_too_large_after_the_write_stays_pending(self):
        from fleet_rag import ingest, notes_export
        from fleet_rag.tests.test_ingest import FakeQdrant

        class Receiver(FakeQdrant):
            def retrieve(self, point_id, **kwargs):
                point = self.points.get(point_id)
                return {'id': point_id, 'payload': point['payload']} if point else None

        reader = mock.Mock(side_effect=[self.current(), notes_export.NotesUnavailable('coding-note-too-large')])
        queued = box.enqueue_id(self.ID, root=self.root, now=100)
        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch.object(note_upsert, 'STATE_PATH', Path(temporary) / 'state.json'), \
                    mock.patch.object(note_upsert.core, 'load_config', return_value={'fixture': True}), \
                    mock.patch.object(note_upsert.core, 'Qdrant', return_value=Receiver()), \
                    mock.patch.object(box, 'prepare_document', side_effect=lambda doc: asdict(doc)), \
                    mock.patch.object(ingest, 'embed', side_effect=lambda cfg, texts: [[0.1] * 4 for _ in texts]), \
                    mock.patch.object(ingest, 'gitleaks_gate', return_value=set()), \
                    mock.patch.object(ingest, 'EMBED_RATE', 1e9):
                result = box.drain(lambda record: note_upsert.deliver_queued_note(record, root=self.root, read_current=reader), root=self.root, now=100)
        self.assertEqual((result['verified'], result['pending'], result['retryable']), (0, 1, 1))
        self.assertEqual(reader.call_count, 2)
        record = self.pending(queued)
        self.assertEqual((record['delivery_state'], record['failure_code']), ('retryable', 'note-too-large'))

    def test_too_large_read_is_parked(self):
        from fleet_rag import notes_export
        self.assertParked(self._deliver(mock.Mock(side_effect=notes_export.NotesUnavailable('coding-note-too-large'))), 'note-too-large')

    def test_invalid_read_is_parked(self):
        from fleet_rag import notes_export
        self.assertParked(self._deliver(mock.Mock(side_effect=notes_export.NotesUnavailable('coding-note-read-invalid'))), 'provider-contract-invalid')

    def test_other_read_failures_stay_retryable(self):
        from fleet_rag import notes_export
        queued = self._deliver(mock.Mock(side_effect=notes_export.NotesUnavailable('coding-note-read-unavailable')))
        self.assertNotEqual(self.pending(queued).get('delivery_state'), 'permanent')

    def test_over_size_prepared_body_is_parked(self):
        from simple_tools import secretscan
        with mock.patch.object(secretscan, 'scan', return_value=None), mock.patch.object(box, 'MAX_BODY', 5):
            queued = self._deliver(lambda _id: self.current())
        self.assertParked(queued, 'note-too-large')

    def test_wrong_source_is_parked(self):
        from simple_tools import secretscan
        doc = asdict(document())
        doc['source'] = 'other'
        with mock.patch.object(secretscan, 'scan', return_value=None):
            with self.assertRaises(box.DeliveryError) as raised:
                box.prepare_document(sources.Doc(**doc))
        self.assertEqual((raised.exception.category, raised.exception.code), ('permanent', 'provider-contract-invalid'))

    def test_empty_title_and_body_is_parked(self):
        self.assertParked(self._deliver(lambda _id: self.current(name=' ', text='')), 'note-empty')

    def test_a_parked_too_large_note_is_queued_again_when_its_metadata_changes(self):
        from fleet_rag import notes_export
        row = {'id': 'x-coredata://ABC/ICNote/p1', 'name': 'Title', 'modified': 'first', 'created': 'original'}
        box.reconcile_coding(root=self.root, metadata_reader=lambda: [row])
        self.assertEqual(box.reconcile_coding(root=self.root, metadata_reader=lambda: [dict(row, modified='second')])['queued'], 1)
        record_path = next(p for p in self.root.glob('*.json') if p.name != 'coding-metadata.json')
        reader = mock.Mock(side_effect=notes_export.NotesUnavailable('coding-note-too-large'))
        with mock.patch.object(note_upsert.core, 'load_config', return_value={'fixture': True}):
            box.drain(lambda record: note_upsert.deliver_queued_note(record, root=self.root, read_current=reader), root=self.root, now=100)
        self.assertEqual(json.loads(record_path.read_text())['delivery_state'], 'permanent')
        again = box.reconcile_coding(root=self.root, metadata_reader=lambda: [dict(row, modified='third')])
        self.assertEqual(again['queued'], 1)
        requeued = json.loads(record_path.read_text())
        self.assertNotIn('delivery_state', requeued)
        self.assertNotIn('failure_code', requeued)
        delivered = mock.Mock(return_value=True)
        self.assertEqual(box.drain(delivered, root=self.root, now=10 ** 6)['verified'], 1)
        delivered.assert_called_once()

    def test_an_in_progress_attempt_drops_the_cause_an_earlier_one_left(self):
        queued = box.enqueue_id(self.ID, root=self.root, now=100)
        box.drain(mock.Mock(side_effect=box.DeliveryError('retryable', 'delivery-http-retryable')), root=self.root, now=100)
        box.drain(mock.Mock(side_effect=box.DeliveryInProgress()), root=self.root, now=10 ** 6)
        record = self.pending(queued)
        self.assertNotIn('failure_code', record)
        self.assertNotIn('delivery_state', record)
        self.assertEqual((record['attempts'], record['next_attempt']), (1, 0))

    def test_an_undelivered_attempt_drops_the_cause_an_earlier_one_left(self):
        queued = box.enqueue_id(self.ID, root=self.root, now=100)
        box.drain(mock.Mock(side_effect=box.DeliveryError('retryable', 'delivery-http-retryable')), root=self.root, now=100)
        self.assertEqual(self.pending(queued)['failure_code'], 'delivery-http-retryable')
        box.drain(mock.Mock(return_value=False), root=self.root, now=10 ** 6)
        record = self.pending(queued)
        self.assertNotIn('failure_code', record)
        self.assertNotIn('delivery_state', record)
        self.assertEqual(record['attempts'], 2)

    def test_new_codes_carry_only_the_code(self):
        for code in ('note-too-large', 'note-empty'):
            error = box.DeliveryError('permanent', code)
            self.assertEqual((str(error), error.code), (code, code))


class DuplicateNoteTests(unittest.TestCase):
    """AFC-942:  two notes with the same title and body share one recall point, and both deliver."""

    setUp = OutboxTests.setUp

    def test_identical_notes_both_verify_and_keep_the_shared_point(self):
        from fleet_rag import ingest
        from fleet_rag.tests.test_ingest import FakeQdrant

        class Receiver(FakeQdrant):
            def retrieve(self, point_id, **kwargs):
                point = self.points.get(point_id)
                return {'id': point_id, 'payload': point['payload']} if point else None

        qd = Receiver()
        notes = {'note/ABC/ICNote/' + name: {'id': 'x-coredata://ABC/ICNote/' + name, 'name': 'Untitled', 'text': '', 'modified': '', 'revision': 'r1'} for name in ('p1', 'p2')}
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / 'state.json'
            with mock.patch.object(note_upsert, 'STATE_PATH', state), \
                    mock.patch.object(note_upsert.core, 'load_config', return_value={'fixture': True}), \
                    mock.patch.object(note_upsert.core, 'Qdrant', return_value=qd), \
                    mock.patch.object(box, 'prepare_document', side_effect=lambda doc: asdict(doc)), \
                    mock.patch.object(ingest, 'embed', side_effect=lambda cfg, texts: [[0.1] * 4 for _ in texts]), \
                    mock.patch.object(ingest, 'gitleaks_gate', return_value=set()), \
                    mock.patch.object(ingest, 'EMBED_RATE', 1e9):
                deliver = lambda record: note_upsert.deliver_queued_note(record, root=self.root, read_current=lambda doc_id: dict(notes[doc_id]))
                for doc_id in notes:
                    box.enqueue_id(doc_id, root=self.root, now=100)
                    self.assertEqual(box.drain(deliver, root=self.root, now=100, only_key=box._key(doc_id))['verified'], 1)
                # Redelivering the first takes the shared point back and still verifies.
                box.enqueue_id('note/ABC/ICNote/p1', root=self.root, now=100)
                self.assertEqual(box.drain(deliver, root=self.root, now=100)['verified'], 1)
            stored = json.loads(state.read_text())
        self.assertEqual(len(qd.points), 1)
        (point_id, point), = qd.points.items()
        self.assertEqual(point['payload']['doc_id'], 'note/ABC/ICNote/p1')
        self.assertEqual([stored[doc_id]['chunk_ids'] for doc_id in notes], [[point_id], [point_id]])
