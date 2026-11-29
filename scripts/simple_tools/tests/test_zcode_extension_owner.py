import importlib.util,sys,unittest
sys.path.insert(0,str(__import__('pathlib').Path(__file__).resolve().parents[2]))
spec=importlib.util.spec_from_file_location('owner',str(__import__('pathlib').Path(__file__).resolve().parents[1]/'zcode_review_extension/owner_check.py'));m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
from simple_tools.tests.test_zcode_wake import _holding_row
class Test(unittest.TestCase):
 def setUp(self):self.expected=dict(sessionId="sess_00000000-0000-4000-8000-000000000000",workspacePath="/fixture",letter="MM",generation=2)
 def event(self):return dict(host='mac',letter='MM',generation=2,sessionId='sess_00000000-0000-4000-8000-000000000000',repo='Fixture-Owner/Fixture-Repo',number=1001)
 def row(self):
  r=_holding_row('sess_00000000-0000-4000-8000-000000000000');r.update(generation=2,letter='MM',bound_prs=[dict(repo='Fixture-Owner/Fixture-Repo',number=1001,generation=2)]);return r
 def test_current_owner_with_same_generation_pr(self):self.assertTrue(m.check(self.event(),self.row,self.expected))
 def test_other_session_refused(self):
  r=self.row();r['native_session_id']='sess_aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee';self.assertFalse(m.check(self.event(),lambda:r,self.expected))
 def test_stale_generation_refused(self):
  r=self.row();r['generation']=3;self.assertFalse(m.check(self.event(),lambda:r,self.expected))
 def test_no_pr_binding_refused(self):
  r=self.row();r['bound_prs']=[];self.assertFalse(m.check(self.event(),lambda:r,self.expected))
 def test_stale_pr_binding_refused(self):
  r=self.row();r['bound_prs'][0]['generation']=1;self.assertFalse(m.check(self.event(),lambda:r,self.expected))
 def test_other_target_before_registry(self):
  e=self.event();e['letter']='AA';self.assertFalse(m.check(e,lambda:self.fail('must not call registry'),self.expected))
if __name__=='__main__':unittest.main()
