"""Automatic first-photo tasks retain image/preset binding without manual zero."""
import copy,hashlib
from automatic_reading import AUTO_ENGINE
from reading_store import digest
from test_meter_reading import ReadingFixture
from test_console import png

class AutomaticReadingTests(ReadingFixture):
    def queue_auto(self):
        self.repo.configure(self.state()['revision'],True,AUTO_ENGINE)
        self.repo.enqueue('eval','evaluation',manual=True);return self.repo.next()
    def result(self,task,**values):
        metadata=dict(schema='square-fan-profile/1',engine=AUTO_ENGINE,image_sha256=self.sha,
            unit='A',range_min=0.,range_max=50.,physical_zero_reference_used=False,
            anchors=[dict(angle=180,value=0),dict(angle=225,value=25),dict(angle=270,value=50)])
        metadata['sha256']=digest(metadata)
        answer=dict(status='estimated',value=12.5,unit='A',crop_sha256=self.sha,
            profile_sha256=task['profile']['sha256'],auto_metadata=metadata,
            auto_reference=task['target'],degradation=dict(method='printed_anchor_piecewise'))
        answer.update(values);return answer
    def test_first_photo_without_manual_profile_is_readable_and_cached(self):
        task=self.queue_auto();self.assertFalse(task['profile']['zero_confirmed'])
        self.assertIsNone(task['profile']['range_max'])
        self.assertTrue(self.repo.finish(task,self.result(task)))
        self.assertEqual(self.row()['reading'],12.5)
        asset=self.state()['instruments'][0]
        self.assertNotIn('reading_profile',asset)
        self.assertIn('automatic_reading_profile',asset)
        self.assertFalse(self.row()['reading_verified'])
    def test_first_image_is_not_skipped_as_a_zero_reference(self):
        self.repo.configure(self.state()['revision'],True,AUTO_ENGINE)
        self.assertIsNotNone(self.repo.enqueue('ref','reference',manual=True))
    def test_forged_metadata_source_or_hash_is_rejected(self):
        task=self.queue_auto();answer=self.result(task)
        answer['auto_metadata']['range_max']=100
        self.repo.finish(task,answer)
        self.assertEqual(self.row()['reading_status'],'error');self.assertIsNone(self.row()['reading'])
    def test_pose_change_cancels_late_automatic_result(self):
        task=self.queue_auto()
        self.store.change(None,'move',{},lambda s:s['instruments'][0]['visit_pose'].update(pan=210))
        self.repo.finish(task,self.result(task));self.assertEqual(self.row()['reading_status'],'cancelled')
    def test_input_configuration_switch_cancels_late_automatic_result(self):
        task=self.queue_auto();self.repo.configure(self.state()['revision'],True,'classical_6l2_zero_v1')
        self.repo.finish(task,self.result(task));self.assertEqual(self.row()['reading_status'],'cancelled')
    def test_bound_native_face_image_is_served_but_wrong_source_is_removed(self):
        task=self.queue_auto();raw=png(70,80);sha=hashlib.sha256(raw).hexdigest();name=sha+'.png'
        (self.store.images/name).write_bytes(raw)
        with self.assertRaises(ValueError):self.store.image_path(name)
        answer=self.result(task,face_image=name,face_sha256=sha,face_source_crop_sha256=self.sha,face_pixels_resampled=False)
        self.repo.finish(task,answer);self.assertEqual(self.store.image_path(name).read_bytes(),raw)
        self.repo.enqueue('eval','evaluation',manual=True);task=self.repo.next()
        self.repo.finish(task,self.result(task,face_image=name,face_sha256=sha,
            face_source_crop_sha256='f'*64,face_pixels_resampled=False))
        self.assertNotIn('face_image',self.row()['reading_detail'])

    def test_power_factor_direction_survives_manual_correction(self):
        task=self.queue_auto()
        metadata=dict(schema='instrument-dial-profile/1',engine=AUTO_ENGINE,image_sha256=self.sha,
            gauge_kind='power_factor',unit='cos φ',range_min=.5,range_max=1.,physical_zero_reference_used=False,
            anchors=[dict(angle=a,value=v) for a,v in zip((180,203,225,247,270),(.5,.9,1.,.9,.5))])
        metadata['sha256']=digest(metadata)
        answer=self.result(task,value=.90,unit='cos φ',gauge_kind='power_factor',
            angle_deg=203,phase_direction='leading',auto_metadata=metadata)
        self.repo.finish(task,answer)
        self.assertEqual(self.row()['reading_detail']['phase_direction'],'leading')
        with self.assertRaises(ValueError):
            self.repo.correct(self.state()['revision'],'eval','evaluation',.95,'cos φ')
        self.repo.correct(self.state()['revision'],'eval','evaluation',.95,'cos φ',phase_direction='lagging')
        self.assertEqual(self.row()['reading_correction']['phase_direction'],'lagging')
        self.assertEqual(self.row()['reading_detail']['phase_direction'],'leading')

if __name__=='__main__':
    import unittest
    unittest.main()
