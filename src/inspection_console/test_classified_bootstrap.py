"""Human selections are refined by a fresh unique meter, never by ambiguous hits."""
import unittest
from unittest.mock import patch
from classified_annotation_io import ClassifiedAnnotationIO

class ClassifiedBootstrapTests(unittest.TestCase):
    def io(self,answer):
        io=object.__new__(ClassifiedAnnotationIO);io.detector=object();io.automatic=lambda:False
        io.requests=[]
        def category(frame,box):io.requests.append(box);return answer
        io.category=category;return io

    def test_successful_human_transfer_is_refined_to_a_fresh_unique_object(self):
        old=dict(status='matched_reference',bbox=[10,20,100,110])
        detected=dict(accepted=True,bbox=[12,22,85,108]);io=self.io(detected)
        with patch('classified_annotation_io.AnnotationIO.bootstrap',return_value=old):
            r=io.bootstrap(dict(bbox=[0,0,200,200]),{})
        self.assertEqual(io.requests,[old['bbox']]);self.assertEqual(r['bbox'],detected['bbox'])
        self.assertEqual(r['annotation_transfer'],old);self.assertTrue(r['category_verified'])

    def test_ambiguous_detector_cannot_replace_a_verified_human_transfer(self):
        old=dict(status='matched_reference',bbox=[10,20,100,110]);io=self.io(dict(accepted=False,reason='multiple_meter_matches_ambiguous'))
        with patch('classified_annotation_io.AnnotationIO.bootstrap',return_value=old):
            self.assertEqual(io.bootstrap(dict(bbox=[0,0,200,200]),{}),old)

    def test_failed_transfer_and_failed_detector_stay_uncertain(self):
        old=dict(status='uncertain',reason='scene_registration_rejected');io=self.io(dict(accepted=False))
        with patch('classified_annotation_io.AnnotationIO.bootstrap',return_value=old):
            self.assertEqual(io.bootstrap(dict(bbox=[0,0,200,200]),{}),old)

if __name__=='__main__':unittest.main()
