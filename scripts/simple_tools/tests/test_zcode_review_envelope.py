"""Retain authenticated exact-origin contracts across the existing Mac decoder."""
import hashlib,unittest
from dataclasses import asdict
from simple_tools import wake_router as WR,zcode_wake as Z
SID='sess_00000000-0000-4000-8000-000000000000'
class ReviewEnvelope(unittest.TestCase):
 def row(self):
  p=dict(repo='Simple-With-Us/BotFleet',number=2246,kind='review_completed',event_id='123',epoch=0,source_epoch=1234567)
  key='ra-'+hashlib.sha256(b'Simple-With-Us/BotFleet#2246:review_completed:123:e0').hexdigest()[:24]
  return asdict(WR.Wake(key,message_id=10,credential_scope=WR.REVIEW_ALERT_SCOPE,required_session=SID,require_letter='MM',require_generation=2,require_pr='Simple-With-Us/BotFleet#2246',source_event=p))
 def test_real_remote_envelope_round_trip_retains_contracts(self):
  from simple_tools.claude_wake import _envelope
  data=self.row();wake=WR.Wake(**data);target=WR.Target(SID,letter='MM',generation=2,host='mac');wire=_envelope('zcode',target,wake);decoded=Z._wake_from(wire['wake'])
  for k in ['credential_scope','required_session','require_letter','require_generation','require_pr','source_event']:self.assertEqual(getattr(decoded,k),getattr(wake,k))
 def test_wrong_scope_does_not_authenticate_source(self):
  r=self.row();r['credential_scope']=''
  with self.assertRaises(ValueError):Z._wake_from(r)
 def test_incomplete_alert_is_refused_not_downgraded(self):
  for k in ['required_session','require_letter','require_generation','require_pr','source_event']:
   with self.subTest(k=k):
    r=self.row();r.pop(k)
    with self.assertRaises(ValueError):Z._wake_from(r)
 def test_bad_contract_types_refused(self):
  for k,v in [('credential_scope','seat'),('required_session','wrong'),('require_letter','mm'),('require_generation',True),('require_generation',-1),('require_pr','bad')]:
   with self.subTest(k=k):
    r=self.row();r[k]=v
    with self.assertRaises(ValueError):Z._wake_from(r)
 def test_bad_semantic_source_refused(self):
  r=self.row();r['source_event']['event_id']='124'
  with self.assertRaises(ValueError):Z._wake_from(r)
 def test_source_is_independent_copy(self):
  r=self.row();w=Z._wake_from(r);r['source_event']['repo']='other/repo';self.assertEqual(w.source_event['repo'],'Simple-With-Us/BotFleet')
 def test_ordinary_wake_unchanged(self):
  w=WR.Wake('normal-wake',message_id=20,channel='ops');self.assertEqual(Z._wake_from(asdict(w)),w)
 def test_no_proof_created_from_text(self):
  r=asdict(WR.Wake('normal-wake',topic='review completed BotFleet2246'));self.assertIsNone(Z._wake_from(r).source_event)
if __name__=='__main__':unittest.main()
