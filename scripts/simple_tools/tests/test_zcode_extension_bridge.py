import unittest,sys,importlib.util,hashlib
sys.path.insert(0,str(__import__('pathlib').Path(__file__).resolve().parents[2]))
from simple_tools import zcode_review_bridge as m
from simple_tools import wake_router as WR
from dataclasses import replace
class Test(unittest.TestCase):
 def setUp(self):
  self.cfg=__import__("unittest.mock").mock.patch.object(m,"read_config",return_value=dict(sessionId="sess_00000000-0000-4000-8000-000000000000",workspacePath="/fixture",letter="MM",generation=2));self.cfg.start();self.addCleanup(self.cfg.stop)
 def fixture(self):
  p=dict(repo='Fixture-Owner/Fixture-Repo',number=1001,kind='review_completed',event_id='123',epoch=0,source_epoch=1234567)
  key='ra-'+hashlib.sha256(b'Fixture-Owner/Fixture-Repo#1001:review_completed:123:e0').hexdigest()[:24]
  t=WR.Target('sess_00000000-0000-4000-8000-000000000000',letter='MM',host='mac',generation=2)
  w=WR.Wake(key,credential_scope='review-alerts',required_session='sess_00000000-0000-4000-8000-000000000000',require_letter='MM',require_generation=2,require_pr='Fixture-Owner/Fixture-Repo#1001',source_event=p)
  return t,w
 def test_exact_authenticated_source(self):
  t,w=self.fixture();e=m.event_for(t,w);self.assertEqual(e['wakeId'],w.wake_id);self.assertEqual(e['sessionId'],'sess_00000000-0000-4000-8000-000000000000')
 def test_untrusted_general_message_not_native_alert(self):
  t,w=self.fixture()
  with self.assertRaises(ValueError):m.event_for(t,replace(w,credential_scope=''))
 def test_metadata_loss_refuses_not_cli_fallback(self):
  t,w=self.fixture()
  with self.assertRaises(ValueError):m.event_for(t,replace(w,source_event=None))
 def test_semantic_wake_id_mismatch_refuses(self):
  t,w=self.fixture()
  with self.assertRaises(ValueError):m.event_for(t,replace(w,wake_id='ra-another'))
 def test_retired_generation_refuses(self):
  t,w=self.fixture()
  with self.assertRaises(ValueError):m.event_for(replace(t,generation=3),w)
if __name__=='__main__':unittest.main()

from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
import contextlib
from simple_tools import zcode_wake as Z

class AdapterTests(Test):
 def invoke(self,wake=None):
  t,w=self.fixture()
  with TemporaryDirectory()as d,contextlib.ExitStack()as stack:
   stack.enter_context(patch.object(Z,'_tasks_row',return_value=('ok',{})))
   stack.enter_context(patch.object(Z,'_session_binding',return_value=('ok',{'id':t.session_id,'directory':d})))
   stack.enter_context(patch.object(Z,'_subagent_ids',return_value=('ok',set())))
   stack.enter_context(patch.object(Z,'_recheck',return_value=None))
   send=stack.enter_context(patch.object(m,'deliver',return_value=WR.Delivery('unknown','official-extension',code='native-receipt-unknown')))
   run=stack.enter_context(patch.object(Z,'_find_zcode_binary',side_effect=AssertionError('must not CLI fallback')))
   result=Z.deliver_local({'HOME':d},{'workspace':d},t.session_id,wake or w,target=t,recheck_registry=True)
   self.assertEqual(result.outcome,'unknown');self.assertEqual(send.call_count,1)
 def test_native_unknown_no_cli_fallback(self):self.invoke()
 def test_endpoint_not_present_cannot_claim_sent(self):
  t,w=self.fixture()
  with TemporaryDirectory()as d:
   self.assertEqual(m.deliver(str(Path(d)/'missing.sock'),t,w,'local').outcome,'failed')
 def test_no_target_refuses(self):
  _,w=self.fixture()
  with self.assertRaises(ValueError):m.event_for(None,w)

 def test_review_local_turn_cannot_cli_fallback(self):
  t,w=self.fixture()
  with patch.object(Z,'deliver_local',return_value=WR.Delivery('sent','official-extension'))as send,patch.object(Z,'_deliver_prompt',side_effect=AssertionError('CLI fallback')):
   result=Z.deliver_turn_local({}, {},t,w,(),'t-fixture')
   self.assertEqual(result.delivery.outcome,'sent');self.assertEqual(send.call_count,1)
 def test_missing_config_names_source(self):
  t,w=self.fixture()
  with patch.object(m,'read_config',side_effect=FileNotFoundError):
   result=m.deliver('/missing',t,w,'local');self.assertIn('target.json',result.code)

 def test_receipt_shape(self):
  for value in [None,[],1,'bad',{'state':[]},{'commandId':3}]:self.assertFalse(m.receipt_shape(value))
  self.assertTrue(m.receipt_shape({'state':'persisted','commandId':'fixture'}))
