import unittest
from dataclasses import replace
from review_alerts import detect, service, wakes
from simple_tools import wake_router as W

REPO='Org/Repo'
HEAD='a'*40
BASE='b'*40
class BlockerProof(unittest.TestCase):
    def accepted(self,row):
        proof=service.source_identity(row)
        self.assertIsNotNone(proof)
        wake=W.Wake(wake_id=wakes.wake_id_for(REPO,1,row['kind'],row['event_id']), require_pr=REPO+'#1')
        self.assertEqual(W.source_event(proof,wake),proof)
        return proof,wake
    def test_ci_batch_has_exact_source_members_and_roundtrips(self):
        runs=[dict(id=i,head_sha=HEAD,name='test'+str(i),status='completed',conclusion='failure',completed_at='2026-11-28T20:00:00Z')for i in [2,1]]
        row=next(x for x in detect.derive(REPO,1,HEAD,[],[],runs,{},pull={})if x['kind']=='ci_failed')
        row['epoch']=0
        proof,wake=self.accepted(row)
        self.assertEqual(proof['event_id'],'ci1+2')
        self.assertEqual([m['id']for m in proof['members']],[1,2])
        self.assertIsNone(service.source_identity({**row,'members':None}))
        self.assertIsNone(W.source_event({**proof,'event_id':'ci2'},wake))
        self.assertIsNone(W.source_event({**proof,'observation':{}},wake))
    def test_ci_missing_time_and_oversized_members_fail_closed_at_producer(self):
        for count, stamp in [(1, None), (101, '2026-11-28T20:00:00Z')]:
            runs=[dict(id=i,head_sha=HEAD,name='test'+str(i),status='completed',conclusion='failure',completed_at=stamp) for i in range(1,count+1)]
            row=next(x for x in detect.derive(REPO,1,HEAD,[],[],runs,{},pull={}) if x['kind']=='ci_failed')
            self.assertIsNone(row['members'])
            self.assertIsNone(service.source_identity({**row,'epoch':0}))

    def test_conflict_state_observation_roundtrips_without_inventing_old_time(self):
        row=dict(repo=REPO,number=1,kind='merge_blocked',event_id='mb'+HEAD+':'+BASE+':conflicts',epoch=0,observed_time='2026-11-28T20:00:00Z',observation=dict(head=HEAD,base=BASE,blockers=['conflicts']))
        proof,wake=self.accepted(row)
        self.assertIsNone(service.source_identity({**row,'observed_time':None}))
        self.assertIsNone(W.source_event({**proof,'observation':{**proof['observation'],'base':''}},wake))
        self.assertIsNone(W.source_event({**proof,'members':[]},wake))
        copied=W.source_event(proof,wake);proof['observation']['blockers'].append('merge_gate')
        self.assertEqual(copied['observation']['blockers'],['conflicts'])
    def test_unbound_or_changed_semantic_wake_never_qualifies(self):
        row=dict(repo=REPO,number=1,kind='merge_blocked',event_id='mb'+HEAD+':merge_gate',epoch=0,observed_time='2026-11-28T20:00:00Z',observation=dict(head=HEAD,base='',blockers=['merge_gate']))
        proof,wake=self.accepted(row)
        self.assertIsNone(W.source_event(proof,replace(wake,require_pr=REPO+'#2')))
        self.assertIsNone(W.source_event(proof,replace(wake,wake_id='ra-other')))
        self.assertIsNone(W.source_event({**proof,'epoch':1},wake))

class PersistedObservation(unittest.TestCase):
    def test_post_and_resubmit_keep_original_observation_instant(self):
        import tempfile
        from review_alerts.tests import test_review_alerts as t
        from review_alerts.tests.test_conflicts import pull
        class Router(t.FakeRouter):
            def submit(self,*args,**kw):
                self.proof=kw.get('source_event')
                return super().submit(*args,**kw)
        with tempfile.TemporaryDirectory()as tmp:
            router=Router();svc=t.ServiceCycleTests()._service(tmp,[t.claimed_owner()],t.FakeRead(pr=pull()),router)
            svc.clock=lambda:1000
            svc.cycle();proof=dict(router.proof)
            row=svc.store.get(t.REPO,7,'merge_blocked','mb'+t.HEAD+':'+'b'*40+':conflicts')
            self.assertEqual(proof['source_epoch'],1000)
            self.assertTrue(row['observed_time'])
            svc.clock=lambda:2000
            svc._resubmit(row,t.claimed_owner(),{'submitted':0,'held':0})
            self.assertEqual(router.proof,proof)

class BlockerEligibility(unittest.TestCase):
    def test_producer_proofs_reach_native_eligibility_and_reject_stale_or_changed(self):
        from simple_tools.native_candidate.native_event_eligibility import eligible_event
        import copy
        boundary=dict(repo=REPO,number=1,review_floor=0,check_floor=0,complete=True,epoch=1000)
        rows=[dict(repo=REPO,number=1,kind='ci_failed',event_id='ci1+2',epoch=0,members=[dict(id=i,at='2026-11-28T20:00:00Z',head=HEAD) for i in [1,2]]),dict(repo=REPO,number=1,kind='merge_blocked',event_id='mb'+HEAD+':'+BASE+':conflicts',epoch=0,observed_time='2026-11-28T20:00:00Z',observation=dict(head=HEAD,base=BASE,blockers=['conflicts']))]
        for row in rows:
            proof=service.source_identity(row)
            wid=wakes.wake_id_for(REPO,1,row['kind'],row['event_id'])
            proof.update(wake_id=wid,message_id=55)
            self.assertTrue(eligible_event(boundary,proof,wid,55))
            for patch in [dict(source_epoch=999),dict(source_epoch=True),dict(epoch=1),dict(message_id=True),dict(event_id='changed')]:
                self.assertFalse(eligible_event(boundary,{**proof,**patch},wid,55))
            self.assertFalse(eligible_event(boundary,proof,'wrong',55))
            if row['kind']=='ci_failed':
                self.assertFalse(eligible_event({**boundary,'check_floor':1},proof,wid,55))
                for members in [None,[],proof['members']*51,[dict(proof['members'][0],at='1970-01-01T00:00:01Z'),proof['members'][1]],[dict(proof['members'][0],head=BASE),proof['members'][1]]]:
                    self.assertFalse(eligible_event(boundary,{**proof,'members':members},wid,55))
            else:
                for change in [dict(base=''),dict(head='bad'),dict(blockers=[]),dict(blockers=['conflicts','conflicts']),dict(blockers=['unknown']),dict(blockers=['conflicts','checks_failed']),dict(blockers=['conflicts','changes_requested']),dict(blockers=['conflicts','merge_gate'])]:
                    observation={**proof['observation'],**change}
                    event_id='mb'+observation['head']+':'+(observation['base']+':' if 'conflicts' in observation['blockers'] else '')+'+'.join(observation['blockers'])
                    changed_wid=wakes.wake_id_for(REPO,1,'merge_blocked',event_id)
                    self.assertFalse(eligible_event(boundary,{**proof,'observation':observation,'event_id':event_id,'wake_id':changed_wid},changed_wid,55))

class MixedBlockerSources(unittest.TestCase):
    def test_exact_mixed_sources_apply_both_census_floors(self):
        from simple_tools.native_candidate.native_event_eligibility import eligible_event
        import copy
        boundary=dict(repo=REPO,number=1,review_floor=10,check_floor=20,complete=True,epoch=1000)
        blockers=['conflicts','changes_requested','checks_failed']
        event_id='mb'+HEAD+':'+BASE+':'+ '+'.join(blockers)
        observation=dict(head=HEAD,base=BASE,blockers=blockers,sources=dict(checks=[dict(id=21,at='1970-01-01T00:16:41Z',head=HEAD)],reviews=[dict(id=11,at='1970-01-01T00:16:41Z',head=BASE)]))
        row=dict(repo=REPO,number=1,kind='merge_blocked',event_id=event_id,epoch=0,source_epoch=1002,observation=observation)
        wid=wakes.wake_id_for(REPO,1,'merge_blocked',event_id)
        wake=W.Wake(wake_id=wid,require_pr=REPO+'#1')
        self.assertIsNotNone(W.source_event(row,wake))
        row.update(wake_id=wid,message_id=55)
        self.assertTrue(eligible_event(boundary,row,wid,55))
        for key,floor in [('checks',20),('reviews',10)]:
            for field,value in [('id',floor),('at','1970-01-01T00:16:39Z'),('at','1970-01-01T00:16:43Z'),('head','bad')]:
                changed=copy.deepcopy(row);changed['observation']['sources'][key][0][field]=value
                self.assertFalse(eligible_event(boundary,changed,wid,55))
        changed=copy.deepcopy(row);del changed['observation']['sources']
        self.assertFalse(eligible_event(boundary,changed,wid,55))
    def test_detector_carries_failed_run_and_standing_review(self):
        from review_alerts.tests.test_conflicts import pull
        reviews=[dict(id=11,state='CHANGES_REQUESTED',user=dict(login='reviewer'),submitted_at='1970-01-01T00:16:41Z',commit_id=HEAD)]
        runs=[dict(id=21,name='test',head_sha=HEAD,status='completed',conclusion='failure',completed_at='1970-01-01T00:16:41Z')]
        row=next(x for x in detect.derive(REPO,1,HEAD,reviews,[],runs,{},pull=pull()) if x['kind']=='merge_blocked')
        self.assertEqual(row['observation']['sources']['checks'][0]['id'],21)
        self.assertEqual(row['observation']['sources']['reviews'][0]['id'],11)

class IncompleteNamedBlockerSources(unittest.TestCase):
    def test_one_complete_component_never_promotes_unsupported_named_component(self):
        from simple_tools.native_candidate.native_event_eligibility import eligible_event
        from review_alerts.tests.test_conflicts import pull
        reviews=[dict(id=11,state='CHANGES_REQUESTED',user=dict(login='reviewer'),commit_id=HEAD)]
        runs=[dict(id=21,name='test',head_sha=HEAD,status='completed',conclusion='failure',completed_at='1970-01-01T00:16:41Z')]
        row=next(x for x in detect.derive(REPO,1,HEAD,reviews,[],runs,{},pull=pull()) if x['kind']=='merge_blocked')
        self.assertIsNone(row['observation']['sources']['reviews'])
        self.assertEqual(row['observation']['sources']['checks'][0]['id'],21)
        row.update(epoch=0,source_epoch=1002,message_id=55)
        wid=wakes.wake_id_for(REPO,1,'merge_blocked',row['event_id']);row['wake_id']=wid
        boundary=dict(repo=REPO,number=1,review_floor=10,check_floor=20,complete=True,epoch=1000)
        self.assertFalse(eligible_event(boundary,row,wid,55))
        self.assertIsNone(W.source_event({k:v for k,v in row.items() if k not in ('message_id','wake_id','summary','actor','head','current_head','head_matches')},W.Wake(wake_id=wid,require_pr=REPO+'#1')))
