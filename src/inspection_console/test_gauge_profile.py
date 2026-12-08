import copy
import test_meter_reading as fixtures
from reading_store import digest

class GaugeProfileTests(fixtures.ReadingFixture):
 def gauge(self):
  p={'schema':'gauge-profile/2','source':{'image_sha256':self.sha},'display':{'unit':'A','multiplier':None},'scale':{'range_min':10,'range_max':50},'state':{'confirmed':True}}
  p['sha256']=digest(p);return p
 def configure(self,p):return self.profile(range_min=10,range_max=50,zero_confirmed=False,gauge_profile=p)
 def test_v2_does_not_require_zero(self):
  profile=self.configure(self.gauge());self.assertEqual(profile['engine'],'gauge_profile_v2')
  task=self.queue();self.repo.finish(task,self.answer(task,value=23));self.assertEqual(self.row()['reading'],23)
  self.assertEqual(self.row()['reading_detail']['engine'],'gauge_profile_v2')
 def test_wrong_reference_rejected(self):
  p=self.gauge();p['source']['image_sha256']='0'*64;p.pop('sha256');p['sha256']=digest(p)
  with self.assertRaises(ValueError):self.configure(p)
 def test_tamper_rejected(self):
  p=self.gauge();p['scale']['range_max']=100
  with self.assertRaises(ValueError):self.configure(p)
 def test_range_mismatch_rejected(self):
  p=self.gauge()
  with self.assertRaises(ValueError):self.profile(range_min=0,range_max=50,unit='A',zero_confirmed=False,gauge_profile=p)
