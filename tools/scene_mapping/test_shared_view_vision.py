"""Reject wrong identities, optical scale and duplicate shared ROIs."""
import copy
import unittest
import cv2
import numpy as np
from shared_view_vision import locate_many,_cache


class SharedVisionTests(unittest.TestCase):
    def setUp(self):
        _cache.clear();cv2.setNumThreads(2)
        self.image=np.random.RandomState(73).randint(0,256,(800,1000,3),np.uint8)
        self.pose=dict(pan=200.,tilt=5.,zoom=2.)
        self.boxes=[[180,230,370,450],[620,260,810,480]]
        self.refs=[dict(id='M%d'%i,source='source',bbox=box,predicted_bbox=box,source_pose=dict(self.pose))
                   for i,box in enumerate(self.boxes)]
        self.request=dict(target='target',target_pose=dict(self.pose),references=self.refs)

    def run_request(self,request=None):
        return locate_many(request or self.request,lambda name:self.image.copy())['results']

    def test_shared_fresh_image_can_independently_match_two_different_regions(self):
        rows=self.run_request()
        self.assertTrue(all(r['status']=='matched_reference' for r in rows.values()),rows)

    def test_same_region_cannot_satisfy_two_ids(self):
        self.refs[1]['bbox']=self.refs[0]['bbox'];self.refs[1]['predicted_bbox']=self.refs[0]['bbox']
        rows=self.run_request()
        self.assertTrue(all(r['reason']=='multiple_ids_share_local_region' for r in rows.values()),rows)

    def test_wrong_encoder_pose_is_not_accepted_from_identical_pixels(self):
        request=copy.deepcopy(self.request);request['target_pose']['pan']=240.
        self.assertTrue(all(r['status']=='uncertain' for r in self.run_request(request).values()))

    def test_reduced_optical_scale_is_refused(self):
        request=copy.deepcopy(self.request);request['target_pose']['zoom']=1.
        self.assertTrue(all(r['status']=='uncertain' for r in self.run_request(request).values()))

    def test_wrong_predicted_region_is_not_accepted_even_if_appearance_matches(self):
        self.refs[0]['predicted_bbox']=[600,200,790,420]
        self.assertEqual(self.run_request()['M0']['reason'],'shared_angular_prediction_disagrees')

    def test_cached_reference_failure_falls_back_to_original_checks(self):
        request=copy.deepcopy(self.request)
        for ref in request['references']:
            ref['fallback']=dict(ref,reference_source='original')
            ref.update(source='bad-cache',reference_source='cached')
        bad=np.random.RandomState(99).randint(0,256,self.image.shape,np.uint8)
        rows=locate_many(request,lambda name:bad.copy() if name=='bad-cache' else self.image.copy())['results']
        self.assertTrue(all(r['status']=='matched_reference' and r['reference_source']=='original' for r in rows.values()),rows)

    def test_same_view_does_not_compute_unneeded_full_image_features(self):
        import shared_view_vision as module
        original=module.prepare
        module.prepare=lambda image:self.fail('same-view matching should use local features only')
        try:self.assertTrue(all(r['status']=='matched_reference' for r in self.run_request().values()))
        finally:module.prepare=original


if __name__=='__main__':unittest.main()
