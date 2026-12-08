"""The optional printed-scale path retains pose, geometry and competition gates."""
import sys,unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scene_mapping'))
import fixed_revisit as f
class SemanticCaptureTests(unittest.TestCase):
    def call(self,accepted=True,inliers=64,competition=True,pose_delta=0):
        image=np.random.RandomState(1).randint(0,255,(100,100,3)).astype('uint8')
        reg=dict(accepted=True,matrix=np.eye(3).tolist(),inliers=inliers,inlier_ratio=.8,
            source_feature_coverage=.3,target_feature_coverage=.3,median_error_work_pixels=.8)
        failure=dict(status='uncertain',reason='local_appearance_rejected',bbox=None,quadrilateral=None)
        called=[]
        def verify(a,b):called.append((a,b));return dict(accepted=accepted)
        with patch.object(f,'align',return_value=reg),patch.object(f,'locate',return_value=failure),\
             patch.object(f,'competing_peak',return_value=dict(accepted=competition,reason='competing_meter_appearance')):
            result=f.locate_saved_pose(image,image,[30,30,70,70],dict(pan=180.,tilt=0.,zoom=1.),
                dict(pan=180.+pose_delta,tilt=0.,zoom=1.),semantic_verifier=verify)
        return result,called
    def test_strong_geometry_and_static_scale_can_replace_failed_photo_correlation(self):
        r,c=self.call();self.assertEqual(r['status'],'matched_reference');self.assertEqual(len(c),1)
        self.assertEqual(r['reason'],'saved_pose_geometric_and_scale_identity_match')
    def test_semantic_rejection_or_competition_never_becomes_success(self):
        for kwargs in (dict(accepted=False),dict(competition=False)):
            r,c=self.call(**kwargs);self.assertEqual(r['status'],'uncertain')
    def test_weak_geometry_or_wrong_pose_cannot_call_ocr(self):
        for kwargs in (dict(inliers=20),dict(pose_delta=1)):
            r,c=self.call(**kwargs);self.assertEqual(r['status'],'uncertain');self.assertFalse(c)
if __name__=='__main__':unittest.main()
